"""FastAPI application factory, lifecycle management, and security middleware."""

import asyncio
import contextlib
import logging
import threading
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import websockets
from dotenv import load_dotenv
from fastapi import FastAPI, Request, Response
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from ipcamera.application.health_monitor import CameraHealthMonitorService
from ipcamera.application.maintenance import MaintenanceService
from ipcamera.application.monitor import AudioMonitorService
from ipcamera.application.onvif_monitor import OnvifEventMonitorService
from ipcamera.application.vision_monitor import VisionMonitorService
from ipcamera.delivery.auth import SESSION_COOKIE_NAME
from ipcamera.delivery.broadcaster import AudioStatusBroadcaster
from ipcamera.delivery.context import AppContext
from ipcamera.delivery.routers import cameras, clips, pages_auth, setup, streams
from ipcamera.delivery.security import (
    LoginRateLimiter,
    apply_security_headers,
    is_public_static_path,
    is_same_origin_request,
    is_state_changing_method,
)
from ipcamera.domain.models import Camera, RecordingClip
from ipcamera.infrastructure.camera_config import YamlCameraRepository
from ipcamera.infrastructure.clip_transcoder import ClipTranscoder
from ipcamera.infrastructure.clock import SystemClock
from ipcamera.infrastructure.ffmpeg_audio import FfmpegAudioSource
from ipcamera.infrastructure.ffmpeg_frames import FfmpegFrameSource
from ipcamera.infrastructure.ffmpeg_recorder import FfmpegClipRecorder
from ipcamera.infrastructure.go2rtc import Go2RtcClient
from ipcamera.infrastructure.hw_encoders import detect_hardware_encoding
from ipcamera.infrastructure.notifier import NotificationDispatcher
from ipcamera.infrastructure.onvif_client import OnvifPullPointClient
from ipcamera.infrastructure.recordings_janitor import RecordingsJanitor
from ipcamera.infrastructure.rtsp_probe import (
    ProbeResult,
    probe_local_rtsp_stream,
    probe_rtsp_stream,
)
from ipcamera.infrastructure.settings import AppSettings
from ipcamera.infrastructure.silero_vad import SileroVadOnnxDetector
from ipcamera.infrastructure.sqlite_repo import SqliteStorage
from ipcamera.infrastructure.yamnet import YamnetOnnxClassifier
from ipcamera.infrastructure.yolo_vision import YoloOnnxDetector

_STATIC_DIR = Path(__file__).parent / "static"
_MAINTENANCE_INTERVAL_SECONDS = 3600.0
_MAX_STREAM_WS_CLIENTS = 32
logger = logging.getLogger(__name__)

# Re-exported module hooks for delivery tests that monkeypatch httpx/websockets/Go2RtcClient.
__all__ = [
    "Go2RtcClient",
    "_MAX_STREAM_WS_CLIENTS",
    "create_app",
    "httpx",
    "probe_rtsp_stream",
    "websockets",
]


async def _probe_cameras(
    camera_repo: YamlCameraRepository,
    recorder: FfmpegClipRecorder,
    probe_cache: dict[str, ProbeResult],
    rtsp_port: int,
    probe_semaphore: asyncio.Semaphore,
) -> None:
    """Probe enabled cameras once after startup: codec, keyframe cadence, audio mode."""
    await asyncio.sleep(2.0)

    async def _check(cam: Camera) -> None:
        async with probe_semaphore:
            res = await probe_local_rtsp_stream(rtsp_port, cam.id)
        if not res.ok:
            logger.warning("Probe failed for %s: %s", cam.id, res.detail)
            return
        probe_cache[cam.id] = res
        recorder.set_video_codec(cam.id, res.video_codec)
        await recorder.apply_auto_audio_mode(cam.id, res.recommended_audio_mode)
        logger.info("Probed %s: %s (auto audio=%s)", cam.id, res.detail, res.recommended_audio_mode)
        if res.keyframe_warning:
            logger.warning("Camera %s: %s", cam.id, res.keyframe_warning)

    await asyncio.gather(
        *(_check(c) for c in camera_repo.list_all() if c.enabled), return_exceptions=True
    )


async def _maintenance_loop(maintenance: MaintenanceService) -> None:
    """Run maintenance at startup and then hourly."""
    while True:
        try:
            await maintenance.run()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Maintenance run failed")
        await asyncio.sleep(_MAINTENANCE_INTERVAL_SECONDS)


def _log_task_failure(task: asyncio.Task[object]) -> None:
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.error(
            "Background task %s failed",
            task.get_name(),
            exc_info=(type(exc), exc, exc.__traceback__),
        )


def create_app(
    settings: AppSettings | None = None,
    *,
    start_monitor: bool = True,
) -> FastAPI:
    """Create and configure the FastAPI application."""
    load_dotenv()
    cfg = settings or AppSettings()
    allowed_loopback_ports = cfg.parsed_allowed_loopback_ports()
    probe_semaphore = asyncio.Semaphore(2)
    clock = SystemClock()
    broadcaster = AudioStatusBroadcaster()
    login_limiter = LoginRateLimiter()
    compat_cache_dir = cfg.compat_cache_dir or (cfg.recordings_dir / ".compat_cache")
    clip_transcoder = ClipTranscoder(cache_dir=compat_cache_dir)
    ctx_ref: list[AppContext] = []

    def _schedule_post_clip_work(file_path: Path, clip_id: str, duration_seconds: float) -> None:
        if not ctx_ref:
            return
        ctx = ctx_ref[0]
        if cfg.auto_warm_proxies:
            clip_transcoder.schedule_warm(file_path, clip_id, duration_seconds=duration_seconds)
        running = ctx.disk_check_task
        if running is not None and not running.done():
            return
        task: asyncio.Task[object] = asyncio.create_task(
            ctx.maintenance.enforce_disk_space(), name="disk-space-check"
        )
        task.add_done_callback(_log_task_failure)
        ctx.disk_check_task = task

    def _on_clip_saved(clip: RecordingClip) -> None:
        if not ctx_ref:
            return
        loop = ctx_ref[0].app_loop
        if start_monitor and loop is not None and not loop.is_closed() and clip.file_path.exists():
            loop.call_soon_threadsafe(
                _schedule_post_clip_work,
                clip.file_path,
                clip.id,
                clip.duration_seconds,
            )

    storage = SqliteStorage(
        cfg.data_dir / "ipcamera.db",
        on_clips_changed=broadcaster.publish_clips_changed,
        on_clip_saved=_on_clip_saved,
    )
    camera_repo = YamlCameraRepository(cfg.cameras_file, storage)
    go2rtc = Go2RtcClient(
        base_url=cfg.go2rtc_url,
        config_path=cfg.go2rtc_config_file,
        rtsp_port=cfg.go2rtc_rtsp_port,
    )
    audio_source = FfmpegAudioSource(rtsp_port=cfg.go2rtc_rtsp_port)
    frame_source = FfmpegFrameSource(rtsp_port=cfg.go2rtc_rtsp_port)
    recorder = FfmpegClipRecorder(
        recordings_dir=cfg.recordings_dir,
        clock=clock,
        preroll_dir=cfg.preroll_dir,
        rtsp_port=cfg.go2rtc_rtsp_port,
        audio_mode_for=lambda cid: c.audio_mode if (c := camera_repo.get(cid)) else "auto",
        recording_audio_for=lambda: ctx_ref[0].recording_audio,
    )
    ai_inference_lock = threading.Lock()
    classifier = YamnetOnnxClassifier(cfg.models_dir, inference_lock=ai_inference_lock)
    vad = SileroVadOnnxDetector(cfg.models_dir, inference_lock=ai_inference_lock)
    vision_detector = YoloOnnxDetector(cfg.models_dir, inference_lock=ai_inference_lock)
    notifier = NotificationDispatcher(
        load_settings=storage.load_notification_settings,
        snapshot_source=go2rtc,
        allowed_loopback_ports=allowed_loopback_ports,
    )
    monitor = AudioMonitorService(
        clock=clock,
        audio_source=audio_source,
        recorder=recorder,
        clip_repo=storage,
        on_status=broadcaster.publish,
        classifier=classifier,
        vad=vad,
        notifier=notifier,
        manual_chunk_seconds=float(cfg.manual_chunk_minutes * 60),
    )
    vision_monitor = VisionMonitorService(
        clock=clock,
        snapshot_source=go2rtc,
        detector=vision_detector,
        recorder=recorder,
        clip_repo=storage,
        on_status=broadcaster.publish_vision,
        notifier=notifier,
        frame_source=frame_source,
    )
    onvif_client = OnvifPullPointClient(allowed_loopback_ports=allowed_loopback_ports)
    onvif_monitor = OnvifEventMonitorService(
        clock=clock,
        event_source=onvif_client,
        recorder=recorder,
        clip_repo=storage,
        on_status=broadcaster.publish_onvif,
        notifier=notifier,
    )
    health_monitor = CameraHealthMonitorService(
        clock=clock,
        buffer_liveness=recorder,
        snapshot_source=go2rtc,
        load_notification_settings=storage.load_notification_settings,
        on_status=broadcaster.publish_camera_health,
        notifier=notifier,
    )
    janitor = RecordingsJanitor(cfg.recordings_dir, cfg.preroll_dir)
    maintenance = MaintenanceService(
        clock=clock,
        clip_store=storage,
        files=janitor,
        janitor=janitor,
        activity=recorder,
        storage_settings_for=lambda: ctx_ref[0].storage_settings,
        disk_usage_for=janitor.disk_usage,
        clear_compat_cache=clip_transcoder.clear_cache,
        on_clips_deleted=lambda clip_ids: ctx_ref[0].evict_deleted_clips(clip_ids),
        notifier=notifier,
    )
    ctx = AppContext(
        cfg=cfg,
        static_dir=_STATIC_DIR,
        start_monitor=start_monitor,
        allowed_loopback_ports=allowed_loopback_ports,
        probe_semaphore=probe_semaphore,
        storage=storage,
        camera_repo=camera_repo,
        go2rtc=go2rtc,
        recorder=recorder,
        monitor=monitor,
        vision_monitor=vision_monitor,
        onvif_client=onvif_client,
        onvif_monitor=onvif_monitor,
        health_monitor=health_monitor,
        maintenance=maintenance,
        broadcaster=broadcaster,
        clip_transcoder=clip_transcoder,
        notifier=notifier,
        login_limiter=login_limiter,
        probe_rtsp=lambda url, **kw: probe_rtsp_stream(url, **kw),
        max_stream_ws_clients=lambda: _MAX_STREAM_WS_CLIENTS,
        session_epoch=storage.load_session_epoch(),
        recording_audio=storage.load_recording_audio_settings(cfg.default_recording_audio_settings()),
        storage_settings=storage.load_storage_settings(cfg.default_storage_settings()),
    )
    ctx_ref.append(ctx)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        ctx.app_loop = asyncio.get_running_loop()
        cameras_list = camera_repo.list_all()
        maintenance_task: asyncio.Task[None] | None = None
        probe_task: asyncio.Task[None] | None = None
        warm_task: asyncio.Task[None] | None = None
        if start_monitor:
            go2rtc.set_hardware_encoding(await detect_hardware_encoding())
            await go2rtc.sync_streams(cameras_list)
            await asyncio.to_thread(janitor.purge_orphan_preroll_dirs, set())
            for cam in cameras_list:
                monitor.start_camera(cam)
                vision_monitor.start_camera(cam)
                onvif_monitor.start_camera(cam)
                health_monitor.start_camera(cam)
            maintenance_task = asyncio.create_task(
                _maintenance_loop(maintenance),
                name="maintenance",
            )
            probe_task = asyncio.create_task(
                _probe_cameras(
                    camera_repo,
                    recorder,
                    ctx.probe_cache,
                    cfg.go2rtc_rtsp_port,
                    probe_semaphore,
                ),
                name="camera-probe",
            )

            async def _warm_recent_hevc() -> None:
                await asyncio.sleep(5.0)
                recent = await asyncio.to_thread(
                    storage.list_recent, None, clip_transcoder.max_cached_clips
                )
                for recent_clip in recent:
                    task = clip_transcoder.schedule_warm(
                        recent_clip.file_path,
                        recent_clip.id,
                        duration_seconds=recent_clip.duration_seconds,
                    )
                    if task is not None:
                        await task

            if cfg.auto_warm_proxies:
                warm_task = asyncio.create_task(_warm_recent_hevc(), name="compat-warm-recent")
        try:
            yield
        finally:
            ctx.app_loop = None
            await health_monitor.stop_all()
            await vision_monitor.stop_all()
            await onvif_monitor.stop_all()
            await monitor.stop_all()
            for bg_task in (maintenance_task, probe_task, warm_task, ctx.disk_check_task):
                if bg_task is not None:
                    bg_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await bg_task
            await clip_transcoder.close()
            await go2rtc.close()

    app = FastAPI(title="IPCamera Viewer & Audio Recorder", lifespan=lifespan)

    @app.middleware("http")
    async def auth_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        if not cfg.auth_enabled:
            return await call_next(request)

        path = request.url.path
        if (
            path in {"/login", "/health", "/favicon.ico", "/manifest.webmanifest", "/sw.js"}
            or path.startswith("/apple-touch-icon")
            or is_public_static_path(path)
        ):
            return await call_next(request)

        token = request.cookies.get(SESSION_COOKIE_NAME)
        if ctx.is_authenticated(token):
            return await call_next(request)

        if path.startswith("/api/"):
            return Response(status_code=401, content="Unauthorized")
        return RedirectResponse(url="/login", status_code=303)

    # Starlette HTTP middleware runs LIFO: register after auth_middleware so CSRF runs first
    # and security headers/CSP are attached to auth 401/303 responses as well.
    @app.middleware("http")
    async def security_and_csrf_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        if is_state_changing_method(request.method) and not is_same_origin_request(
            request.headers,
            request.url.netloc,
            allow_none_fetch_site=(request.url.path == "/login"),
            fallback_scheme=request.url.scheme,
        ):
            logger.warning(
                "CSRF rejected %s %s (sec-fetch-site=%r, origin=%r, host=%r, xfp=%r)",
                request.method,
                request.url.path,
                request.headers.get("sec-fetch-site"),
                request.headers.get("origin"),
                request.headers.get("host"),
                request.headers.get("x-forwarded-proto"),
            )
            resp = Response(status_code=403, content="Forbidden")
            apply_security_headers(resp, request.url.path)
            return resp

        response = await call_next(request)
        apply_security_headers(response, request.url.path)
        return response

    if _STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=_STATIC_DIR), name="static")

    app.state.ctx = ctx
    app.include_router(pages_auth.build_router(ctx))
    app.include_router(setup.build_router(ctx))
    app.include_router(cameras.build_router(ctx))
    app.include_router(clips.build_router(ctx))
    app.include_router(streams.build_router(ctx))

    return app
