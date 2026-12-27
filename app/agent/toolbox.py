"""Genie's only route to commerce: the same MCP tools external assistants use, plus the chat's own limits."""
import json
from contextlib import asynccontextmanager

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from .. import commerce, config
from ..guardrails import block_reason

STRICTNESS = ("nonveg", "eggetarian", "veg", "jain")


class ToolFailure(Exception):
    pass


class Toolbox:
    def __init__(self, client, user: dict, state: dict, emit, message: str):
        self.client, self.user, self.state, self.emit, self.message = client, user, state, emit, message
        self.calls = 0
        self.preview: dict | None = None
        self.changed_cart = False

    @property
    def diet(self) -> str:
        """Chat can tighten the profile's diet, never loosen it."""
        said = self.state["limits"].get("diet")
        return max(filter(None, (self.user["diet"], said)), key=STRICTNESS.index)

    @property
    def allergens(self) -> set[str]:
        return set(self.user["allergens"]) | set(self.state["limits"].get("allergens", []))

    def violation(self, dish_id: str, quantity: int = 1) -> str | None:
        """Why adding this would break what the user said in this chat."""
        d, _ = commerce.get_dish(dish_id)
        if quantity > 0:
            if reason := block_reason(d, self.diet, self.allergens):
                return f"{d['name']} was not added: {reason}"
            cap = self.state["limits"].get("max_total")
            if cap:
                cart = commerce.view_cart(self.user)
                same = cart["restaurant_id"] == d["restaurant_id"]
                total = (cart["total"] if same else 0) + d["price"] * quantity
                if total > cap:
                    return f"that would make ₹{total}, over your ₹{cap} limit for this order"
        return None

    async def call(self, name: str, args: dict) -> dict:
        self.calls += 1
        args = {k: v for k, v in args.items() if v is not None}
        limits = self.state["limits"]
        self.emit("tool_call", {"name": name, "args": args})
        try:
            refusal = None
            if name == "place_order":
                refusal = "place_order runs only when the user replies yes to a preview"
            elif name == "cancel_order" and "cancel" not in self.message.lower():
                refusal = "the user did not ask to cancel"
            elif name == "add_to_cart":
                refusal = self.violation(str(args.get("dish_id", "")), int(args.get("quantity", 1)))
            elif name == "preview_order":
                cart = commerce.view_cart(self.user)
                for item in cart["items"]:
                    d, _ = commerce.get_dish(item["dish_id"])
                    if reason := block_reason(d, self.diet, self.allergens):
                        refusal = f"remove {d['name']}: {reason}"
                if (cap := limits.get("max_total")) and cart["total"] > cap:
                    refusal = f"cart is ₹{cart['total']}, over the ₹{cap} limit for this order"
            elif name in ("search_restaurants", "get_menu"):
                args["exclude_allergens"] = sorted(self.allergens | set(args.get("exclude_allergens", [])))
            if name == "search_restaurants":
                if self.diet == "veg":
                    args["veg_only"] = True
                if cap := limits.get("max_total"):
                    args["max_price"] = min(cap, args.get("max_price", cap))
                if eta := limits.get("max_eta"):
                    args["max_eta_minutes"] = min(eta, args.get("max_eta_minutes", eta))
            if refusal:
                raise ToolFailure(refusal)
            result = await self.client.call_tool(name, args)
            if result.is_error:
                raise ToolFailure(result.content[0].text.split(": ", 1)[-1])
            data = result.structured_content
        except (ToolFailure, commerce.CommerceError, ValueError) as e:
            self.emit("tool_result", {"name": name, "ok": False, "summary": str(e)})
            raise ToolFailure(str(e)) from e
        if name == "get_menu":
            data["dishes"] = [d for d in data["dishes"]
                              if not block_reason(d, self.diet, self.allergens)]
        if name in ("add_to_cart", "view_cart"):
            self.emit("cart", data)
            if name == "add_to_cart":  # any earlier preview is now out of date
                self.state["pending"] = self.preview = None
                self.changed_cart = True
        if name == "preview_order":
            self.preview = data
            self.state["pending"] = {"confirmation_id": data["confirmation_id"], "total": data["total"],
                                     "asked_twice": False}
        self.emit("tool_result", {"name": name, "ok": True, "summary": _summary(name, data)})
        return data


def _summary(name: str, data: dict) -> str:
    if name == "search_restaurants":
        return f"{len(data['restaurants'])} restaurants"
    if name == "get_menu":
        return f"{len(data['dishes'])} safe dishes"
    if name in ("add_to_cart", "view_cart", "preview_order"):
        return f"{len(data['items'])} line(s), ₹{data['total']}"
    return f"{data['order_id']}: {data['status']}"


@asynccontextmanager
async def mcp_client(mcp_app, token: str):
    """A real MCP client over an in-process HTTP transport."""
    host = config.ALLOWED_HOSTS[0] if config.ALLOWED_HOSTS else "genie.internal"
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=mcp_app),
                                  headers={"Authorization": f"Bearer {token}"}) as http:
        async with Client(streamable_http_client(f"http://{host}/mcp", http_client=http)) as client:
            yield client


def tool_specs(tools) -> list[dict]:
    """MCP tools as OpenAI-style function specs. place_order is withheld from the model."""
    return [{"type": "function", "function": {"name": t.name, "description": t.description,
                                              "parameters": json.loads(json.dumps(t.input_schema))}}
            for t in tools if t.name != "place_order"]
