"""HTML page, authentication, PWA, and health endpoints."""

import asyncio
import logging
from urllib.parse import parse_qs

from fastapi import APIRouter, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

from ipcamera.delivery.auth import (
    SESSION_COOKIE_NAME,
    SESSION_TTL_SECONDS,
    sign_session,
    verify_credentials,
)
from ipcamera.delivery.context import AppContext
from ipcamera.delivery.security import (
    LOGIN_MAX_BODY_BYTES,
    PayloadTooLargeError,
    read_limited_body,
)

logger = logging.getLogger(__name__)


def build_router(ctx: AppContext) -> APIRouter:
    """Create routes for HTML pages, login/logout, PWA assets, and ``/health``."""
    router = APIRouter()

    @router.get("/login")
    async def login_page() -> FileResponse:
        return FileResponse(ctx.static_dir / "login.html")

    @router.post("/login")
    async def login_submit(request: Request) -> Response:
        client_ip = request.client.host if request.client else "unknown"
        if ctx.login_limiter.is_blocked(client_ip):
            logger.warning("Blocked login attempt from rate-limited IP %s", client_ip)
            return Response(
                status_code=429,
                content="Too many login attempts",
                headers={"Retry-After": "300"},
            )

        try:
            raw_body = await read_limited_body(request, LOGIN_MAX_BODY_BYTES)
        except PayloadTooLargeError:
            return Response(status_code=413, content="Payload too large")

        body = raw_body.decode("utf-8", errors="replace")
        form = parse_qs(body)
        username = form.get("username", [""])[0]
        password = form.get("password", [""])[0]
        if not verify_credentials(username, password, ctx.cfg.auth_username, ctx.cfg.auth_password):
            ctx.login_limiter.record_failure(client_ip)
            logger.warning("Failed login attempt from %s for user %r", client_ip, username[:64])
            return RedirectResponse(url="/login?error=1", status_code=303)

        ctx.login_limiter.reset(client_ip)
        resp = RedirectResponse(url="/", status_code=303)
        resp.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=sign_session(
                username,
                ctx.cfg.auth_secret,
                password=ctx.cfg.auth_password,
                epoch=ctx.session_epoch,
            ),
            httponly=True,
            secure=ctx.is_https(request),
            samesite="lax",
            max_age=SESSION_TTL_SECONDS,
        )
        return resp

    @router.post("/logout")
    async def logout(request: Request) -> RedirectResponse:
        new_epoch = await asyncio.to_thread(ctx.storage.bump_session_epoch)
        ctx.session_epoch = max(ctx.session_epoch, new_epoch)
        resp = RedirectResponse(url="/login", status_code=303)
        resp.delete_cookie(
            SESSION_COOKIE_NAME,
            httponly=True,
            secure=ctx.is_https(request),
            samesite="lax",
        )
        return resp

    @router.get("/health")
    async def health() -> JSONResponse:
        db_ok = await asyncio.to_thread(ctx.storage.ping)
        enabled_ids = [cam.id for cam in ctx.camera_repo.list_all() if cam.enabled]
        online_count, offline_count = ctx.health_monitor.counts(enabled_ids)
        if not db_ok:
            status = "error"
            http_status = 503
        elif offline_count > 0:
            status = "degraded"
            http_status = 200
        else:
            status = "ok"
            http_status = 200
        return JSONResponse(
            status_code=http_status,
            content={
                "status": status,
                "db_ok": db_ok,
                "cameras": len(enabled_ids),
                "online_cameras": online_count,
                "offline_cameras": offline_count,
            },
        )

    @router.get("/favicon.ico")
    async def favicon() -> FileResponse:
        return FileResponse(ctx.static_dir / "favicon.svg", media_type="image/svg+xml")

    @router.get("/manifest.webmanifest")
    async def web_manifest() -> FileResponse:
        return FileResponse(
            ctx.static_dir / "manifest.webmanifest",
            media_type="application/manifest+json",
        )

    @router.get("/sw.js")
    async def service_worker() -> FileResponse:
        return FileResponse(
            ctx.static_dir / "sw.js",
            media_type="application/javascript",
            headers={
                "Cache-Control": "no-cache",
                "Service-Worker-Allowed": "/",
            },
        )

    @router.get("/apple-touch-icon.png")
    @router.get("/apple-touch-icon-precomposed.png")
    async def apple_touch_icon() -> Response:
        for candidate in ("icon-180.png", "icon-192.png"):
            icon_path = ctx.static_dir / candidate
            if icon_path.exists():
                return FileResponse(icon_path, media_type="image/png")
        return Response(status_code=204)

    @router.get("/")
    async def index() -> FileResponse:
        return FileResponse(ctx.static_dir / "index.html")

    @router.get("/recordings")
    async def recordings_page() -> FileResponse:
        return FileResponse(ctx.static_dir / "recordings.html")

    @router.get("/settings")
    async def settings_page() -> FileResponse:
        return FileResponse(ctx.static_dir / "settings.html")

    @router.get("/info")
    async def info_page() -> FileResponse:
        return FileResponse(ctx.static_dir / "info.html")

    return router
