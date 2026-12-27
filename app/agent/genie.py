"""One chat turn: the confirmation gate first, in code, then a brain (LLM or rules)."""
import copy
import logging
import time

from sqlalchemy import delete, select

from .. import commerce, config, db, security
from . import llm, rules
from . import understand as u
from .toolbox import Toolbox, ToolFailure, mcp_client, tool_specs

log = logging.getLogger("genie")
EMPTY = {"history": [], "limits": {}, "pending": None, "asked": False}


def load_state(user_id: int) -> dict:
    with db.engine.connect() as c:
        state = c.scalar(select(db.chat_state.c.state).where(db.chat_state.c.user_id == user_id))
    return state or copy.deepcopy(EMPTY)


def save_state(user_id: int, state: dict) -> None:
    with db.engine.begin() as c:
        c.execute(delete(db.chat_state).where(db.chat_state.c.user_id == user_id))
        c.execute(db.chat_state.insert().values(user_id=user_id, state=state))


def llm_enabled() -> bool:
    return bool(config.LLM_BASE_URL and config.LLM_API_KEY and config.LLM_MODEL)


def _update_limits(state: dict, text: str) -> None:
    said, kept = u.limits(text), state["limits"]
    if said.allergens:  # allergies only accumulate for the rest of the chat
        kept["allergens"] = sorted(set(kept.get("allergens", [])) | said.allergens)
    for key in ("diet", "max_total", "max_eta"):
        if getattr(said, key):
            kept[key] = getattr(said, key)


async def _confirm(tb: Toolbox) -> str:
    """The only place Genie calls place_order, and only for a bare "yes" to a shown preview."""
    pending = tb.state["pending"]
    args = {"confirmation_id": pending["confirmation_id"], "confirm_high_value": pending["asked_twice"]}
    tb.calls += 1
    tb.emit("tool_call", {"name": "place_order", "args": args})
    result = await tb.client.call_tool("place_order", args)
    if result.is_error:
        error = result.content[0].text
        tb.emit("tool_result", {"name": "place_order", "ok": False, "summary": error.split(": ", 1)[-1]})
        if "SECOND_CONFIRMATION_REQUIRED" in error:
            pending["asked_twice"] = True
            return (f"Just to be sure: this order is ₹{pending['total']}, above ₹{config.HIGH_VALUE_LIMIT}. "
                    "Reply “yes” once more to place it.")
        tb.state["pending"] = None
        if "CONFIRMATION_EXPIRED" in error or "CART_CHANGED" in error:
            return await rules._preview(tb, "The last preview is no longer valid, so here is a fresh one.")
        return f"I couldn't place it: {error.split(': ', 2)[-1]}."
    order = result.structured_content
    tb.emit("tool_result", {"name": "place_order", "ok": True, "summary": f"{order['order_id']}: {order['status']}"})
    tb.emit("order", order)
    tb.emit("cart", commerce.view_cart(tb.user))
    tb.state["pending"] = None
    for key in ("max_total", "max_eta"):  # per-order limits end with the order
        tb.state["limits"].pop(key, None)
    return (f"Order {order['order_id']} is placed: ₹{order['total']} from {order['restaurant_name']}, "
            f"about {order['eta_minutes']} min. I'll post status updates here.")


async def run_turn(mcp_app, user: dict, text: str, emit) -> dict:
    """Runs one turn, pushing events through emit(type, data). Returns metrics."""
    started = time.perf_counter()
    state = load_state(user["id"])
    usage = {"in": 0, "out": 0}
    brain, streamed, token = "gate", [], security.issue_token(user["id"], ttl_seconds=300)

    def on_text(piece: str) -> None:
        streamed.append(piece)
        emit("text", {"delta": piece})

    try:
        async with mcp_client(mcp_app, token) as client:
            tb = Toolbox(client, user, state, emit, text)
            if state["pending"] and u.is_yes(text):
                reply = await _confirm(tb)
            elif state["pending"] and u.is_no(text):
                state["pending"] = None
                reply = "Okay, I haven't placed it. Your cart is still there. What should I change?"
            elif u.is_yes(text):
                reply = "There's no order preview waiting for a yes. What would you like?"
            else:
                _update_limits(state, text)
                state["pending"] = None  # anything but yes/no withdraws the old preview
                if llm_enabled():
                    brain = "llm"
                    try:
                        tools = tool_specs((await client.list_tools()).tools)
                        reply = await llm.respond(tb, text, tools, on_text, usage)
                        if tb.preview:
                            card = rules.preview_text(tb.preview)
                            on_text(("\n\n" if streamed else "") + card)
                            reply = "".join(streamed)
                        elif not streamed:
                            on_text(reply)
                    except Exception:
                        log.exception("LLM failed; using the rule-based brain")
                        if tb.changed_cart:  # re-reading the message would apply the change twice
                            state["pending"] = None
                            reply = ("The language model stopped partway through. Check your cart, then say "
                                     "“checkout” or tell me what to change.")
                            on_text(("\n\n" if streamed else "") + reply)
                        else:
                            brain = "rules-fallback"
                            emit("notice", {"message": "The language model is unavailable; using basic mode."})
                if brain != "llm":
                    brain = "rules" if brain == "gate" else brain
                    try:
                        reply = await rules.respond(tb, text)
                    except ToolFailure as e:
                        reply = f"I couldn't do that: {e}."
            calls = tb.calls
    finally:
        security.revoke_token(token)
    if brain != "llm":
        emit("text", {"delta": reply})
    state["history"] = (state["history"] + [{"role": "user", "content": text},
                                            {"role": "assistant", "content": reply}])[-30:]
    save_state(user["id"], state)
    cost = (usage["in"] * config.LLM_PRICE_IN + usage["out"] * config.LLM_PRICE_OUT) / 1e6
    return {"brain": brain, "tool_calls": calls, "tokens_in": usage["in"], "tokens_out": usage["out"],
            "cost_usd": cost, "latency_s": round(time.perf_counter() - started, 3), "reply": reply}
