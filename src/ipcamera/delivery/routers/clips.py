"""Recorded clip listing, playback, HLS, and deletion endpoints."""

import asyncio
import contextlib
from collections.abc import Coroutine

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, StreamingResponse

from ipcamera.delivery.context import AppContext
from ipcamera.delivery.schemas import ClipOut
from ipcamera.infrastructure.clip_transcoder import MAX_SYNC_TRANSCODE_SECONDS
from ipcamera.infrastructure.ffmpeg_process import probe_video_codec

_CLIP_CODEC_CACHE_MAX = 1000


async def _await_or_disconnect[T](
    request: Request, coro: Coroutine[object, object, T]
) -> T | None:
    """Await ``coro`` but cancel it immediately if the HTTP client disconnects."""
    work_task: asyncio.Task[T] = asyncio.create_task(coro)

    async def _watch_disconnect() -> None:
        # Starlette exposes client disconnects only via polling request.is_disconnected().
        while not await request.is_disconnected():  # noqa: ASYNC110
            await asyncio.sleep(0.15)

    watch_task = asyncio.create_task(_watch_disconnect())
    try:
        done, _ = await asyncio.wait(
            {work_task, watch_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if work_task in done:
            return work_task.result()
        work_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await work_task
        return None
    finally:
        if not watch_task.done():
            watch_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await watch_task


def build_router(ctx: AppContext) -> APIRouter:
    """Create routes for ``/api/clips`` playback and management."""
    router = APIRouter()

    @router.get("/api/clips")
    async def list_clips(
        camera_id: str | None = None,
        limit: int = Query(default=200, ge=1, le=2000),
    ) -> list[ClipOut]:
        def _load_with_proxy() -> list[ClipOut]:
            clips = ctx.storage.list_recent(camera_id=camera_id, limit=limit)
            result: list[ClipOut] = []
            for clip in clips:
                status, size_bytes = ctx.clip_transcoder.proxy_status(clip.file_path, clip.id)
                result.append(
                    ClipOut.from_domain(
                        clip,
                        proxy_status=status,
                        proxy_size_bytes=size_bytes,
                    )
                )
            return result

        return await asyncio.to_thread(_load_with_proxy)

    @router.get("/api/clips/{clip_id}/video")
    async def get_clip_video(
        clip_id: str,
        request: Request,
        compat: bool = False,
        stream: bool = False,
    ) -> Response:
        clip = await asyncio.to_thread(ctx.storage.get, clip_id)
        if clip is None or not clip.file_path.exists():
            raise HTTPException(status_code=404, detail="Clip not found")
        cam = ctx.camera_repo.get(clip.camera_id)
        force_compat = compat or (cam is not None and cam.transcode_h264)
        if force_compat:
            if clip_id not in ctx.clip_codec_cache:
                codec = await probe_video_codec(clip.file_path)
                if clip_id not in ctx.clip_codec_cache:
                    while len(ctx.clip_codec_cache) >= _CLIP_CODEC_CACHE_MAX:
                        ctx.clip_codec_cache.pop(next(iter(ctx.clip_codec_cache)))
                    ctx.clip_codec_cache[clip_id] = codec
            if ctx.clip_codec_cache[clip_id] == "hevc":
                cached = await asyncio.to_thread(
                    ctx.clip_transcoder.cached_path_if_fresh, clip.file_path, clip_id
                )
                if cached is not None:
                    return FileResponse(cached, media_type="video/mp4")
                if stream or clip.duration_seconds > MAX_SYNC_TRANSCODE_SECONDS:
                    return StreamingResponse(
                        ctx.clip_transcoder.stream_h264(clip.file_path),
                        media_type="video/mp4",
                        headers={"Cache-Control": "no-store"},
                    )
                try:
                    compat_path = await _await_or_disconnect(
                        request, ctx.clip_transcoder.ensure_h264(clip.file_path, clip_id)
                    )
                except RuntimeError as exc:
                    raise HTTPException(status_code=500, detail=str(exc)) from exc
                if compat_path is None:
                    return Response(status_code=499)
                return FileResponse(compat_path, media_type="video/mp4")
        return FileResponse(clip.file_path, media_type="video/mp4")

    @router.get("/api/clips/{clip_id}/hls/index.m3u8")
    async def get_clip_hls_playlist(clip_id: str, request: Request) -> Response:
        clip = await asyncio.to_thread(ctx.storage.get, clip_id)
        if clip is None or not clip.file_path.exists():
            raise HTTPException(status_code=404, detail="Clip not found")
        try:
            playlist_path = await _await_or_disconnect(
                request, ctx.clip_transcoder.ensure_hls_playlist(clip.file_path, clip_id)
            )
        except RuntimeError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        if playlist_path is None:
            return Response(status_code=499)
        content = await asyncio.to_thread(playlist_path.read_text, "utf-8")
        return Response(
            content=content,
            media_type="application/vnd.apple.mpegurl",
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/api/clips/{clip_id}/hls/{segment}")
    async def get_clip_hls_segment(clip_id: str, segment: str) -> Response:
        seg_path = ctx.clip_transcoder.get_hls_segment(clip_id, segment)
        if seg_path is None:
            raise HTTPException(status_code=404, detail="HLS segment not found")
        return FileResponse(seg_path, media_type="video/mp2t")

    @router.delete("/api/clips/{clip_id}", status_code=204)
    async def delete_clip(clip_id: str) -> Response:
        deleted = await asyncio.to_thread(ctx.storage.delete, clip_id)
        if deleted is None:
            raise HTTPException(status_code=404, detail="Clip not found")
        ctx.clip_codec_cache.pop(clip_id, None)
        ctx.clip_transcoder.evict(clip_id)
        return Response(status_code=204)

    return router
