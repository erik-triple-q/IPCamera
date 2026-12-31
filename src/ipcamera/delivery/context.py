"""Shared typed dependency context for FastAPI delivery routers."""

import asyncio
import hmac
import logging
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import HTTPException, Request

from ipcamera.application.health_monitor import CameraHealthMonitorService
from ipcamera.application.maintenance import MaintenanceService
from ipcamera.application.monitor import AudioMonitorService
from ipcamera.application.onvif_monitor import OnvifEventMonitorService
from ipcamera.application.ports import OnvifEventSource
from ipcamera.application.vision_monitor import VisionMonitorService
from ipcamera.delivery.auth import verify_session
from ipcamera.delivery.broadcaster import AudioStatusBroadcaster
from ipcamera.delivery.schemas import StorageSummaryOut
from ipcamera.delivery.security import LoginRateLimiter
from ipcamera.domain.models import RecordingAudioSettings, StorageSettings
from ipcamera.infrastructure.camera_config import YamlCameraRepository
from ipcamera.infrastructure.clip_transcoder import MAX_PREWARM_DURATION_SECONDS, ClipTranscoder
from ipcamera.infrastructure.ffmpeg_process import probe_video_codec
from ipcamera.infrastructure.ffmpeg_recorder import FfmpegClipRecorder
from ipcamera.infrastructure.go2rtc import Go2RtcClient
from ipcamera.infrastructure.network_guard import (
    OutboundTargetError,
    validate_outbound_host,
    validate_outbound_url,
)
from ipcamera.infrastructure.notifier import NotificationDispatcher
from ipcamera.infrastructure.rtsp_probe import ProbeResult
from ipcamera.infrastructure.settings import AppSettings
from ipcamera.infrastructure.sqlite_repo import SqliteStorage

logger = logging.getLogger(__name__)
_CLIP_CODEC_CACHE_MAX = 1000
_HEVC_CODECS = frozenset({"hevc", "h265"})
_RECENT_PROXY_FILES_MAX = 5

ProbeRtspFn = Callable[..., Awaitable[ProbeResult]]


@dataclass(slots=True)
class ProxyBackfillProgress:
    """Live progress snapshot for background H.264 proxy probing and transcoding."""

    phase: str = "idle"
    current_clip_id: str | None = None
    current_file: str | None = None
    current_camera_id: str | None = None
    current_duration_seconds: float | None = None
    checked_count: int = 0
    total_to_check: int = 0
    completed_in_run: int = 0
    recent_files: list[str] = field(default_factory=list)


@dataclass
class AppContext:
    """Mutable application state and injected services shared across routers."""

    cfg: AppSettings
    static_dir: Path
    start_monitor: bool
    allowed_loopback_ports: frozenset[int]
    probe_semaphore: asyncio.Semaphore
    storage: SqliteStorage
    camera_repo: YamlCameraRepository
    go2rtc: Go2RtcClient
    recorder: FfmpegClipRecorder
    monitor: AudioMonitorService
    vision_monitor: VisionMonitorService
    onvif_client: OnvifEventSource
    onvif_monitor: OnvifEventMonitorService
    health_monitor: CameraHealthMonitorService
    maintenance: MaintenanceService
    broadcaster: AudioStatusBroadcaster
    clip_transcoder: ClipTranscoder
    notifier: NotificationDispatcher
    login_limiter: LoginRateLimiter
    probe_rtsp: ProbeRtspFn
    max_stream_ws_clients: Callable[[], int]
    session_epoch: int
    recording_audio: RecordingAudioSettings
    storage_settings: StorageSettings
    probe_cache: dict[str, ProbeResult] = field(default_factory=dict)
    clip_codec_cache: dict[str, str | None] = field(default_factory=dict)
    active_stream_ws: int = 0
    app_loop: asyncio.AbstractEventLoop | None = None
    disk_check_task: asyncio.Task[object] | None = None
    proxy_backfill_task: asyncio.Task[None] | None = None
    proxy_backfill_progress: ProxyBackfillProgress = field(
        default_factory=ProxyBackfillProgress
    )

    async def check_host(self, host: str, port: int, *, allow_unresolved: bool) -> None:
        """Validate outbound host/port against SSRF guardrails."""
        try:
            await validate_outbound_host(
                host,
                port,
                allowed_loopback_ports=self.allowed_loopback_ports,
                allow_unresolved=allow_unresolved,
            )
        except OutboundTargetError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    async def check_url(self, url: str, *, allow_unresolved: bool) -> None:
        """Validate outbound HTTP URL against SSRF guardrails."""
        try:
            await validate_outbound_url(
                url,
                allowed_loopback_ports=self.allowed_loopback_ports,
                allow_unresolved=allow_unresolved,
            )
        except OutboundTargetError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    def is_https(self, request: Request) -> bool:
        """Return True when the client reached the server over HTTPS."""
        return (
            request.url.scheme == "https"
            or request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower() == "https"
        )

    def is_authenticated(self, token: str | None) -> bool:
        """Return True when ``token`` matches a valid current-epoch session."""
        username = verify_session(
            token,
            self.cfg.auth_secret,
            password=self.cfg.auth_password,
            expected_epoch=self.session_epoch,
        )
        return username is not None and hmac.compare_digest(
            username.encode("utf-8"),
            self.cfg.auth_username.encode("utf-8"),
        )

    def set_clip_codec(self, clip_id: str, codec: str | None) -> None:
        """Cache a clip's probed video codec in memory with a bounded size."""
        if clip_id not in self.clip_codec_cache:
            while len(self.clip_codec_cache) >= _CLIP_CODEC_CACHE_MAX:
                self.clip_codec_cache.pop(next(iter(self.clip_codec_cache)))
        self.clip_codec_cache[clip_id] = codec.lower() if codec else None

    async def collect_proxy_cache_summary(
        self,
    ) -> dict[str, int | float | str | bool | list[str] | None]:
        """Return proxy cache disk stats plus HEVC-only coverage without running ffprobe."""
        base = await asyncio.to_thread(self.clip_transcoder.cache_summary)
        max_cached = self.clip_transcoder.max_cached_clips
        raw_active_id = base.get("active_clip_id")
        active_clip_id = raw_active_id if isinstance(raw_active_id, str) else None

        def _count_hevc() -> tuple[
            int,
            int,
            int,
            int,
            str | None,
            str | None,
            float | None,
        ]:
            clips = self.storage.list_recent(camera_id=None, limit=None)
            hevc_eligible = 0
            hevc_cached = 0
            missing = 0
            unknown = 0
            active_file: str | None = None
            active_camera_id: str | None = None
            active_duration: float | None = None
            for clip in clips:
                if active_clip_id is not None and clip.id == active_clip_id:
                    active_file = clip.file_path.name
                    active_camera_id = clip.camera_id
                    active_duration = clip.duration_seconds
                if clip.duration_seconds > MAX_PREWARM_DURATION_SECONDS:
                    continue
                if not clip.file_path.is_file():
                    continue
                raw_codec = clip.video_codec
                if raw_codec is None:
                    raw_codec = self.clip_codec_cache.get(clip.id)
                if raw_codec is None:
                    probed = self.probe_cache.get(clip.camera_id)
                    raw_codec = probed.video_codec if probed is not None else None
                codec = raw_codec.lower() if raw_codec else None
                has_proxy = (
                    self.clip_transcoder.cached_path_if_fresh(clip.file_path, clip.id) is not None
                )
                if codec is None and has_proxy:
                    codec = "hevc"
                if codec in _HEVC_CODECS:
                    if hevc_eligible < max_cached:
                        hevc_eligible += 1
                        if has_proxy:
                            hevc_cached += 1
                        else:
                            missing += 1
                elif codec is None and hevc_eligible < max_cached:
                    unknown += 1
            return (
                hevc_eligible,
                hevc_cached,
                missing,
                unknown,
                active_file,
                active_camera_id,
                active_duration,
            )

        (
            hevc_eligible,
            hevc_cached,
            missing,
            unknown,
            active_file,
            active_camera_id,
            active_duration,
        ) = await asyncio.to_thread(_count_hevc)
        backfill_running = (
            self.proxy_backfill_task is not None and not self.proxy_backfill_task.done()
        )
        progress = self.proxy_backfill_progress
        effective_phase = (
            "transcoding"
            if active_clip_id is not None and progress.phase == "idle"
            else progress.phase
        )
        return {
            **base,
            "auto_warm_enabled": self.storage_settings.auto_warm_proxies,
            "backfill_running": backfill_running,
            "backfill_phase": effective_phase,
            "current_clip_id": progress.current_clip_id or active_clip_id,
            "current_file": progress.current_file or active_file,
            "current_camera_id": progress.current_camera_id or active_camera_id,
            "current_duration_seconds": (
                progress.current_duration_seconds
                if progress.current_file is not None
                else active_duration
            ),
            "checked_count": progress.checked_count,
            "total_to_check": progress.total_to_check,
            "completed_in_run": progress.completed_in_run,
            "recent_files": list(progress.recent_files),
            "hevc_eligible_count": hevc_eligible,
            "hevc_cached_count": hevc_cached,
            "missing_count": missing,
            "unknown_codec_count": unknown,
        }

    def start_proxy_backfill(self, *, delay_seconds: float = 0.0) -> bool:
        """Start background H.264 proxy backfill for recent HEVC clips if not already running."""
        if self.proxy_backfill_task is not None and not self.proxy_backfill_task.done():
            return False
        progress = ProxyBackfillProgress(
            phase="waiting" if delay_seconds > 0 else "probing",
        )
        self.proxy_backfill_progress = progress
        self.proxy_backfill_task = asyncio.create_task(
            self._run_proxy_backfill(delay_seconds=delay_seconds),
            name="compat-warm-backfill",
        )
        return True

    async def _run_proxy_backfill(self, *, delay_seconds: float = 0.0) -> None:
        progress = self.proxy_backfill_progress
        try:
            if delay_seconds > 0:
                await asyncio.sleep(delay_seconds)
            progress.phase = "probing"
            clips = await asyncio.to_thread(self.storage.list_recent, None, None)
            progress.total_to_check = len(clips)
            hevc_seen = 0
            limit = self.clip_transcoder.max_cached_clips
            for clip in clips:
                if hevc_seen >= limit:
                    break
                progress.checked_count += 1
                if clip.duration_seconds > MAX_PREWARM_DURATION_SECONDS:
                    continue
                if not await asyncio.to_thread(clip.file_path.is_file):
                    continue
                codec = clip.video_codec or self.clip_codec_cache.get(clip.id)
                if codec is None:
                    progress.phase = "probing"
                    progress.current_clip_id = clip.id
                    progress.current_file = clip.file_path.name
                    progress.current_camera_id = clip.camera_id
                    progress.current_duration_seconds = clip.duration_seconds
                    codec = await probe_video_codec(clip.file_path)
                    if codec:
                        self.set_clip_codec(clip.id, codec)
                        await asyncio.to_thread(self.storage.set_video_codec, clip.id, codec)
                if not codec or codec.lower() not in _HEVC_CODECS:
                    continue
                hevc_seen += 1
                cached = await asyncio.to_thread(
                    self.clip_transcoder.cached_path_if_fresh,
                    clip.file_path,
                    clip.id,
                )
                if cached is not None:
                    continue
                progress.phase = "transcoding"
                progress.current_clip_id = clip.id
                progress.current_file = clip.file_path.name
                progress.current_camera_id = clip.camera_id
                progress.current_duration_seconds = clip.duration_seconds
                task = self.clip_transcoder.schedule_warm(
                    clip.file_path,
                    clip.id,
                    duration_seconds=clip.duration_seconds,
                    known_video_codec=codec,
                )
                if task is not None:
                    await task
                    after_cached = await asyncio.to_thread(
                        self.clip_transcoder.cached_path_if_fresh,
                        clip.file_path,
                        clip.id,
                    )
                    if after_cached is not None:
                        progress.completed_in_run += 1
                        progress.recent_files.insert(0, clip.file_path.name)
                        del progress.recent_files[_RECENT_PROXY_FILES_MAX:]
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Proxy cache backfill failed")
        finally:
            progress.phase = "idle"
            progress.current_clip_id = None
            progress.current_file = None
            progress.current_camera_id = None
            progress.current_duration_seconds = None

    def evict_deleted_clips(self, clip_ids: list[str]) -> None:
        """Evict codec and proxy cache entries for deleted clips."""
        for cid in clip_ids:
            self.clip_codec_cache.pop(cid, None)
            self.clip_transcoder.evict(cid)

    async def collect_storage_summary(self) -> StorageSummaryOut:
        """Compute current disk and recording storage summary off the event loop."""

        def _collect() -> StorageSummaryOut:
            rec_dir = self.cfg.recordings_dir
            target = rec_dir if rec_dir.exists() else Path(".")
            usage = shutil.disk_usage(target)
            rec_bytes = self.storage.get_total_recordings_bytes()
            counts = self.storage.get_clip_counts()
            used_pct = round((usage.used / usage.total) * 100.0, 1) if usage.total > 0 else 0.0
            gib = 1024**3
            cur_storage = self.storage_settings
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
