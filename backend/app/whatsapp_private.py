"""Private WhatsApp bridge ASGI application.

Run only behind the independently verified internal TLS proxy. Never mount this
application on the public router or enable proxy-header rewriting at the listener.
"""

from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from ipaddress import ip_address

from fastapi import FastAPI, Request
from fastapi.responses import Response

from app.api.exception_handlers import register_exception_handlers
from app.api.routes.v1.whatsapp_personal_bridge import router
from app.core.config import settings
from app.whatsapp_bridge_target_guard import require_matching_bridge_targets


@asynccontextmanager
async def private_lifespan(app: FastAPI) -> AsyncGenerator[None]:
    app.state.target_preflight_passed = False
    migration_url = settings.POSTGRES_MIGRATION_URL
    require_matching_bridge_targets(
        settings.DATABASE_URL_SYNC,
        migration_url.get_secret_value()
        if migration_url is not None
        else settings.DATABASE_URL_SYNC,
    )
    app.state.target_preflight_passed = True
    try:
        yield
    finally:
        app.state.target_preflight_passed = False


app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, lifespan=private_lifespan)
register_exception_handlers(app)


@app.middleware("http")
async def require_loopback(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """Only a local TLS proxy may connect; forwarded addresses are not trusted."""
    try:
        peer = ip_address(request.client.host) if request.client else None
    except ValueError:
        peer = None
    if peer is None or not peer.is_loopback:
        return Response(status_code=403, headers={"Cache-Control": "no-store"})
    if not getattr(request.app.state, "target_preflight_passed", False):
        return Response(status_code=503, headers={"Cache-Control": "no-store"})
    return await call_next(request)


app.include_router(router, prefix=f"{settings.API_V1_STR}/channels/whatsapp-personal/bridge")
