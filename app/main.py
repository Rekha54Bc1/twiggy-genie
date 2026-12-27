import contextlib
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from . import accounts, api, commerce, config, db, mcp_server

STATUS = {"NOT_FOUND": 404, "EMAIL_TAKEN": 409, "CART_CONFLICT": 409, "CONFIRMATION_USED": 409,
          "SECOND_CONFIRMATION_REQUIRED": 409}


def create_app() -> FastAPI:
    _, mcp_app = mcp_server.build_app()

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        db.init_db()
        if config.SEED_DEMO:
            try:
                accounts.create_user(accounts.Profile(city="Bengaluru", allergens=["peanut"]),
                                     "demo@twiggy.test", "twiggy-demo-123", "Demo")
            except commerce.CommerceError:
                pass  # already there
        async with mcp_app.router.lifespan_context(mcp_app):
            yield

    app = FastAPI(title="Twiggy Genie", lifespan=lifespan)
    app.state.mcp_app = mcp_app

    @app.exception_handler(commerce.CommerceError)
    async def commerce_error(_request: Request, e: commerce.CommerceError):
        return JSONResponse({"code": e.code, "detail": e.message}, STATUS.get(e.code, 400))

    @app.get("/health")
    def health():
        return {"ok": True}

    app.include_router(api.router)
    # Route /mcp straight to the MCP app (no trailing-slash redirect).
    app.add_route("/mcp", _Forward(mcp_app), methods=["GET", "POST", "DELETE"], include_in_schema=False)
    app.mount("/", StaticFiles(directory=Path(__file__).parent / "static", html=True), name="static")
    return app


class _Forward:
    """An ASGI endpoint (not a request function), so the MCP app gets the raw connection."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        await self.app(scope, receive, send)


app = create_app()
