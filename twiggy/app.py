"""One ASGI app: REST API, /mcp, Genie chat and the web page."""
import asyncio
import contextlib
import json
import os
import secrets
import time
from pathlib import Path

import httpx2

from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.routing import Mount, Route

from genie.agent import Genie
from genie.llm import LLM

from .db import DB
from .mcp_server import build_mcp
from .service import Commerce, CommerceError

WEB = Path(__file__).parent.parent / "web" / "index.html"


def sse(event: dict) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


NO_HOST_CHECK = TransportSecuritySettings(enable_dns_rebinding_protection=False)


class PerRequestMCP:
    """Serverless: no process-long session manager, so each stateless request gets its own."""

    def __init__(self, shop, base):
        self.shop, self.base = shop, base

    async def __call__(self, scope, receive, send):
        mcp = build_mcp(self.shop, self.base)
        inner = mcp.streamable_http_app(stateless_http=True, json_response=True, transport_security=NO_HOST_CHECK)
        async with mcp.session_manager.run():
            await inner(scope, receive, send)


def create_app(db_path: str | None = None, base_url: str | None = None, llm=None,
               serverless: bool = False) -> Starlette:
    base = (base_url or os.getenv("PUBLIC_BASE_URL") or "http://127.0.0.1:8000").rstrip("/")
    shop = Commerce(DB(db_path))
    # Auth is a bearer header (no cookies), so DNS-rebinding host checks are not relied on.
    if serverless:
        mcp, mcp_app = None, PerRequestMCP(shop, base)
        genie = Genie(shop, llm or LLM.from_env(), mcp_url=f"{base}/mcp",
                      transport=httpx2.ASGITransport(app=mcp_app))
    else:
        mcp = build_mcp(shop, base)
        mcp_app = mcp.streamable_http_app(stateless_http=True, transport_security=NO_HOST_CHECK)
        genie = Genie(shop, llm or LLM.from_env(), mcp_url=os.getenv("MCP_URL", f"{base}/mcp"))

    def api(fn, auth=True):
        async def endpoint(request: Request):
            try:
                if serverless:
                    shop.advance_orders()
                uid = token = None
                if auth:
                    token = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
                    uid = shop.user_for_token(token)
                    if not uid:
                        return JSONResponse({"error": "UNAUTHENTICATED"}, 401)
                body = {}
                if request.method in ("POST", "PUT"):
                    body = await request.json()
                    if not isinstance(body, dict):
                        raise ValueError("body must be a JSON object")
                result = fn(uid, token, body, request)
                return result if not isinstance(result, (dict, list)) else JSONResponse(result)
            except CommerceError as e:
                return JSONResponse({"error": e.code, "message": str(e)}, 400)
            except (ValueError, TypeError, KeyError) as e:
                return JSONResponse({"error": "BAD_REQUEST", "message": str(e)}, 400)
        return endpoint

    def signup(_, __, body, ___):
        shop.create_user(body["email"], body["password"], body)
        return {"token": shop.login(body["email"], body["password"])}

    def eval_token(_, __, body, ___):
        if os.getenv("ENABLE_EVAL_TOKEN", "1") != "1":
            return JSONResponse({"error": "DISABLED"}, 404)
        uid = shop.create_user(f"eval-{secrets.token_hex(8)}@test.invalid", secrets.token_urlsafe(16),
                               {"address": "Eval address", **body})
        return {"token": shop.issue_token(uid)}

    def profile(uid, _, body, request):
        if request.method == "PUT":
            with shop.db.tx():  # a bad phone number must not leave a half-saved profile
                shop.update_profile(uid, {k: body[k] for k in
                                          ("name", "address", "city", "diet", "allergens", "budget") if k in body})
                if "emergency_phone" in body:
                    shop.set_emergency_contact(uid, body.get("emergency_name", ""), body["emergency_phone"])
        return {**shop.profile(uid), **shop.emergency_contact(uid)}

    def cart(uid, _, body, request):
        if request.method == "POST":
            return shop.add_to_cart(uid, str(body["dish_id"]), int(body.get("quantity", 1)),
                                    "set" if body.get("mode") == "set" else "add", body.get("replace_cart") is True)
        return shop.view_cart(uid)

    def place(uid, _, body, __):
        return shop.place_order(uid, str(body["confirmation_id"]), body.get("acknowledge_high_value") is True)

    def location(uid, _, body, __):
        shop.set_location(uid, float(body["lat"]), float(body["lng"]))
        return shop.profile(uid)

    def chat(uid, token, body, _):
        async def stream():
            async for event in genie.run(uid, token, str(body["message"])[:2000]):
                yield sse(event)
        return StreamingResponse(stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})

    def order_events(uid, _, __, request):
        async def stream():
            seen = {o["order_id"]: o["status"] for o in shop.orders(uid)}
            deadline = time.monotonic() + (25 if serverless else float("inf"))  # the page reconnects
            while time.monotonic() < deadline and not await request.is_disconnected():
                if serverless:
                    shop.advance_orders()
                for o in shop.orders(uid):
                    if seen.get(o["order_id"]) != o["status"]:
                        seen[o["order_id"]] = o["status"]
                        yield sse({"type": "order_status", **o})
                yield ": ping\n\n"
                await asyncio.sleep(1)
        return StreamingResponse(stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})

    def search(uid, _, __, request):
        q = request.query_params
        kinds = {"query": str, "cuisine": str, "veg_only": lambda v: v == "true", "max_price": int,
                 "min_rating": float, "max_eta_mins": int, "limit": int}
        return shop.search(uid, **{k: f(q[k]) for k, f in kinds.items() if k in q})

    routes = [
        Route("/", lambda r: FileResponse(WEB)),
        Route("/api/signup", api(signup, auth=False), methods=["POST"]),
        Route("/api/login", api(lambda _, __, b, ___: {"token": shop.login(b["email"], b["password"])}, auth=False),
              methods=["POST"]),
        Route("/api/eval/token", api(eval_token, auth=False), methods=["POST"]),
        Route("/api/profile", api(profile), methods=["GET", "PUT"]),
        Route("/api/cities", api(lambda *_: shop.cities(), auth=False)),
        Route("/api/city/restaurants", api(lambda u, *_: shop.city_restaurants(u))),
        Route("/api/restaurants", api(search)),
        Route("/api/restaurants/{rid}/menu", api(lambda u, _, __, r: shop.menu(u, r.path_params["rid"]))),
        Route("/api/cart", api(cart), methods=["GET", "POST"]),
        Route("/api/recommendation", api(lambda u, *_: shop.recommend(u))),
        Route("/api/order/preview", api(lambda u, *_: shop.preview_order(u)), methods=["POST"]),
        Route("/api/order/place", api(place), methods=["POST"]),
        Route("/api/orders", api(lambda u, *_: shop.orders(u))),
        Route("/api/orders/events", api(order_events)),
        Route("/api/orders/{oid}/location", api(lambda u, _, __, r: shop.order_location(u, r.path_params["oid"]))),
        Route("/api/location", api(location), methods=["POST"]),
        Route("/api/chat", api(chat), methods=["POST"]),
        Mount("/", app=mcp_app),
    ]

    @contextlib.asynccontextmanager
    async def lifespan(_):
        async def simulate():
            while True:
                shop.advance_orders()
                await asyncio.sleep(1)
        if serverless:
            yield
            return
        async with mcp.session_manager.run():
            task = asyncio.create_task(simulate())
            try:
                yield
            finally:
                task.cancel()

    app = Starlette(routes=routes, lifespan=lifespan)
    app.state.shop, app.state.genie = shop, genie
    return app
