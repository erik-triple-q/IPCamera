"""Live media proxy endpoints (WebRTC, fMP4, HLS) and WebSocket streams."""

import asyncio
import contextlib
import logging
import re
from collections.abc import AsyncIterator

import httpx
import websockets
from fastapi import APIRouter, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse

from ipcamera.delivery.auth import SESSION_COOKIE_NAME
from ipcamera.delivery.context import AppContext
from ipcamera.delivery.security import (
    WEBRTC_MAX_BODY_BYTES,
    PayloadTooLargeError,
    is_ws_origin_allowed,
    read_limited_body,
)
from ipcamera.infrastructure.go2rtc import StreamQuality, browser_stream_name

_GO2RTC_HLS_SUBPATH_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]*\.(?:m3u8|ts|mp4|m4s)\Z")
_GO2RTC_HLS_ALLOWED_PARAMS = frozenset({"id", "n", "m", "mp4"})
logger = logging.getLogger(__name__)


async def _reject_bad_ws_origin(websocket: WebSocket) -> bool:
    if is_ws_origin_allowed(websocket):
        return False
    logger.warning(
        "WebSocket origin rejected for %s (origin=%r, host=%r, xfp=%r)",
        websocket.url.path,
        websocket.headers.get("origin"),
        websocket.headers.get("host"),
        websocket.headers.get("x-forwarded-proto"),
    )
    await websocket.close(code=1008)
    return True


def build_router(ctx: AppContext) -> APIRouter:
    """Create routes for live video relay and telemetry/video WebSockets."""
    router = APIRouter()

    @router.post("/api/webrtc/{camera_id}")
    async def webrtc_signaling(
        camera_id: str, request: Request, quality: StreamQuality = "main"
    ) -> Response:
        cam = ctx.camera_repo.get(camera_id)
        if cam is None or not cam.enabled:
            raise HTTPException(status_code=404, detail="Camera not found or disabled")

        try:
            raw_offer = await read_limited_body(request, WEBRTC_MAX_BODY_BYTES)
        except PayloadTooLargeError:
            return Response(status_code=413, content="Payload too large")
        try:
            sdp_offer = raw_offer.decode("utf-8")
        except UnicodeDecodeError:
            return Response(status_code=400, content="Invalid SDP encoding")
        try:
            sdp_answer = await ctx.go2rtc.webrtc_offer(browser_stream_name(cam, quality), sdp_offer)
        except httpx.HTTPError as exc:
            logger.warning("go2rtc WebRTC offer failed for %s: %s", camera_id, type(exc).__name__)
            raise HTTPException(status_code=502, detail="Upstream stream error") from exc
        return Response(content=sdp_answer, media_type="application/sdp")

    @router.get("/api/stream/{camera_id}")
    async def mp4_stream(camera_id: str, quality: StreamQuality = "main") -> StreamingResponse:
        cam = ctx.camera_repo.get(camera_id)
        if cam is None or not cam.enabled:
            raise HTTPException(status_code=404, detail="Camera not found or disabled")

        client = httpx.AsyncClient(timeout=None)
        req = client.build_request(
            "GET", ctx.go2rtc.mp4_stream_url(browser_stream_name(cam, quality))
        )
        try:
            upstream = await client.send(req, stream=True)
            upstream.raise_for_status()
        except httpx.HTTPError as exc:
            await client.aclose()
            logger.warning("go2rtc MP4 stream failed for %s: %s", camera_id, type(exc).__name__)
            raise HTTPException(status_code=502, detail="Upstream stream error") from exc

        async def _iter_chunks() -> AsyncIterator[bytes]:
            try:
                async for chunk in upstream.aiter_bytes(chunk_size=65536):
                    yield chunk
            except asyncio.CancelledError:
                raise
            finally:
                with contextlib.suppress(Exception):
                    await upstream.aclose()
                with contextlib.suppress(Exception):
                    await client.aclose()

        return StreamingResponse(
            _iter_chunks(),
            media_type=upstream.headers.get("content-type", "video/mp4"),
        )

    @router.get("/api/hls/stream.m3u8")
    async def hls_master(src: str, quality: StreamQuality = "main") -> Response:
        cam = ctx.camera_repo.get(src)
        if cam is None or not cam.enabled:
            raise HTTPException(status_code=404, detail="Camera not found or disabled")
        try:
            resp = await ctx.go2rtc.hls_master(browser_stream_name(cam, quality))
        except httpx.HTTPError as exc:
            logger.warning("go2rtc HLS master failed for %s: %s", src, type(exc).__name__)
            raise HTTPException(status_code=502, detail="Upstream stream error") from exc
        return Response(
            content=resp.content,
            media_type=resp.headers.get("content-type", "application/vnd.apple.mpegurl"),
        )

    @router.get("/api/hls/hls/{subpath:path}")
    async def hls_segment(subpath: str, request: Request) -> Response:
        scope_path = request.scope.get("path")
        if (
            _GO2RTC_HLS_SUBPATH_RE.fullmatch(subpath) is None
            or not isinstance(scope_path, str)
            or not scope_path.endswith(f"/api/hls/hls/{subpath}")
        ):
            raise HTTPException(status_code=400, detail="Invalid HLS segment path")
        params = {k: v for k, v in request.query_params.items() if k in _GO2RTC_HLS_ALLOWED_PARAMS}
        try:
            resp = await ctx.go2rtc.hls_segment(subpath, params)
        except httpx.HTTPStatusError as exc:
            raise HTTPException(
                status_code=exc.response.status_code,
                detail="HLS segment or session not found",
            ) from exc
        except httpx.HTTPError as exc:
            logger.warning("go2rtc HLS segment failed: %s", type(exc).__name__)
            raise HTTPException(status_code=502, detail="Upstream stream error") from exc
        return Response(
            content=resp.content,
            media_type=resp.headers.get("content-type", "application/octet-stream"),
        )

    @router.websocket("/ws/audio-levels")
    async def audio_levels_ws(websocket: WebSocket) -> None:
        if await _reject_bad_ws_origin(websocket):
            return
        if ctx.cfg.auth_enabled:
            token = websocket.cookies.get(SESSION_COOKIE_NAME)
            if not ctx.is_authenticated(token):
                await websocket.close(code=1008)
                return
        if not await ctx.broadcaster.connect(websocket):
            return
        try:
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            ctx.broadcaster.disconnect(websocket)

    @router.websocket("/ws/stream/{camera_id}")
    async def mse_stream_ws(
        websocket: WebSocket, camera_id: str, quality: StreamQuality = "main"
    ) -> None:
        if await _reject_bad_ws_origin(websocket):
            return
        if ctx.cfg.auth_enabled:
            token = websocket.cookies.get(SESSION_COOKIE_NAME)
            if not ctx.is_authenticated(token):
                await websocket.close(code=1008)
                return
        cam = ctx.camera_repo.get(camera_id)
        if cam is None or not cam.enabled:
            await websocket.close(code=1008)
            return

        if ctx.active_stream_ws >= ctx.max_stream_ws_clients():
            await websocket.close(code=1013)
            return
        ctx.active_stream_ws += 1
        try:
            await websocket.accept()
            ws_base = ctx.cfg.go2rtc_url.replace("http://", "ws://").replace("https://", "wss://")
            upstream_url = f"{ws_base.rstrip('/')}/api/ws?src={browser_stream_name(cam, quality)}"

            async with websockets.connect(upstream_url, open_timeout=5.0) as upstream:

                async def _client_to_upstream() -> None:
                    while True:
                        msg = await websocket.receive()
                        if msg.get("type") == "websocket.disconnect":
                            break
                        if "text" in msg and msg["text"] is not None:
                            await upstream.send(msg["text"])
                        elif "bytes" in msg and msg["bytes"] is not None:
                            await upstream.send(msg["bytes"])

                async def _upstream_to_client() -> None:
                    try:
                        async for data in upstream:
                            if isinstance(data, bytes):
                                await websocket.send_bytes(data)
                            else:
                                await websocket.send_text(data)
                    except WebSocketDisconnect:
                        return

                t1 = asyncio.create_task(_client_to_upstream())
                t2 = asyncio.create_task(_upstream_to_client())
                try:
                    await asyncio.wait(
                        {t1, t2},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                finally:
                    for task in (t1, t2):
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(t1, t2, return_exceptions=True)
        except Exception:
            with contextlib.suppress(Exception):
                await websocket.close()
        finally:
            ctx.active_stream_ws -= 1

    return router
