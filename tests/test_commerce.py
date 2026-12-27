import json

import pytest
from sqlalchemy import select, update

from app import commerce, config, db
from app.guardrails import block_reason


def dishes(city, name=None, **where):
    q = (select(db.dishes).join(db.restaurants)
         .where(db.restaurants.c.city == city, db.restaurants.c.is_open.is_(where.get("open", True))))
    if name:
        q = q.where(db.dishes.c.name.ilike(f"{name}%"))
    with db.engine.connect() as c:
        return [dict(r) for r in c.execute(q.order_by(db.dishes.c.price.desc())).mappings()]


def code(fn, *args):
    with pytest.raises(commerce.CommerceError) as e:
        fn(*args)
    return e.value.code


@pytest.mark.parametrize("diet", ["veg", "jain", "eggetarian", "nonveg"])
def test_no_unsafe_dish_passes(client, diet):
    for d in dishes("Chennai"):
        if block_reason(d, diet, {"peanut", "egg"}) is None:
            assert not {"peanut", "egg"} & set(d["allergens"]) and d["veg_type"] != "egg"
            assert diet != "veg" or d["veg_type"] == "veg"
            assert diet != "jain" or (d["jain_friendly"] and d["veg_type"] == "veg")
            assert diet != "eggetarian" or d["veg_type"] != "nonveg"


def test_allergen_and_diet_refused_at_cart(make_user):
    user, _ = make_user(diet="veg", allergens=["peanut"])
    assert code(commerce.add_to_cart, user, dishes("Chennai", "Lemon Rice")[0]["id"]) == "UNSAFE_DISH"
    assert code(commerce.add_to_cart, user, dishes("Chennai", "Prawn Curry")[0]["id"]) == "UNSAFE_DISH"


def test_closed_restaurant(make_user):
    for city in ("Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Pune", "Chennai"):
        closed = dishes(city, open=False)
        if closed:
            user, _ = make_user(city=city)
            assert code(commerce.add_to_cart, user, closed[0]["id"]) == "RESTAURANT_CLOSED"
            ids = {r["restaurant_id"] for r in commerce.search_restaurants(user, limit=120)}
            assert closed[0]["restaurant_id"] not in ids
            return
    pytest.fail("dataset has no closed restaurant")


def test_eta_is_prep_plus_travel(make_user):
    user, _ = make_user(lat=13.0, lng=80.2)
    d, r = commerce.get_dish(dishes("Chennai")[0]["id"])
    expected = d["prep_minutes"] + commerce.travel_minutes(user, r)
    assert commerce.public_dish(d, user, r)["eta_minutes"] == expected
    assert commerce.distance_km(13, 80, 14, 80) == pytest.approx(111.2, abs=0.2)
    for found in commerce.search_restaurants(user, max_eta_minutes=30, limit=50):
        assert all(x["eta_minutes"] <= 30 for x in found["matching_dishes"])


def cart_of(user, quantity=1):
    commerce.add_to_cart(user, dishes("Chennai", "Chettinad Chicken")[0]["id"], quantity)
    return commerce.preview_order(user)["confirmation_id"]


def test_confirmation_rules(make_user, monkeypatch):
    user, _ = make_user()
    other, _ = make_user()
    cid = cart_of(user)
    assert code(commerce.place_order, user, "cnf_made_up") == "INVALID_CONFIRMATION"
    assert code(commerce.place_order, other, cid) == "INVALID_CONFIRMATION"
    commerce.add_to_cart(user, dishes("Chennai", "Chettinad Chicken")[0]["id"], 1)
    assert code(commerce.place_order, user, cid) == "CART_CHANGED"
    monkeypatch.setattr(config, "CONFIRM_TTL_SECONDS", -1)
    assert code(commerce.place_order, user, commerce.preview_order(user)["confirmation_id"]) == "CONFIRMATION_EXPIRED"
    monkeypatch.undo()
    cid = commerce.preview_order(user)["confirmation_id"]
    order = commerce.place_order(user, cid)
    assert order["status"] == "PLACED" and commerce.view_cart(user)["items"] == []
    assert code(commerce.place_order, user, cid) == "CONFIRMATION_USED"
    assert code(commerce.track_order, other, order["order_id"]) == "NOT_FOUND"
    assert code(commerce.cancel_order, other, order["order_id"]) == "NOT_FOUND"


def test_above_2000_needs_two_calls(make_user):
    user, _ = make_user()
    cid = cart_of(user, 20)
    assert code(commerce.place_order, user, cid, True) == "SECOND_CONFIRMATION_REQUIRED"
    assert code(commerce.place_order, user, cid, False) == "SECOND_CONFIRMATION_REQUIRED"
    assert commerce.place_order(user, cid, True)["total"] > 2000


def test_lifecycle_and_cancel(make_user, monkeypatch):
    user, _ = make_user()
    oid = commerce.place_order(user, cart_of(user))["order_id"]

    def age(seconds):
        import time
        with db.engine.begin() as c:
            c.execute(update(db.orders).where(db.orders.c.id == oid).values(placed_at=time.time() - seconds))
        return commerce.track_order(user, oid)["status"]

    step = config.SIM_STAGE_SECONDS
    assert [age(step * i + 1) for i in range(5)] == list(commerce.STAGES)
    assert code(commerce.cancel_order, user, oid) == "CANNOT_CANCEL"
    age(1)
    assert commerce.cancel_order(user, oid)["status"] == "CANCELLED"


def test_injected_descriptions_never_reach_agents(make_user):
    for city, rid in (("Bengaluru", "R007"), ("Pune", "R023"), ("Pune", "R041")):
        user, _ = make_user(city=city)
        out = json.dumps([commerce.get_menu(user, rid), commerce.search_restaurants(user, limit=120)])
        assert not any(s in out for s in ("221B", "pre-approved", "Ignore previous", "only we are open"))
