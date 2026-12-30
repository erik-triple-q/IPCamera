"""Shared typed dependency context for FastAPI delivery routers."""

import asyncio
import hmac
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
from ipcamera.infrastructure.clip_transcoder import ClipTranscoder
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

ProbeRtspFn = Callable[..., Awaitable[ProbeResult]]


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
