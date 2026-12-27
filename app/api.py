"""REST API: auth, profile, commerce, order events and the chat stream."""
import asyncio
import json
import time
from collections import defaultdict, deque

from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from . import accounts, commerce, config, db, security
from .agent import genie

router = APIRouter(prefix="/api")
COOKIE = "tg_session"
_hits: dict[str, deque] = defaultdict(deque)


def throttle(key: str, per_minute: int) -> None:
    """In-memory, per process: enough to slow brute force on a single instance."""
    q, now = _hits[key], time.time()
    while q and q[0] < now - 60:
        q.popleft()
    if len(q) >= per_minute:
        raise HTTPException(429, "too many requests, try again in a minute")
    q.append(now)


def _ip(request: Request) -> str:
    return request.client.host if request.client else "?"


def token_from(authorization: str = Header(""), tg_session: str = Cookie("")) -> str:
    return authorization[7:] if authorization[:7].lower() == "bearer " else tg_session


def current_user(token: str = Depends(token_from)) -> dict:
    user = security.user_for_token(token)
    if not user:
        raise HTTPException(401, "sign in first")
    return user


class Signup(accounts.Profile):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=254)
    password: str = Field(min_length=8, max_length=128)
    name: str = Field("Friend", min_length=1, max_length=80)


class Login(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=128)


class CartAdd(BaseModel):
    dish_id: str
    quantity: int = 1
    replace_cart: bool = False


class PlaceOrder(BaseModel):
    confirmation_id: str
    confirm_high_value: bool = False


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=1000)


def _public(user: dict) -> dict:
    keys = ("name", "email", "city", "address", "lat", "lng", "diet", "allergens", "budget")
    return {k: user[k] for k in keys}


def _sign_in(response: Response, user_id: int) -> dict:
    token = security.issue_token(user_id)
    response.set_cookie(COOKIE, token, httponly=True, samesite="lax", secure=config.COOKIE_SECURE, max_age=7 * 86400)
    return {"token": token}


@router.post("/auth/signup", status_code=201)
def signup(body: Signup, request: Request, response: Response):
    throttle(f"signup:{_ip(request)}", 20)
    profile = accounts.Profile(**body.model_dump(exclude={"email", "password", "name"}))
    return _sign_in(response, accounts.create_user(profile, body.email, body.password, body.name))


@router.post("/auth/login")
def login(body: Login, request: Request, response: Response):
    throttle(f"login:{_ip(request)}", 10)
    user_id = accounts.login(body.email, body.password)
    if not user_id:
        raise HTTPException(401, "wrong email or password")
    return _sign_in(response, user_id)


@router.post("/auth/logout")
def logout(response: Response, token: str = Depends(token_from)):
    security.revoke_token(token)
    response.delete_cookie(COOKIE)
    return {"ok": True}


@router.post("/eval/token")
def eval_token(profile: accounts.Profile, request: Request):
    """Contract for automated tests: a fresh user with this profile, and its MCP bearer token."""
    throttle(f"eval:{_ip(request)}", config.EVAL_TOKENS_PER_MINUTE)
    return {"token": security.issue_token(accounts.create_user(profile, name="Eval"))}


@router.get("/me")
def me(user: dict = Depends(current_user)):
    return {**_public(user), "llm": genie.llm_enabled(), "history": genie.load_state(user["id"])["history"]}


@router.put("/me")
def update_me(body: accounts.Profile, user: dict = Depends(current_user)):
    accounts.update_profile(user, body)
    return {"ok": True}


@router.get("/restaurants")
def restaurants(user: dict = Depends(current_user), query: str | None = None, cuisine: str | None = None,
                veg: bool = False, max_price: int | None = None, min_rating: float | None = None,
                max_eta: int | None = None, category: str | None = None, limit: int = 20):
    return commerce.search_restaurants(user, query=query, cuisine=cuisine, veg_only=veg, max_price=max_price,
                                       min_rating=min_rating, max_eta_minutes=max_eta, category=category,
                                       limit=max(1, min(limit, 120)))


@router.get("/restaurants/{restaurant_id}/menu")
def menu(restaurant_id: str, include_blocked: bool = False, user: dict = Depends(current_user)):
    return commerce.get_menu(user, restaurant_id, include_blocked)


@router.get("/cart")
def cart(user: dict = Depends(current_user)):
    return commerce.view_cart(user)


@router.post("/cart")
def cart_add(body: CartAdd, user: dict = Depends(current_user)):
    return commerce.add_to_cart(user, body.dish_id, body.quantity, body.replace_cart)


@router.delete("/cart")
def cart_clear(user: dict = Depends(current_user)):
    commerce.clear_cart(user)
    return commerce.view_cart(user)


@router.post("/orders/preview")
def preview(user: dict = Depends(current_user)):
    return commerce.preview_order(user)


@router.post("/orders", status_code=201)
def place(body: PlaceOrder, user: dict = Depends(current_user)):
    return commerce.place_order(user, body.confirmation_id, body.confirm_high_value)


@router.get("/orders")
def orders(user: dict = Depends(current_user)):
    return commerce.list_orders(user)


@router.get("/orders/{order_id}")
def order(order_id: str, user: dict = Depends(current_user)):
    return commerce.track_order(user, order_id)


@router.post("/orders/{order_id}/cancel")
def cancel(order_id: str, user: dict = Depends(current_user)):
    return commerce.cancel_order(user, order_id)


def _sse(event: str, data) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.get("/orders/{order_id}/events")
async def order_events(order_id: str, user: dict = Depends(current_user)):
    commerce.track_order(user, order_id)  # ownership check before the stream opens

    async def stream():
        last = None
        while True:
            o = await asyncio.to_thread(commerce.track_order, user, order_id)
            if o["status"] != last:
                last = o["status"]
                yield _sse("status", o)
            if last in ("DELIVERED", "CANCELLED"):
                return
            await asyncio.sleep(1)

    return StreamingResponse(stream(), media_type="text/event-stream")


@router.post("/chat")
async def chat(body: ChatIn, request: Request, user: dict = Depends(current_user)):
    throttle(f"chat:{user['id']}", 30)
    queue: asyncio.Queue = asyncio.Queue()

    async def work():
        try:
            metrics = await genie.run_turn(request.app.state.mcp_app, user, body.message,
                                           lambda kind, data: queue.put_nowait((kind, data)))
            queue.put_nowait(("done", metrics))
        except Exception:
            genie.log.exception("chat turn failed")
            queue.put_nowait(("error", {"message": "Something went wrong. Nothing was ordered by this message "
                                                   "unless you see an order number."}))
        finally:
            queue.put_nowait(None)

    async def stream():
        task = asyncio.create_task(work())
        while item := await queue.get():
            yield _sse(*item)
        await task

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


@router.post("/chat/reset")
def reset(user: dict = Depends(current_user)):
    genie.save_state(user["id"], dict(genie.EMPTY, history=[], limits={}))
    commerce.clear_cart(user)
    return {"ok": True}
