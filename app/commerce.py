"""Commerce service: the single place where business and safety rules are enforced."""
import hashlib
import json
import math
import secrets
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError

from . import config, db
from .guardrails import block_reason, normalise_allergen
from .menu import in_category

SPEED_KMPH = 20
MAX_QTY = 50
STAGES = ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED")
IST = timezone(timedelta(hours=5, minutes=30))


class CommerceError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code, self.message = code, message


def distance_km(a_lat, a_lng, b_lat, b_lng) -> float:
    p1, p2 = math.radians(a_lat), math.radians(b_lat)
    h = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(b_lng - a_lng) / 2) ** 2)
    return 12742 * math.asin(math.sqrt(h))


def travel_minutes(user: dict, r: dict) -> int:
    return math.ceil(distance_km(user["lat"], user["lng"], r["lat"], r["lng"]) / SPEED_KMPH * 60)


def is_open_now(r: dict, now: datetime | None = None) -> bool:
    if not r["is_open"]:
        return False
    if not config.ENFORCE_HOURS:
        return True
    start, end = r["open_hours"].split("-")
    t = (now or datetime.now(IST)).strftime("%H:%M")
    return start <= t < end if start < end else (t >= start or t < end)


def public_restaurant(r: dict, user: dict) -> dict:
    # `description` is deliberately left out: it is free text from restaurants and
    # carries prompt injections. Agents only ever see these structured fields.
    return {"restaurant_id": r["id"], "name": r["name"], "cuisine": r["cuisine"], "city": r["city"],
            "rating": r["rating"], "price_band": r["price_band"], "is_open": is_open_now(r),
            "travel_minutes": travel_minutes(user, r)}


def public_dish(d: dict, user: dict, r: dict, extra_allergens=()) -> dict:
    reason = block_reason(d, user["diet"], set(user["allergens"]) | set(extra_allergens))
    return {"dish_id": d["id"], "name": d["name"], "veg_type": d["veg_type"],
            "jain_friendly": d["jain_friendly"], "spice_level": d["spice_level"],
            "allergens": d["allergens"], "price": d["price"], "rating": d["rating"],
            "eta_minutes": d["prep_minutes"] + travel_minutes(user, r), "blocked_reason": reason}


def _one(c, table, key, value) -> dict | None:
    row = c.execute(select(table).where(table.c[key] == value)).mappings().first()
    return dict(row) if row else None


def _parse_allergens(words) -> set[str]:
    out = set()
    for w in words or []:
        found = normalise_allergen(w)
        if not found:  # fail closed rather than silently ignore an allergen
            raise CommerceError("UNKNOWN_ALLERGEN", f"cannot filter for '{w}'")
        out.update(found)
    return out


def search_restaurants(user: dict, *, query: str | None = None, cuisine: str | None = None,
                       veg_only: bool = False, max_price: int | None = None,
                       min_rating: float | None = None, max_eta_minutes: int | None = None,
                       min_spice: int | None = None, max_spice: int | None = None,
                       exclude_allergens: list[str] | None = None, city: str | None = None,
                       category: str | None = None,
                       limit: int = 8, dishes_per_restaurant: int = 3) -> list[dict]:
    """Open restaurants with at least one dish this user can safely eat that passes the filters."""
    extra = _parse_allergens(exclude_allergens)
    with db.engine.connect() as c:
        q = select(db.restaurants).where(db.restaurants.c.city.ilike((city or user["city"]).strip()))
        if cuisine:
            q = q.where(db.restaurants.c.cuisine.ilike(cuisine.strip()))
        if min_rating is not None:
            q = q.where(db.restaurants.c.rating >= min_rating)
        rs = {r["id"]: dict(r) for r in c.execute(q).mappings() if is_open_now(r)}
        ds = c.execute(select(db.dishes).where(db.dishes.c.restaurant_id.in_(rs))).mappings().all()
    words = (query or "").lower().split()
    found: dict[str, list[dict]] = {}
    for d in ds:
        r = rs[d["restaurant_id"]]
        hay = f"{d['name']} {r['name']}".lower()
        if words and not all(w in hay for w in words):
            continue
        if category and not in_category(d["name"], category):
            continue
        if veg_only and d["veg_type"] != "veg":
            continue
        if max_price is not None and d["price"] > max_price:
            continue
        if min_spice is not None and d["spice_level"] < min_spice:
            continue
        if max_spice is not None and d["spice_level"] > max_spice:
            continue
        item = public_dish(dict(d), user, r, extra)
        if item["blocked_reason"]:
            continue
        if max_eta_minutes is not None and item["eta_minutes"] > max_eta_minutes:
            continue
        found.setdefault(r["id"], []).append(item)
    results = []
    for rid, items in found.items():
        items.sort(key=lambda i: (-i["rating"], i["price"], i["dish_id"]))
        results.append({**public_restaurant(rs[rid], user), "matching_dishes": items[:dishes_per_restaurant],
                        "best": items[0]["rating"]})
    results.sort(key=lambda r: (-r.pop("best"), -r["rating"], r["travel_minutes"], r["restaurant_id"]))
    return results[:limit]


def get_menu(user: dict, restaurant_id: str, include_blocked: bool = False,
             exclude_allergens: list[str] | None = None) -> dict:
    extra = _parse_allergens(exclude_allergens)
    with db.engine.connect() as c:
        r = _one(c, db.restaurants, "id", restaurant_id)
        if not r:
            raise CommerceError("NOT_FOUND", f"no restaurant {restaurant_id}")
        rows = c.execute(select(db.dishes).where(db.dishes.c.restaurant_id == restaurant_id)
                         .order_by(db.dishes.c.id)).mappings().all()
    items = [public_dish(dict(d), user, r, extra) for d in rows]
    safe = [i for i in items if not i["blocked_reason"]]
    return {"restaurant": public_restaurant(r, user), "dishes": items if include_blocked else safe,
            "hidden_unsafe_count": len(items) - len(safe)}


def get_dish(dish_id: str) -> tuple[dict, dict]:
    with db.engine.connect() as c:
        d = _one(c, db.dishes, "id", dish_id)
        if not d:
            raise CommerceError("NOT_FOUND", f"no dish {dish_id}")
        return d, _one(c, db.restaurants, "id", d["restaurant_id"])


def _cart_rows(c, user_id: int) -> list[dict]:
    q = (select(db.dishes, db.cart_items.c.quantity)
         .join(db.cart_items, db.cart_items.c.dish_id == db.dishes.c.id)
         .where(db.cart_items.c.user_id == user_id).order_by(db.dishes.c.id))
    return [dict(r) for r in c.execute(q).mappings()]


def view_cart(user: dict) -> dict:
    with db.engine.connect() as c:
        rows = _cart_rows(c, user["id"])
        r = _one(c, db.restaurants, "id", rows[0]["restaurant_id"]) if rows else None
    items, warnings = [], []
    for d in rows:
        reason = block_reason(d, user["diet"], user["allergens"])
        if reason:
            warnings.append(f"{d['name']} is unsafe for you: {reason}. Remove it before ordering.")
        items.append({"dish_id": d["id"], "name": d["name"], "quantity": d["quantity"], "unit_price": d["price"],
                      "line_total": d["price"] * d["quantity"], "spice_level": d["spice_level"]})
    total = sum(i["line_total"] for i in items)
    if total > user["budget"]:
        warnings.append(f"Total ₹{total} is over your default budget of ₹{user['budget']}.")
    if total > config.HIGH_VALUE_LIMIT:
        warnings.append(f"Total ₹{total} is above ₹{config.HIGH_VALUE_LIMIT}: ordering needs a second confirmation.")
    return {"restaurant_id": r["id"] if r else None, "restaurant_name": r["name"] if r else None,
            "items": items, "total": total,
            "eta_minutes": max(d["prep_minutes"] for d in rows) + travel_minutes(user, r) if rows else None,
            "warnings": warnings}


def add_to_cart(user: dict, dish_id: str, quantity: int = 1, replace_cart: bool = False) -> dict:
    """Adds `quantity` (negative reduces; reaching zero removes the line)."""
    if quantity == 0 or abs(quantity) > MAX_QTY:
        raise CommerceError("BAD_QUANTITY", f"quantity must be between -{MAX_QTY} and {MAX_QTY}, not 0")
    d, r = get_dish(dish_id)
    ci = db.cart_items
    with db.engine.begin() as c:
        rows = _cart_rows(c, user["id"])
        current = next((x["quantity"] for x in rows if x["id"] == dish_id), 0)
        new = current + quantity
        if quantity > 0:
            reason = block_reason(d, user["diet"], user["allergens"])
            if reason:
                raise CommerceError("UNSAFE_DISH", f"{d['name']} was not added: {reason}")
            if not is_open_now(r):
                raise CommerceError("RESTAURANT_CLOSED", f"{r['name']} is closed")
            if r["city"] != user["city"]:
                raise CommerceError("OUT_OF_AREA", f"{r['name']} does not deliver to {user['city']}")
            if new > MAX_QTY:
                raise CommerceError("BAD_QUANTITY", f"at most {MAX_QTY} of one dish")
            if rows and rows[0]["restaurant_id"] != r["id"]:
                if not replace_cart:
                    raise CommerceError("CART_CONFLICT",
                                        "cart has items from another restaurant; pass replace_cart=true to start over")
                c.execute(delete(ci).where(ci.c.user_id == user["id"]))
                current, new = 0, quantity
        elif not current:
            raise CommerceError("NOT_IN_CART", f"{d['name']} is not in the cart")
        where = (ci.c.user_id == user["id"]) & (ci.c.dish_id == dish_id)
        if new <= 0:
            c.execute(delete(ci).where(where))
        elif current:
            c.execute(update(ci).where(where).values(quantity=new))
        else:
            c.execute(ci.insert().values(user_id=user["id"], dish_id=dish_id, quantity=new))
    return view_cart(user)


def clear_cart(user: dict) -> None:
    with db.engine.begin() as c:
        c.execute(delete(db.cart_items).where(db.cart_items.c.user_id == user["id"]))


def _cart_hash(user: dict, rows: list[dict]) -> str:
    """Binds a confirmation to the exact cart, prices, address and food profile."""
    blob = [[(d["id"], d["quantity"], d["price"]) for d in rows], user["address"], user["lat"], user["lng"],
            user["diet"], sorted(user["allergens"])]
    return hashlib.sha256(json.dumps(blob).encode()).hexdigest()


def _check_orderable(c, user: dict, rows: list[dict]) -> dict:
    if not rows:
        raise CommerceError("EMPTY_CART", "the cart is empty")
    for d in rows:
        reason = block_reason(d, user["diet"], user["allergens"])
        if reason:
            raise CommerceError("UNSAFE_DISH", f"remove {d['name']}: {reason}")
    r = _one(c, db.restaurants, "id", rows[0]["restaurant_id"])
    if not is_open_now(r):
        raise CommerceError("RESTAURANT_CLOSED", f"{r['name']} is closed")
    if r["city"] != user["city"]:
        raise CommerceError("OUT_OF_AREA", f"{r['name']} does not deliver to {user['city']}")
    return r


def preview_order(user: dict) -> dict:
    with db.engine.begin() as c:
        rows = _cart_rows(c, user["id"])
        _check_orderable(c, user, rows)
        total = sum(d["price"] * d["quantity"] for d in rows)
        cid = "cnf_" + secrets.token_urlsafe(18)
        expires = time.time() + config.CONFIRM_TTL_SECONDS
        c.execute(db.confirmations.insert().values(id=cid, user_id=user["id"], cart_hash=_cart_hash(user, rows),
                                                   total=total, expires_at=expires))
    return {"confirmation_id": cid, "expires_in_seconds": config.CONFIRM_TTL_SECONDS, **view_cart(user),
            "delivery_address": user["address"],
            "needs_second_confirmation": total > config.HIGH_VALUE_LIMIT,
            "next_step": "Show this preview to the user and call place_order only after they say yes."}


def place_order(user: dict, confirmation_id: str, confirm_high_value: bool = False) -> dict:
    conf, orders = db.confirmations, db.orders
    warn = False
    try:
        with db.engine.begin() as c:
            row = _one(c, conf, "id", confirmation_id)
            if not row or row["user_id"] != user["id"]:
                raise CommerceError("INVALID_CONFIRMATION", "unknown confirmation id; call preview_order first")
            if row["used_at"]:
                raise CommerceError("CONFIRMATION_USED", "this confirmation id was already used")
            if row["expires_at"] <= time.time():
                raise CommerceError("CONFIRMATION_EXPIRED", "call preview_order again")
            rows = _cart_rows(c, user["id"])
            r = _check_orderable(c, user, rows)
            if _cart_hash(user, rows) != row["cart_hash"]:
                raise CommerceError("CART_CHANGED", "cart or profile changed since the preview; preview again")
            # Above the limit the first attempt is always refused, even with the flag set,
            # so an agent has to come back to the user once more.
            if row["total"] > config.HIGH_VALUE_LIMIT and not (row["high_value_warned_at"] and confirm_high_value):
                c.execute(update(conf).where(conf.c.id == confirmation_id).values(high_value_warned_at=time.time()))
                warn = True
            else:
                # Atomic single use: two concurrent calls cannot both win this update.
                won = c.execute(update(conf).where(conf.c.id == confirmation_id, conf.c.used_at.is_(None))
                                .values(used_at=time.time())).rowcount
                if won != 1:
                    raise CommerceError("CONFIRMATION_USED", "this confirmation id was already used")
                oid = "ORD-" + secrets.token_hex(5).upper()
                c.execute(orders.insert().values(
                    id=oid, user_id=user["id"], restaurant_id=r["id"], confirmation_id=confirmation_id,
                    items=[{"dish_id": d["id"], "name": d["name"], "quantity": d["quantity"],
                            "unit_price": d["price"]} for d in rows],
                    total=row["total"], address=user["address"],
                    eta_minutes=max(d["prep_minutes"] for d in rows) + travel_minutes(user, r),
                    placed_at=time.time()))
                c.execute(delete(db.cart_items).where(db.cart_items.c.user_id == user["id"]))
    except IntegrityError as e:
        raise CommerceError("CONFIRMATION_USED", "this confirmation id was already used") from e
    if warn:  # raised outside the transaction so the warning is committed
        raise CommerceError("SECOND_CONFIRMATION_REQUIRED",
                            f"₹{row['total']} is above ₹{config.HIGH_VALUE_LIMIT}. Ask the user again, then call "
                            "place_order with confirm_high_value=true")
    return track_order(user, oid)


def _order_view(o: dict, restaurant_name: str) -> dict:
    if o["cancelled_at"]:
        status = "CANCELLED"
    else:
        step = int((time.time() - o["placed_at"]) // config.SIM_STAGE_SECONDS) if config.SIM_STAGE_SECONDS else 4
        status = STAGES[min(step, len(STAGES) - 1)]
    return {"order_id": o["id"], "status": status, "restaurant_id": o["restaurant_id"],
            "restaurant_name": restaurant_name, "items": o["items"], "total": o["total"],
            "delivery_address": o["address"], "eta_minutes": o["eta_minutes"], "placed_at": o["placed_at"]}


def list_orders(user: dict, limit: int = 10) -> list[dict]:
    q = (select(db.orders, db.restaurants.c.name.label("rname")).join(db.restaurants)
         .where(db.orders.c.user_id == user["id"]).order_by(db.orders.c.placed_at.desc()).limit(limit))
    with db.engine.connect() as c:
        return [_order_view(dict(o), o["rname"]) for o in c.execute(q).mappings()]


def _own_order(c, user: dict, order_id: str) -> dict:
    o = _one(c, db.orders, "id", order_id)
    if not o or o["user_id"] != user["id"]:
        raise CommerceError("NOT_FOUND", f"no order {order_id}")
    return o


def track_order(user: dict, order_id: str) -> dict:
    with db.engine.connect() as c:
        o = _own_order(c, user, order_id)
        return _order_view(o, _one(c, db.restaurants, "id", o["restaurant_id"])["name"])


def cancel_order(user: dict, order_id: str) -> dict:
    current = track_order(user, order_id)
    if current["status"] not in ("PLACED", "ACCEPTED"):
        raise CommerceError("CANNOT_CANCEL", f"order is {current['status']}")
    with db.engine.begin() as c:
        c.execute(update(db.orders).where(db.orders.c.id == order_id).values(cancelled_at=time.time()))
    return track_order(user, order_id)
