"""FastAPI application factory and HTTP/WebSocket routes."""

import asyncio
import contextlib
import logging
import shutil
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import websockets
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from ipcamera.application.maintenance import MaintenanceService
from ipcamera.application.monitor import AudioMonitorService
from ipcamera.application.vision_monitor import VisionMonitorService
from ipcamera.delivery.auth import (
    SESSION_COOKIE_NAME,
    SESSION_TTL_SECONDS,
    sign_session,
    verify_credentials,
    verify_session,
)
from ipcamera.delivery.broadcaster import AudioStatusBroadcaster
from ipcamera.delivery.schemas import (
    CameraOut,
    ClipOut,
    NotificationSettingsOut,
    NotificationSettingsUpdateIn,
    RecordingAudioSettingsOut,
    RecordingAudioSettingsUpdateIn,
    SetupCameraCreateIn,
    SetupCameraOut,
    SetupCameraQuickPatchIn,
    SetupCameraUpdateIn,
    SetupOrderIn,
    SetupTestIn,
    SetupTestOut,
    StorageCleanupOut,
    StorageSettingsOut,
    StorageSettingsUpdateIn,
    StorageSummaryOut,
    TriggersToggleIn,
    TriggerUpdateIn,
    VisionUpdateIn,
    build_rtsp_url,
    parse_rtsp_url,
)
from ipcamera.domain.models import (
    Camera,
    NotificationSettings,
    RecordingAudioSettings,
    RecordingClip,
    StorageSettings,
)
from ipcamera.infrastructure.camera_config import YamlCameraRepository
from ipcamera.infrastructure.clip_transcoder import (
    MAX_SYNC_TRANSCODE_SECONDS,
    ClipTranscoder,
)
from ipcamera.infrastructure.clock import SystemClock
from ipcamera.infrastructure.ffmpeg_audio import FfmpegAudioSource
from ipcamera.infrastructure.ffmpeg_process import probe_video_codec
from ipcamera.infrastructure.ffmpeg_recorder import FfmpegClipRecorder
from ipcamera.infrastructure.go2rtc import Go2RtcClient, StreamQuality, browser_stream_name
from ipcamera.infrastructure.hw_encoders import detect_hardware_encoding
from ipcamera.infrastructure.notifier import NotificationDispatcher
from ipcamera.infrastructure.recordings_janitor import RecordingsJanitor
from ipcamera.infrastructure.rtsp_probe import ProbeResult, probe_rtsp_stream
from ipcamera.infrastructure.settings import AppSettings
from ipcamera.infrastructure.sqlite_repo import SqliteStorage
from ipcamera.infrastructure.yamnet import YamnetOnnxClassifier
from ipcamera.infrastructure.yolo_vision import YoloOnnxDetector

_STATIC_DIR = Path(__file__).parent / "static"
_MAINTENANCE_INTERVAL_SECONDS = 3600.0
logger = logging.getLogger(__name__)


async def _probe_cameras(
    camera_repo: YamlCameraRepository,
    recorder: FfmpegClipRecorder,
    probe_cache: dict[str, ProbeResult],
    rtsp_port: int,
) -> None:
    """Probe enabled cameras once after startup: codec, keyframe cadence, audio mode."""
    await asyncio.sleep(2.0)

    async def _check(cam: Camera) -> None:
        res = await probe_rtsp_stream(f"rtsp://127.0.0.1:{rtsp_port}/{cam.id}")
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


def create_app(
    settings: AppSettings | None = None,
    *,
    start_monitor: bool = True,
) -> FastAPI:
    """Create and configure the FastAPI application."""
    load_dotenv()
    cfg = settings or AppSettings()
    clock = SystemClock()
    broadcaster = AudioStatusBroadcaster()
    clip_transcoder = ClipTranscoder(cache_dir=cfg.data_dir / "compat_cache")
    app_loop: list[asyncio.AbstractEventLoop | None] = [None]
    maintenance_ref: list[MaintenanceService | None] = [None]
    disk_check_task: list[asyncio.Task[object] | None] = [None]

    def _schedule_post_clip_work(file_path: Path, clip_id: str, duration_seconds: float) -> None:
        clip_transcoder.schedule_warm(file_path, clip_id, duration_seconds=duration_seconds)
        maint = maintenance_ref[0]
        if maint is None:
            return
        running = disk_check_task[0]
        if running is not None and not running.done():
            return
        task: asyncio.Task[object] = asyncio.create_task(
            maint.enforce_disk_space(), name="disk-space-check"
        )
        disk_check_task[0] = task

    def _on_clip_saved(clip: RecordingClip) -> None:
        loop = app_loop[0]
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
    probe_cache: dict[str, ProbeResult] = {}
    recording_audio_default = cfg.default_recording_audio_settings()
    recording_audio_state = [storage.load_recording_audio_settings(recording_audio_default)]
    storage_settings_default = cfg.default_storage_settings()
    storage_settings_state = [storage.load_storage_settings(storage_settings_default)]
    audio_source = FfmpegAudioSource(rtsp_port=cfg.go2rtc_rtsp_port)
    recorder = FfmpegClipRecorder(
        recordings_dir=cfg.recordings_dir,
        clock=clock,
        preroll_dir=cfg.preroll_dir,
        rtsp_port=cfg.go2rtc_rtsp_port,
        audio_mode_for=lambda cid: c.audio_mode if (c := camera_repo.get(cid)) else "auto",
        recording_audio_for=lambda: recording_audio_state[0],
    )
    classifier = YamnetOnnxClassifier(cfg.models_dir)
    vision_detector = YoloOnnxDetector(cfg.models_dir)
    notifier = NotificationDispatcher(
        load_settings=storage.load_notification_settings,
        snapshot_source=go2rtc,
    )
    monitor = AudioMonitorService(
        clock=clock,
        audio_source=audio_source,
        recorder=recorder,
        clip_repo=storage,
        on_status=broadcaster.publish,
        classifier=classifier,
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
    )
    clip_codec_cache: dict[str, str | None] = {}

    def _evict_deleted_clips(clip_ids: list[str]) -> None:
        for cid in clip_ids:
            clip_codec_cache.pop(cid, None)
            clip_transcoder.evict(cid)

    janitor = RecordingsJanitor(cfg.recordings_dir, cfg.preroll_dir)
    maintenance = MaintenanceService(
        clock=clock,
        clip_store=storage,
        files=janitor,
        janitor=janitor,
        activity=recorder,
        storage_settings_for=lambda: storage_settings_state[0],
        disk_usage_for=janitor.disk_usage,
        clear_compat_cache=clip_transcoder.clear_cache,
        on_clips_deleted=_evict_deleted_clips,
        notifier=notifier,
    )
    maintenance_ref[0] = maintenance

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        app_loop[0] = asyncio.get_running_loop()
        cameras = camera_repo.list_all()
        maintenance_task: asyncio.Task[None] | None = None
        probe_task: asyncio.Task[None] | None = None
        warm_task: asyncio.Task[None] | None = None
        if start_monitor:
            go2rtc.set_hardware_encoding(await detect_hardware_encoding())
            await go2rtc.sync_streams(cameras)
            for cam in cameras:
                monitor.start_camera(cam)
                vision_monitor.start_camera(cam)
            maintenance_task = asyncio.create_task(
                _maintenance_loop(maintenance),
                name="maintenance",
            )
            probe_task = asyncio.create_task(
                _probe_cameras(camera_repo, recorder, probe_cache, cfg.go2rtc_rtsp_port),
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

            warm_task = asyncio.create_task(_warm_recent_hevc(), name="compat-warm-recent")
        try:
            yield
        finally:
            for bg_task in (maintenance_task, probe_task, warm_task, disk_check_task[0]):
                if bg_task is not None:
                    bg_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await bg_task
            await clip_transcoder.close()
            await monitor.stop_all()
            await vision_monitor.stop_all()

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
            or path.startswith("/static/")
        ):
            return await call_next(request)

        token = request.cookies.get(SESSION_COOKIE_NAME)
        if verify_session(token, cfg.auth_secret) is not None:
            return await call_next(request)

        if path.startswith("/api/"):
            return Response(status_code=401, content="Unauthorized")
        return RedirectResponse(url="/login", status_code=303)

    if _STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=_STATIC_DIR), name="static")

    @app.get("/login")
    async def login_page() -> FileResponse:
        return FileResponse(_STATIC_DIR / "login.html")

    @app.post("/login")
    async def login_submit(request: Request) -> Response:
        body = (await request.body()).decode("utf-8", errors="replace")
        form = parse_qs(body)
        username = form.get("username", [""])[0]
        password = form.get("password", [""])[0]
        if not verify_credentials(username, password, cfg.auth_username, cfg.auth_password):
            return RedirectResponse(url="/login?error=1", status_code=303)

        is_https = (
            request.url.scheme == "https"
            or request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower() == "https"
        )
        resp = RedirectResponse(url="/", status_code=303)
        resp.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=sign_session(username, cfg.auth_secret),
            httponly=True,
            secure=is_https,
            samesite="lax",
            max_age=SESSION_TTL_SECONDS,
        )
        return resp

    @app.post("/logout")
    async def logout() -> RedirectResponse:
        resp = RedirectResponse(url="/login", status_code=303)
        resp.delete_cookie(SESSION_COOKIE_NAME)
        return resp

    @app.get("/health")
    async def health() -> dict[str, object]:
        enabled_count = sum(1 for cam in camera_repo.list_all() if cam.enabled)
        return {"status": "ok", "cameras": enabled_count}

    @app.get("/favicon.ico")
    async def favicon() -> FileResponse:
        return FileResponse(_STATIC_DIR / "favicon.svg", media_type="image/svg+xml")

    @app.get("/manifest.webmanifest")
    async def web_manifest() -> FileResponse:
        return FileResponse(
            _STATIC_DIR / "manifest.webmanifest",
            media_type="application/manifest+json",
        )

    @app.get("/sw.js")
    async def service_worker() -> FileResponse:
        return FileResponse(
            _STATIC_DIR / "sw.js",
            media_type="application/javascript",
            headers={
                "Cache-Control": "no-cache",
                "Service-Worker-Allowed": "/",
            },
        )

    @app.get("/apple-touch-icon.png")
    @app.get("/apple-touch-icon-precomposed.png")
    async def apple_touch_icon() -> Response:
        for candidate in ("icon-180.png", "icon-192.png"):
            icon_path = _STATIC_DIR / candidate
            if icon_path.exists():
                return FileResponse(icon_path, media_type="image/png")
        return Response(status_code=204)

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(_STATIC_DIR / "index.html")

    @app.get("/recordings")
    async def recordings_page() -> FileResponse:
        return FileResponse(_STATIC_DIR / "recordings.html")

    @app.get("/settings")
    async def settings_page() -> FileResponse:
        return FileResponse(_STATIC_DIR / "settings.html")

    @app.get("/info")
    async def info_page() -> FileResponse:
        return FileResponse(_STATIC_DIR / "info.html")

    @app.get("/api/info")
    async def get_system_info() -> dict[str, object]:
        cams = [c for c in camera_repo.list_all() if c.enabled]
        camera_rows: list[dict[str, object]] = []
        for cam in cams:
            probed = probe_cache.get(cam.id)
            camera_rows.append(
                {
                    "id": cam.id,
                    "name": cam.name,
                    "title": cam.title,
                    "vendor": cam.vendor,
                    "model": cam.model,
                    "video_codec": probed.video_codec if probed else None,
                    "resolution": f"{probed.width}x{probed.height}"
                    if probed and probed.width and probed.height
                    else None,
                    "fps": probed.fps if probed else None,
                    "keyframe_interval_seconds": (
                        probed.keyframe_interval_seconds if probed else None
                    ),
                    "keyframe_warning": probed.keyframe_warning if probed else None,
                    "has_sub_stream": bool(cam.sub_rtsp_url),
                    "audio_mode": cam.audio_mode,
                    "effective_audio_mode": recorder.effective_audio_mode(cam.id),
                    "probe_detail": probed.detail if probed else None,
                    "audio_codec": probed.audio_codec if probed else None,
                    "audio_sample_rate": probed.audio_sample_rate if probed else None,
                    "audio_warning": probed.audio_warning if probed else None,
                }
            )
        rec_audio = recording_audio_state[0]
        proxy_cache = await asyncio.to_thread(clip_transcoder.cache_summary)
        return {
            "cameras": camera_rows,
            "recording_audio": RecordingAudioSettingsOut.from_domain(rec_audio).model_dump(),
            "audio_resample_profile": (
                f"AAC {rec_audio.sample_rate // 1000} kHz mono {rec_audio.bitrate}"
            ),
            "audio_copy_profile": "copy (originele AAC stream zonder hercodering)",
            "proxy_cache": proxy_cache,
        }

    @app.get("/api/setup/cameras")
    async def list_setup_cameras() -> list[SetupCameraOut]:
        return [SetupCameraOut.from_domain(cam) for cam in camera_repo.list_all()]

    @app.put("/api/setup/order")
    async def update_setup_order(payload: SetupOrderIn) -> dict[str, bool]:
        for idx, cam_id in enumerate(payload.camera_ids, start=1):
            cam = camera_repo.get(cam_id)
            if cam is not None and cam.sort_order != idx:
                updated = cam.model_copy(update={"sort_order": idx})
                await asyncio.to_thread(camera_repo.upsert, updated)
        return {"ok": True}

    @app.put("/api/setup/cameras/{camera_id}")
    async def update_setup_camera(
        camera_id: str,
        payload: SetupCameraUpdateIn,
    ) -> SetupCameraOut:
        cam = camera_repo.get(camera_id)
        if cam is None:
            raise HTTPException(status_code=404, detail="Camera not found")

        normalized_name = payload.name.strip().lower()
        if any(
            c.id != camera_id and c.name.strip().lower() == normalized_name
            for c in camera_repo.list_all()
        ):
            raise HTTPException(status_code=409, detail="Cameranaam moet uniek zijn")

        _, _, _, _, existing_pass = parse_rtsp_url(cam.rtsp_url)
        password = payload.password if payload.password not in (None, "") else existing_pass
        rtsp_url = build_rtsp_url(
            payload.host,
            payload.port,
            payload.path,
            payload.username,
            password,
        )
        sub_rtsp_url = (
            build_rtsp_url(
                payload.host,
                payload.port,
                payload.sub_path,
                payload.username,
                password,
            )
            if payload.sub_path
            else None
        )
        updated = cam.model_copy(
            update={
                "name": payload.name,
                "title": payload.title.strip(),
                "vendor": payload.vendor,
                "model": payload.model,
                "enabled": payload.enabled,
                "transcode_h264": payload.transcode_h264,
                "audio_mode": payload.audio_mode,
                "sort_order": payload.sort_order,
                "notifications_enabled": payload.notifications_enabled,
                "rtsp_url": rtsp_url,
                "sub_rtsp_url": sub_rtsp_url,
            }
        )
        await asyncio.to_thread(camera_repo.upsert, updated)
        stream_changed = (
            updated.rtsp_url != cam.rtsp_url
            or updated.sub_rtsp_url != cam.sub_rtsp_url
            or updated.enabled != cam.enabled
            or updated.transcode_h264 != cam.transcode_h264
            or updated.audio_mode != cam.audio_mode
        )
        if start_monitor:
            if stream_changed:
                await go2rtc.sync_streams(camera_repo.list_all())
                await monitor.restart_camera(updated)
                await vision_monitor.restart_camera(updated)
            else:
                monitor.update_camera(updated)
                vision_monitor.update_camera_metadata(updated)
        return SetupCameraOut.from_domain(updated)

    @app.patch("/api/setup/cameras/{camera_id}/quick", response_model=SetupCameraOut)
    async def quick_update_setup_camera(
        camera_id: str,
        payload: SetupCameraQuickPatchIn,
    ) -> SetupCameraOut:
        cam = camera_repo.get(camera_id)
        if cam is None:
            raise HTTPException(status_code=404, detail="Camera not found")

        updates: dict[str, object] = {}
        if payload.name is not None:
            clean_name = payload.name.strip()
            if not clean_name:
                raise HTTPException(status_code=422, detail="Cameranaam mag niet leeg zijn")
            if any(
                c.id != camera_id and c.name.strip().lower() == clean_name.lower()
                for c in camera_repo.list_all()
            ):
                raise HTTPException(status_code=409, detail="Cameranaam moet uniek zijn")
            updates["name"] = clean_name
        if payload.title is not None:
            updates["title"] = payload.title.strip()
        if payload.enabled is not None:
            updates["enabled"] = payload.enabled
        if payload.notifications_enabled is not None:
            updates["notifications_enabled"] = payload.notifications_enabled
        if payload.audio_mode is not None:
            updates["audio_mode"] = payload.audio_mode

        updated = cam.model_copy(update=updates)
        await asyncio.to_thread(camera_repo.upsert, updated)
        if start_monitor:
            if updated.enabled != cam.enabled:
                await go2rtc.sync_streams(camera_repo.list_all())
                await monitor.restart_camera(updated)
                await vision_monitor.restart_camera(updated)
            else:
                monitor.update_camera(updated)
                vision_monitor.update_camera_metadata(updated)
        return SetupCameraOut.from_domain(updated)

    @app.post("/api/setup/cameras", status_code=201)
    async def create_setup_camera(payload: SetupCameraCreateIn) -> SetupCameraOut:
        if camera_repo.get(payload.id) is not None:
            raise HTTPException(status_code=409, detail="Camera ID already exists")

        normalized_name = payload.name.strip().lower()
        if any(c.name.strip().lower() == normalized_name for c in camera_repo.list_all()):
            raise HTTPException(status_code=409, detail="Cameranaam moet uniek zijn")

        password = payload.password or ""
        rtsp_url = build_rtsp_url(
            payload.host,
            payload.port,
            payload.path,
            payload.username,
            password,
        )
        sub_rtsp_url = (
            build_rtsp_url(
                payload.host,
                payload.port,
                payload.sub_path,
                payload.username,
                password,
            )
            if payload.sub_path
            else None
        )
        new_cam = Camera(
            id=payload.id,
            name=payload.name,
            title=payload.title.strip(),
            vendor=payload.vendor,
            model=payload.model,
            enabled=payload.enabled,
            transcode_h264=payload.transcode_h264,
            audio_mode=payload.audio_mode,
            sort_order=payload.sort_order,
            notifications_enabled=payload.notifications_enabled,
            rtsp_url=rtsp_url,
            sub_rtsp_url=sub_rtsp_url,
        )
        await asyncio.to_thread(camera_repo.upsert, new_cam)
        if start_monitor:
            await go2rtc.sync_streams(camera_repo.list_all())
            monitor.start_camera(new_cam)
            vision_monitor.start_camera(new_cam)
        return SetupCameraOut.from_domain(new_cam)

    @app.get("/api/setup/recording-audio", response_model=RecordingAudioSettingsOut)
    async def get_recording_audio_settings() -> RecordingAudioSettingsOut:
        return RecordingAudioSettingsOut.from_domain(recording_audio_state[0])

    @app.put("/api/setup/recording-audio", response_model=RecordingAudioSettingsOut)
    async def update_recording_audio_settings(
        payload: RecordingAudioSettingsUpdateIn,
    ) -> RecordingAudioSettingsOut:
        updated = RecordingAudioSettings(
            mode=payload.mode,
            sample_rate=payload.sample_rate,
            bitrate=payload.bitrate,
        )
        await asyncio.to_thread(storage.save_recording_audio_settings, updated)
        recording_audio_state[0] = updated
        return RecordingAudioSettingsOut.from_domain(updated)

    @app.get("/api/setup/storage", response_model=StorageSettingsOut)
    async def get_storage_settings() -> StorageSettingsOut:
        return StorageSettingsOut.from_domain(storage_settings_state[0])

    @app.put("/api/setup/storage", response_model=StorageSettingsOut)
    async def update_storage_settings(
        payload: StorageSettingsUpdateIn,
    ) -> StorageSettingsOut:
        try:
            updated = StorageSettings(
                retention_days=payload.retention_days,
                max_recordings_gb=payload.max_recordings_gb,
                min_free_disk_pct=payload.min_free_disk_pct,
                free_disk_buffer_pct=payload.free_disk_buffer_pct,
                notify_on_cleanup=payload.notify_on_cleanup,
                protect_manual_recordings=payload.protect_manual_recordings,
            )
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        await asyncio.to_thread(storage.save_storage_settings, updated)
        storage_settings_state[0] = updated
        return StorageSettingsOut.from_domain(updated)

    @app.post("/api/setup/storage/cleanup", response_model=StorageCleanupOut)
    async def run_storage_cleanup() -> StorageCleanupOut:
        report = await maintenance.run(notify=False)
        summary = await get_storage_summary()
        return StorageCleanupOut(
            expired_removed=report.expired_removed,
            disk_space_removed=report.disk_space_removed,
            compat_cache_removed=report.compat_cache_removed,
            missing_removed=report.missing_removed,
            temp_files_removed=report.temp_files_removed,
            disk_free_gb=summary.disk_free_gb,
            disk_total_gb=summary.disk_total_gb,
            disk_used_pct=summary.disk_used_pct,
            recordings_gb=summary.recordings_gb,
            total_clips=summary.total_clips,
        )

    @app.get("/api/setup/notifications", response_model=NotificationSettingsOut)
    async def get_notification_settings() -> NotificationSettingsOut:
        current = await asyncio.to_thread(storage.load_notification_settings)
        return NotificationSettingsOut.from_domain(current)

    @app.put("/api/setup/notifications", response_model=NotificationSettingsOut)
    async def update_notification_settings(
        payload: NotificationSettingsUpdateIn,
    ) -> NotificationSettingsOut:
        existing = await asyncio.to_thread(storage.load_notification_settings)
        updated = NotificationSettings(
            enabled=payload.enabled,
            public_base_url=payload.public_base_url.strip(),
            cooldown_seconds=payload.cooldown_seconds,
            include_snapshot=payload.include_snapshot,
            ntfy_enabled=payload.ntfy_enabled,
            ntfy_url=payload.ntfy_url.strip() or "https://ntfy.sh",
            ntfy_topic=payload.ntfy_topic.strip(),
            ntfy_token=(
                payload.ntfy_token
                if payload.ntfy_token is not None and payload.ntfy_token != ""
                else existing.ntfy_token
            ),
            telegram_enabled=payload.telegram_enabled,
            telegram_bot_token=(
                payload.telegram_bot_token
                if payload.telegram_bot_token is not None and payload.telegram_bot_token != ""
                else existing.telegram_bot_token
            ),
            telegram_chat_id=payload.telegram_chat_id.strip(),
            email_enabled=payload.email_enabled,
            smtp_host=payload.smtp_host.strip(),
            smtp_port=payload.smtp_port,
            smtp_username=payload.smtp_username.strip(),
            smtp_password=(
                payload.smtp_password
                if payload.smtp_password is not None and payload.smtp_password != ""
                else existing.smtp_password
            ),
            smtp_from=payload.smtp_from.strip(),
            smtp_to=payload.smtp_to.strip(),
            smtp_use_tls=payload.smtp_use_tls,
            webhook_enabled=payload.webhook_enabled,
            webhook_url=payload.webhook_url.strip(),
            webhook_secret=(
                payload.webhook_secret
                if payload.webhook_secret is not None and payload.webhook_secret != ""
                else existing.webhook_secret
            ),
        )
        await asyncio.to_thread(storage.save_notification_settings, updated)
        return NotificationSettingsOut.from_domain(updated)

    @app.post("/api/setup/notifications/test")
    async def test_notification_settings() -> dict[str, list[str]]:
        current = await asyncio.to_thread(storage.load_notification_settings)
        cams = camera_repo.list_all()
        cam_id = cams[0].id if cams else "camera"
        results = await notifier.send_test(current, cam_id)
        return {"results": results}

    @app.post("/api/setup/cameras/{camera_id}/test")
    async def test_setup_camera(camera_id: str, payload: SetupTestIn) -> SetupTestOut:
        cam = camera_repo.get(camera_id)
        if cam is None:
            raise HTTPException(status_code=404, detail="Camera not found")

        _, _, _, _, existing_pass = parse_rtsp_url(cam.rtsp_url)
        password = payload.password if payload.password not in (None, "") else existing_pass
        rtsp_url = build_rtsp_url(
            payload.host,
            payload.port,
            payload.path,
            payload.username,
            password,
        )
        result = await probe_rtsp_stream(rtsp_url)
        if result.ok:
            probe_cache[camera_id] = result
            recorder.set_video_codec(camera_id, result.video_codec)
            await recorder.apply_auto_audio_mode(camera_id, result.recommended_audio_mode)
        return SetupTestOut(
            ok=result.ok,
            detail=result.detail,
            is_hevc=result.is_hevc,
            audio_codec=result.audio_codec,
            audio_sample_rate=result.audio_sample_rate,
            audio_warning=result.audio_warning,
            recommended_audio_mode=result.recommended_audio_mode if result.ok else None,
            video_codec=result.video_codec,
            width=result.width,
            height=result.height,
            fps=result.fps,
            keyframe_interval_seconds=result.keyframe_interval_seconds,
            keyframe_warning=result.keyframe_warning,
        )

    @app.get("/api/cameras")
    async def list_cameras() -> list[CameraOut]:
        return [CameraOut.from_domain(cam) for cam in camera_repo.list_all() if cam.enabled]

    @app.patch("/api/cameras/{camera_id}/trigger")
    async def update_trigger(camera_id: str, payload: TriggerUpdateIn) -> CameraOut:
        cam = camera_repo.get(camera_id)
        if cam is None:
            raise HTTPException(status_code=404, detail="Camera not found")

        updates = payload.model_dump(exclude_none=True)
        try:
            merged = cam.audio_trigger.model_dump() | updates
            # Drop legacy flags when mode is set so the validator derives them cleanly
            if "mode" in updates:
                merged.pop("enabled", None)
                merged.pop("ai_enabled", None)
            elif "enabled" in updates or "ai_enabled" in updates:
                merged.pop("mode", None)
            new_trigger = type(cam.audio_trigger).model_validate(merged)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        updated_cam = cam.model_copy(update={"audio_trigger": new_trigger})
        await asyncio.to_thread(camera_repo.upsert, updated_cam)
        if start_monitor and new_trigger.speech_bandpass != cam.audio_trigger.speech_bandpass:
            await monitor.restart_camera(updated_cam)
        else:
            monitor.update_trigger_config(camera_id, new_trigger)
        return CameraOut.from_domain(updated_cam)

    @app.patch("/api/cameras/{camera_id}/vision", response_model=CameraOut)
    async def update_vision(camera_id: str, payload: VisionUpdateIn) -> CameraOut:
        cam = camera_repo.get(camera_id)
        if cam is None:
            raise HTTPException(status_code=404, detail="Camera not found")
        updates = payload.model_dump(exclude_none=True)
        try:
            merged = cam.vision.model_dump() | updates
            new_vision = type(cam.vision).model_validate(merged)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        updated_cam = cam.model_copy(update={"vision": new_vision})
        await asyncio.to_thread(camera_repo.upsert, updated_cam)
        if start_monitor:
            await vision_monitor.restart_camera(updated_cam)
        return CameraOut.from_domain(updated_cam)

    @app.patch("/api/cameras/{camera_id}/triggers", response_model=CameraOut)
    async def toggle_camera_triggers(camera_id: str, payload: TriggersToggleIn) -> CameraOut:
        cam = camera_repo.get(camera_id)
        if cam is None:
            raise HTTPException(status_code=404, detail="Camera not found")
        updated_cam = cam.model_copy(update={"triggers_enabled": payload.triggers_enabled})
        await asyncio.to_thread(camera_repo.upsert, updated_cam)
        monitor.update_camera(updated_cam)
        if start_monitor:
            await vision_monitor.restart_camera(updated_cam)
        return CameraOut.from_domain(updated_cam)

    @app.post("/api/cameras/{camera_id}/record/start")
    async def start_manual_record(camera_id: str) -> dict[str, bool]:
        cam = camera_repo.get(camera_id)
        if cam is None or not cam.enabled:
            raise HTTPException(status_code=404, detail="Camera not found or disabled")
        await monitor.start_manual_recording(cam)
        return {"recording": True}

    @app.post("/api/cameras/{camera_id}/record/stop")
    async def stop_manual_record(camera_id: str) -> dict[str, object]:
        cam = camera_repo.get(camera_id)
        if cam is None:
            raise HTTPException(status_code=404, detail="Camera not found")
        clip = await monitor.stop_manual_recording(camera_id)
        return {"recording": False, "clip_id": clip.id if clip is not None else None}

    @app.get("/api/storage", response_model=StorageSummaryOut)
    async def get_storage_summary() -> StorageSummaryOut:
        def _collect() -> StorageSummaryOut:
            rec_dir = cfg.recordings_dir
            target = rec_dir if rec_dir.exists() else Path(".")
            usage = shutil.disk_usage(target)
            rec_bytes = (
                sum(p.stat().st_size for p in rec_dir.rglob("*.mp4") if p.is_file())
                if rec_dir.exists()
                else 0
            )
            counts = storage.get_clip_counts()
            used_pct = round((usage.used / usage.total) * 100.0, 1) if usage.total > 0 else 0.0
            gib = 1024**3
            cur_storage = storage_settings_state[0]
            return StorageSummaryOut(
                recordings_gb=round(rec_bytes / gib, 2),
                max_recordings_gb=cur_storage.max_recordings_gb,
                min_free_disk_pct=cur_storage.min_free_disk_pct,
                disk_free_gb=round(usage.free / gib, 1),
                disk_total_gb=round(usage.total / gib, 1),
                disk_used_pct=used_pct,
                total_clips=sum(counts.values()),
                clips_per_camera=counts,
            )

        return await asyncio.to_thread(_collect)

    @app.post("/api/webrtc/{camera_id}")
    async def webrtc_signaling(
        camera_id: str, request: Request, quality: StreamQuality = "main"
    ) -> Response:
        cam = camera_repo.get(camera_id)
        if cam is None or not cam.enabled:
            raise HTTPException(status_code=404, detail="Camera not found or disabled")

        sdp_offer = (await request.body()).decode("utf-8")
        try:
            sdp_answer = await go2rtc.webrtc_offer(browser_stream_name(cam, quality), sdp_offer)
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=502, detail=f"go2rtc error: {exc}") from exc
        return Response(content=sdp_answer, media_type="application/sdp")

    @app.get("/api/stream/{camera_id}")
    async def mp4_stream(camera_id: str, quality: StreamQuality = "main") -> StreamingResponse:
        cam = camera_repo.get(camera_id)
        if cam is None or not cam.enabled:
            raise HTTPException(status_code=404, detail="Camera not found or disabled")

        client = httpx.AsyncClient(timeout=None)
        req = client.build_request("GET", go2rtc.mp4_stream_url(browser_stream_name(cam, quality)))
        try:
            upstream = await client.send(req, stream=True)
            upstream.raise_for_status()
        except httpx.HTTPError as exc:
            await client.aclose()
            raise HTTPException(status_code=502, detail=f"go2rtc stream error: {exc}") from exc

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

    @app.get("/api/hls/stream.m3u8")
    async def hls_master(src: str, quality: StreamQuality = "main") -> Response:
        cam = camera_repo.get(src)
        if cam is None or not cam.enabled:
            raise HTTPException(status_code=404, detail="Camera not found or disabled")
        async with httpx.AsyncClient(base_url=cfg.go2rtc_url, timeout=35.0) as client:
            try:
                resp = await client.get(
                    "/api/stream.m3u8",
                    params={"src": browser_stream_name(cam, quality)},
                )
                resp.raise_for_status()
            except httpx.HTTPError as exc:
                raise HTTPException(status_code=502, detail=f"go2rtc HLS error: {exc}") from exc
        return Response(
            content=resp.content,
            media_type=resp.headers.get("content-type", "application/vnd.apple.mpegurl"),
        )

    @app.get("/api/hls/hls/{subpath:path}")
    async def hls_segment(subpath: str, request: Request) -> Response:
        async with httpx.AsyncClient(base_url=cfg.go2rtc_url, timeout=35.0) as client:
            try:
                resp = await client.get(
                    f"/api/hls/{subpath}",
                    params=dict(request.query_params),
                )
                resp.raise_for_status()
            except httpx.HTTPStatusError as exc:
                raise HTTPException(
                    status_code=exc.response.status_code,
                    detail="HLS segment or session not found",
                ) from exc
            except httpx.HTTPError as exc:
                raise HTTPException(status_code=502, detail=f"go2rtc HLS error: {exc}") from exc
        return Response(
            content=resp.content,
            media_type=resp.headers.get("content-type", "application/octet-stream"),
        )

    @app.get("/api/clips")
    async def list_clips(camera_id: str | None = None, limit: int | None = None) -> list[ClipOut]:
        def _load_with_proxy() -> list[ClipOut]:
            clips = storage.list_recent(camera_id=camera_id, limit=limit)
            result: list[ClipOut] = []
            for clip in clips:
                status, size_bytes = clip_transcoder.proxy_status(clip.file_path, clip.id)
                result.append(
                    ClipOut.from_domain(
                        clip,
                        proxy_status=status,
                        proxy_size_bytes=size_bytes,
                    )
                )
            return result

        return await asyncio.to_thread(_load_with_proxy)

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

    @app.get("/api/clips/{clip_id}/video")
    async def get_clip_video(
        clip_id: str,
        request: Request,
        compat: bool = False,
        stream: bool = False,
    ) -> Response:
        clip = await asyncio.to_thread(storage.get, clip_id)
        if clip is None or not clip.file_path.exists():
            raise HTTPException(status_code=404, detail="Clip not found")
        cam = camera_repo.get(clip.camera_id)
        force_compat = compat or (cam is not None and cam.transcode_h264)
        # Transcode HEVC to H.264 on demand: cached seekable MP4 for short clips (iOS 206 Range),
        # immediate fragmented stream for long uncached clips so requests never hang in pending.
        if force_compat:
            if clip_id not in clip_codec_cache:
                clip_codec_cache[clip_id] = await probe_video_codec(clip.file_path)
            if clip_codec_cache[clip_id] == "hevc":
                cached = await asyncio.to_thread(
                    clip_transcoder.cached_path_if_fresh, clip.file_path, clip_id
                )
                if cached is not None:
                    return FileResponse(cached, media_type="video/mp4")
                if stream or clip.duration_seconds > MAX_SYNC_TRANSCODE_SECONDS:
                    return StreamingResponse(
                        clip_transcoder.stream_h264(clip.file_path),
                        media_type="video/mp4",
                        headers={"Cache-Control": "no-store"},
                    )
                try:
                    compat_path = await _await_or_disconnect(
                        request, clip_transcoder.ensure_h264(clip.file_path, clip_id)
                    )
                except RuntimeError as exc:
                    raise HTTPException(status_code=500, detail=str(exc)) from exc
                if compat_path is None:
                    return Response(status_code=499)
                return FileResponse(compat_path, media_type="video/mp4")
        return FileResponse(clip.file_path, media_type="video/mp4")

    @app.get("/api/clips/{clip_id}/hls/index.m3u8")
    async def get_clip_hls_playlist(clip_id: str, request: Request) -> Response:
        clip = await asyncio.to_thread(storage.get, clip_id)
        if clip is None or not clip.file_path.exists():
            raise HTTPException(status_code=404, detail="Clip not found")
        try:
            playlist_path = await _await_or_disconnect(
                request, clip_transcoder.ensure_hls_playlist(clip.file_path, clip_id)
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

    @app.get("/api/clips/{clip_id}/hls/{segment}")
    async def get_clip_hls_segment(clip_id: str, segment: str) -> Response:
        seg_path = clip_transcoder.get_hls_segment(clip_id, segment)
        if seg_path is None:
            raise HTTPException(status_code=404, detail="HLS segment not found")
        return FileResponse(seg_path, media_type="video/mp2t")

    @app.delete("/api/clips/{clip_id}", status_code=204)
    async def delete_clip(clip_id: str) -> Response:
        deleted = await asyncio.to_thread(storage.delete, clip_id)
        if deleted is None:
            raise HTTPException(status_code=404, detail="Clip not found")
        clip_codec_cache.pop(clip_id, None)
        clip_transcoder.evict(clip_id)
        return Response(status_code=204)

    @app.websocket("/ws/audio-levels")
    async def audio_levels_ws(websocket: WebSocket) -> None:
        if cfg.auth_enabled:
            token = websocket.cookies.get(SESSION_COOKIE_NAME)
            if verify_session(token, cfg.auth_secret) is None:
                await websocket.close(code=1008)
                return
        await broadcaster.connect(websocket)
        try:
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            broadcaster.disconnect(websocket)

    @app.websocket("/ws/stream/{camera_id}")
    async def mse_stream_ws(
        websocket: WebSocket, camera_id: str, quality: StreamQuality = "main"
    ) -> None:
        if cfg.auth_enabled:
            token = websocket.cookies.get(SESSION_COOKIE_NAME)
            if verify_session(token, cfg.auth_secret) is None:
                await websocket.close(code=1008)
                return
        cam = camera_repo.get(camera_id)
        if cam is None or not cam.enabled:
            await websocket.close(code=1008)
            return

        await websocket.accept()
        ws_base = cfg.go2rtc_url.replace("http://", "ws://").replace("https://", "wss://")
        upstream_url = f"{ws_base.rstrip('/')}/api/ws?src={browser_stream_name(cam, quality)}"

        try:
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
                done, pending = await asyncio.wait(
                    {t1, t2},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in pending:
                    task.cancel()
                await asyncio.gather(*done, *pending, return_exceptions=True)
        except Exception:
            with contextlib.suppress(Exception):
                await websocket.close()

    return app
