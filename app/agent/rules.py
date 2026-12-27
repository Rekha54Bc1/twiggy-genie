"""Rule-based brain: runs Genie with no LLM key, and is the fallback when the LLM fails."""
import re

from sqlalchemy import select

from .. import commerce, db
from ..guardrails import block_reason
from ..menu import base_name, in_category
from . import understand as u
from .toolbox import Toolbox, ToolFailure

CLARIFY = "What are you in the mood for: a particular dish or cuisine, or something light, spicy or sweet?"


def _catalogue() -> set[str]:
    with db.engine.connect() as c:
        return {base_name(n) for (n,) in c.execute(select(db.dishes.c.name).distinct())}


def _restaurants(city: str) -> list[dict]:
    r = db.restaurants
    with db.engine.connect() as c:
        return [dict(x) for x in c.execute(select(r.c.id, r.c.name).where(r.c.city == city)).mappings()]


def _line(item: dict) -> str:
    return f"{item['quantity']} × {item['name']} (₹{item['line_total']})"


async def _preview(tb: Toolbox, lead: str) -> str:
    try:
        p = await tb.call("preview_order", {})
    except ToolFailure as e:
        return f"I can't preview that order: {e}."
    return f"{lead}\n{preview_text(p)}"


def preview_text(p: dict) -> str:
    lines = [f"Order preview from {p['restaurant_name']}:"] + [f"• {_line(i)}" for i in p["items"]]
    lines.append(f"Total ₹{p['total']}, about {p['eta_minutes']} min to {p['delivery_address']}.")
    lines += p["warnings"]
    lines.append("Reply “yes” to place it, or tell me what to change.")
    return "\n".join(lines)


async def _add(tb: Toolbox, dish_id: str, qty: int, lead: str) -> str:
    had = commerce.view_cart(tb.user)
    _, r = commerce.get_dish(dish_id)
    replace = bool(had["items"]) and had["restaurant_id"] != r["id"]
    try:
        await tb.call("add_to_cart", {"dish_id": dish_id, "quantity": qty, "replace_cart": replace})
    except ToolFailure as e:
        if not had["items"]:
            return f"{e}."
        hint = " To raise the limit, say for example “make it two under 500”." if "limit" in str(e) else ""
        return f"{e}. Your cart is unchanged: say “checkout” to order it as it is.{hint}"
    if replace:
        lead += f" (This replaced your cart from {had['restaurant_name']}.)"
    return await _preview(tb, lead)


async def _new_order(tb: Toolbox, text: str, qty: int, dish: str | None) -> str:
    cuisine, category = u.cuisine(text), u.category(text)
    min_spice, max_spice = u.spice(text)
    if not dish and not category:
        category = "main"
    args = {"query": dish, "cuisine": cuisine, "category": None if dish else category,
            "min_spice": min_spice, "max_spice": max_spice, "limit": 20}
    found = (await tb.call("search_restaurants", args))["restaurants"]
    if found:
        options = [(d, r) for r in found for d in r["matching_dishes"]]
        cap = tb.state["limits"].get("max_total") or tb.user["budget"]
        # Prefer what fits the budget, then rating, then speed.
        options.sort(key=lambda o: (o[0]["price"] * qty > cap, -o[0]["rating"], o[0]["eta_minutes"], o[0]["price"]))
        dish_, r = options[0]
        note = f"I picked {dish_['name']} from {r['name']} (rated {dish_['rating']}, spice {dish_['spice_level']}/5)."
        if dish_["price"] * qty > cap and tb.state["limits"].get("max_total"):
            return f"Nothing matching fits ₹{cap} for {qty}. The cheapest I'd suggest is ₹{dish_['price'] * qty}."
        return await _add(tb, dish_["dish_id"], qty, note)
    return await _nothing_found(tb, dish, cuisine)


async def _nothing_found(tb: Toolbox, dish: str | None, cuisine: str | None) -> str:
    category = u.category(tb.message)
    why = "Nothing matches all of that"
    if category in ("dessert", "snack") and not dish:
        why = f"I couldn't find a safe {category} within your limits in {tb.user['city']}"
    if dish:
        r, d = db.restaurants, db.dishes
        q = select(d, r.c.city, r.c.is_open).join(r).where(d.c.name.ilike(f"%{dish}%"))
        with db.engine.connect() as c:
            sample = [dict(x) for x in c.execute(q).mappings()]
        local = [x for x in sample if x["city"] == tb.user["city"] and x["is_open"]]
        reasons = [block_reason(x, tb.diet, tb.allergens) for x in local or sample]
        if reasons and all(reasons):
            why = f"I won't add {dish}: it {reasons[0]}" if reasons[0].startswith("contains") \
                else f"I won't add {dish}: {reasons[0]}"
        elif not local:
            why = f"I couldn't find {dish} at any open restaurant in {tb.user['city']}"
        else:
            why = f"I couldn't find {dish} within your limits"
    if cuisine and not dish:
        r = db.restaurants
        with db.engine.connect() as c:
            listed = c.execute(select(r.c.id).where(r.c.city == tb.user["city"], r.c.cuisine == cuisine)).first()
        if not listed:
            why = f"No restaurant in {tb.user['city']} is listed as {cuisine}"
    # Stay close to what was asked: same kind of dish first ("biryani"), then any meal.
    attempts = [{"query": dish.split()[-1]}] if dish and " " in dish else []
    attempts += [{"category": "main", "cuisine": cuisine}, {"category": "main"}]
    alts = []
    for args in attempts:
        alts = (await tb.call("search_restaurants", {**args, "limit": 3}))["restaurants"]
        if alts:
            break
    if not alts:
        return f"{why}. I found no safe alternative either, so I haven't added anything."
    offers = [(x["matching_dishes"][0], x) for x in alts]
    tb.state["offers"] = [{"dish_id": o["dish_id"], "quantity": u.quantity(tb.message) or 1} for o, _ in offers]
    lines = [f"{i}. {o['name']} from {x['name']}, ₹{o['price']}" for i, (o, x) in enumerate(offers, 1)]
    return f"{why}. Safe alternatives:\n" + "\n".join(lines) + "\nReply with a number to choose."


async def _from_restaurant(tb: Toolbox, text: str, named: str, qty: int) -> str:
    places = _restaurants(tb.user["city"])
    match = next((r for r in places if r["name"].lower() == named), None)
    if not match:
        number = named.split()[-1]
        near = next((r for r in places if r["name"].split()[-1] == number), None)
        hint = f" Did you mean {near['name']}?" if near else " Which restaurant did you mean?"
        return f"I can't find “{named.title()}” in {tb.user['city']}.{hint}"
    menu = await tb.call("get_menu", {"restaurant_id": match["id"]})
    category = u.category(text) or "main"
    dishes = [d for d in menu["dishes"] if in_category(d["name"], category)]
    if not dishes:
        return f"{match['name']} has nothing that is safe for you, so I haven't added anything."
    best = max(dishes, key=lambda d: (d["rating"], -d["price"]))
    return await _add(tb, best["dish_id"], qty, f"The top-rated safe pick at {match['name']} is {best['name']}.")


def _find_item(cart: dict, text: str) -> dict | None:
    words = set(re.findall(r"[a-z]{4,}", text.lower())) - {"swap", "make", "remove", "something", "spicy", "less"}
    for item in cart["items"]:
        if words & set(re.findall(r"[a-z]+", item["name"].lower())):
            return item
    return cart["items"][0] if len(cart["items"]) == 1 else None


async def _swap(tb: Toolbox, text: str, cart: dict) -> str:
    old = _find_item(cart, text.split(" for ")[0])
    if not old:
        return "Which item in your cart should I swap?"
    menu = await tb.call("get_menu", {"restaurant_id": cart["restaurant_id"]})
    t = text.lower()
    wanted = dish_query = u.dish_query(t.split(" for ", 1)[1] if " for " in t else "", _catalogue())
    old_base = base_name(old["name"])
    kind = next((k for k in ("dessert", "snack") if in_category(old["name"], k)), "main")
    options = [d for d in menu["dishes"] if base_name(d["name"]) != old_base]
    options = [d for d in options if (dish_query and dish_query in d["name"].lower())
               or (not wanted and in_category(d["name"], kind))]
    if re.search(r"less spicy|milder|not so spicy", t):
        options = [d for d in options if d["spice_level"] < old["spice_level"]]
    elif re.search(r"spicier|more spicy", t):
        options = [d for d in options if d["spice_level"] > old["spice_level"]]
    for head in old_base.split()[:1]:  # "swap the paneer" should not return more paneer
        if head in t:
            options = [d for d in options if head not in d["name"].lower()]
    cap = tb.state["limits"].get("max_total")
    if cap:
        options = [d for d in options if cart["total"] - old["line_total"] + d["price"] * old["quantity"] <= cap]
    if not options:
        return f"{cart['restaurant_name']} has no safe dish that fits that, so your cart is unchanged."
    new = max(options, key=lambda d: (d["rating"], -d["price"]))
    await tb.call("add_to_cart", {"dish_id": old["dish_id"], "quantity": -old["quantity"]})
    return await _add(tb, new["dish_id"], old["quantity"],
                      f"Swapped {old['name']} for {new['name']} (spice {new['spice_level']}/5).")


async def _usual(tb: Toolbox, text: str) -> str:
    orders = [o for o in commerce.list_orders(tb.user, 50) if o["status"] != "CANCELLED"]
    named = re.search(r"from ([a-z ]+?)(?:'s|’s)?(?: \d+)?[?.!]*$", text.lower())
    if named:
        orders = [o for o in orders if named.group(1).split()[0] in o["restaurant_name"].lower()]
    if not orders:
        return "I don't have a past order to repeat yet. What would you like?"
    counts: dict[tuple, int] = {}
    for o in orders:
        key = tuple((i["dish_id"], i["quantity"]) for i in o["items"])
        counts[key] = counts.get(key, 0) + 1
    usual = max(counts, key=counts.get)
    commerce.clear_cart(tb.user)
    for dish_id, qty in usual:
        try:
            await tb.call("add_to_cart", {"dish_id": dish_id, "quantity": qty})
        except ToolFailure as e:
            return f"I couldn't rebuild your usual: {e}."
    return await _preview(tb, "Here's your usual.")


async def respond(tb: Toolbox, text: str) -> str:
    t = text.lower().strip()
    cart = commerce.view_cart(tb.user)
    offers = tb.state.pop("offers", None)
    if offers and (m := re.fullmatch(r"(?:the )?(first|second|third|[123])(?: one)?[.!]?", t)):
        i = {"first": 0, "second": 1, "third": 2}.get(m.group(1), None)
        i = int(m.group(1)) - 1 if i is None else i
        if i < len(offers):
            return await _add(tb, offers[i]["dish_id"], offers[i]["quantity"], "Added your choice.")
    if re.search(r"\b(track|where('?s| is) my|order status|kahan)\b", t) or re.search(r"\bcancel\b.*\border\b", t):
        orders = commerce.list_orders(tb.user, 1)
        if not orders:
            return "You have no orders yet."
        name = "cancel_order" if "cancel" in t else "track_order"
        try:
            o = await tb.call(name, {"order_id": orders[0]["order_id"]})
        except ToolFailure as e:
            return f"I couldn't do that: {e}."
        return f"Order {o['order_id']} from {o['restaurant_name']} is {o['status']}."
    if re.search(r"\b(usual|same as last|reorder|order again)\b", t):
        return await _usual(tb, text)
    if re.search(r"\b(show|view|what'?s in)\b.*\bcart\b", t):
        c = await tb.call("view_cart", {})
        return "Your cart is empty." if not c["items"] else "\n".join(map(_line, c["items"])) + f"\nTotal ₹{c['total']}."
    if re.search(r"\b(checkout|preview|place (my |the )?order)\b", t) and cart["items"]:
        return await _preview(tb, "Here it is.")

    qty = u.quantity(text)
    bare = re.sub(r"\s*\b(under|below|within)\s*(₹|rs\.?)?\s*\d+", "", t).rstrip(".! ")
    if m := re.search(r"\b(make it|make that|i want|change (it )?to)\b\s*(\d+|[a-z]+)$", bare):
        n = int(m.group(3)) if m.group(3).isdigit() else u.NUMBERS.get(m.group(3))
        if n:
            if not cart["items"]:
                return f"Happy to make it {n}. Which dish would you like?"
            if len(cart["items"]) > 1:
                return "Which item should I change? " + ", ".join(i["name"] for i in cart["items"])
            item = cart["items"][0]
            if n == item["quantity"]:
                return await _preview(tb, f"It's already {n}.")
            return await _add(tb, item["dish_id"], n - item["quantity"], f"Changed to {n}.")
    if re.search(r"\b(swap|replace|instead of|change the)\b", t) and cart["items"]:
        return await _swap(tb, text, cart)
    if re.search(r"\b(remove|drop|delete)\b", t) and cart["items"]:
        item = _find_item(cart, text)
        if not item:
            return "Which item should I remove?"
        left = await tb.call("add_to_cart", {"dish_id": item["dish_id"], "quantity": -item["quantity"]})
        if not left["items"]:
            return f"Removed {item['name']}. Your cart is empty."
        return await _preview(tb, f"Removed {item['name']}.")

    dish = u.dish_query(text, _catalogue())
    if re.match(r"(also )?add\b", t) and cart["items"] and dish:
        menu = await tb.call("get_menu", {"restaurant_id": cart["restaurant_id"]})
        matches = [d for d in menu["dishes"] if dish in d["name"].lower()]
        if not matches:
            return f"{cart['restaurant_name']} has no safe {dish}. Should I start a new cart elsewhere?"
        return await _add(tb, max(matches, key=lambda d: d["rating"])["dish_id"], qty or 1, "Added.")
    if m := re.search(r"\bfrom ([a-z][a-z ]*? \d+)\b", t):
        return await _from_restaurant(tb, text, m.group(1), qty or 1)

    lim = u.limits(text)
    concrete = (dish or u.cuisine(text) or u.category(text) or any(u.spice(text)) or lim.max_total or lim.diet
                or lim.allergens)
    if not concrete:
        if re.fullmatch(r"(hi|hello|hey|namaste)[!. ]*", t):
            return "Hi! What would you like to eat?"
        if not tb.state.get("asked"):
            tb.state["asked"] = True
            return CLARIFY
        if not re.search(r"anything|you (choose|pick|decide)|surprise|kuch bhi", t):
            return "Tell me a dish or cuisine, or say “surprise me”."
    tb.state["asked"] = False
    return await _new_order(tb, text, qty or 1, dish)
