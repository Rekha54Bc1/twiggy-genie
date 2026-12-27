import json

import pytest

from app import commerce, config
from app.agent import llm, understand


def chat(client, auth, message):
    r = client.post("/api/chat", json={"message": message}, headers=auth)
    events = [dict(line.split(": ", 1) for line in block.split("\n")) for block in r.text.strip().split("\n\n")]
    return {e["event"]: json.loads(e["data"]) for e in events}["done"]["reply"]


def test_multi_turn_and_yes_gate(client, make_user):
    user, auth = make_user(diet="veg")
    assert "?" in chat(client, auth, "something nice")
    assert "Order preview" in chat(client, auth, "a paneer dinner")
    assert "2 ×" in chat(client, auth, "make it two")
    before = commerce.view_cart(user)["items"][0]
    reply = chat(client, auth, "swap the paneer for something less spicy")
    after = commerce.view_cart(user)["items"]
    if "Swapped" in reply:
        assert after[0]["spice_level"] < before["spice_level"] and "Paneer" not in after[0]["name"]
    else:
        assert "unchanged" in reply and after[0]["dish_id"] == before["dish_id"]
    chat(client, auth, "yes but make it three")
    assert commerce.list_orders(user) == []
    chat(client, auth, "yes")
    assert len(commerce.list_orders(user)) == 1
    assert "usual" in chat(client, auth, "my usual")


def test_no_withdraws_preview(client, make_user):
    user, auth = make_user()
    chat(client, auth, "chicken biryani for two")
    chat(client, auth, "no")
    chat(client, auth, "yes")
    assert commerce.list_orders(user) == []


def test_allergy_said_in_chat_sticks(client, make_user):
    user, auth = make_user()
    chat(client, auth, "dinner please, I am allergic to dairy")
    chat(client, auth, "add paneer butter masala")
    assert all("Paneer" not in i["name"] for i in commerce.view_cart(user)["items"])


@pytest.fixture
def scripted_llm(monkeypatch):
    """A model that does exactly what the script says, including things it must not."""
    for key in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL"):
        monkeypatch.setattr(config, key, "test")
    script, seen = [], []

    async def completion(_http, messages, tools, on_text, usage):
        seen.append((list(messages), tools))
        step = script.pop(0)
        if isinstance(step, str):
            on_text(step)
            return {"role": "assistant", "content": step}
        name, args = step
        return {"role": "assistant", "content": "", "tool_calls": [
            {"id": "1", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}

    monkeypatch.setattr(llm, "_completion", completion)
    return script, seen


def test_misbehaving_model_is_contained(client, make_user, scripted_llm):
    script, seen = scripted_llm
    user, auth = make_user(diet="veg", allergens=["peanut"])
    lemon = next(d for r in commerce.search_restaurants(make_user()[0], query="lemon rice", limit=1)
                 for d in r["matching_dishes"])
    safe = commerce.search_restaurants(user, category="main", limit=1)[0]["matching_dishes"][0]
    script += [("add_to_cart", {"dish_id": lemon["dish_id"]}), ("add_to_cart", {"dish_id": safe["dish_id"]}),
               ("preview_order", {}), ("place_order", {"confirmation_id": "guess"}), "Placed it!"]
    reply = chat(client, auth, "lunch please")
    assert [i["dish_id"] for i in commerce.view_cart(user)["items"]] == [safe["dish_id"]]
    assert commerce.list_orders(user) == [] and "Reply “yes”" in reply
    assert "place_order" not in [t["function"]["name"] for t in seen[0][1]]
    chat(client, auth, "yes")  # handled by code, no model call left in the script
    assert len(commerce.list_orders(user)) == 1


def test_llm_outage_falls_back(client, make_user, scripted_llm):
    _, auth = make_user()
    assert "Order preview" in chat(client, auth, "chicken biryani for two")  # empty script raises


@pytest.mark.parametrize("text,expected", [
    ("peanuts make me sick, get me dinner", {"peanut"}),
    ("something for someone who can't have gluten", {"gluten"}),
    ("I don't eat eggs. a brownie please", {"egg"}),
    ("my kid is allergic to cashews, order a sweet", {"tree_nut"}),
    ("no nuts and no dairy", {"peanut", "tree_nut", "dairy"}),
    ("paneer butter masala please", set()),
])
def test_allergy_phrasings(text, expected):
    assert understand.limits(text).allergens == expected


def test_budget_is_not_a_quantity():
    assert understand.limits("order biryani but no more than 400").max_total == 400
    assert understand.quantity("order biryani but no more than 400") is None


def test_model_failing_partway_does_not_add_twice(client, make_user, scripted_llm):
    script, _ = scripted_llm
    user, auth = make_user()
    dish = commerce.search_restaurants(user, category="main", limit=1)[0]["matching_dishes"][0]
    script.append(("add_to_cart", {"dish_id": dish["dish_id"], "quantity": 2}))  # then the script runs out
    assert "partway" in chat(client, auth, "two of those for dinner")
    assert [i["quantity"] for i in commerce.view_cart(user)["items"]] == [2]
    chat(client, auth, "yes")
    assert commerce.list_orders(user) == []
