"""Passive-first camera reachability monitor with offline/recovery notifications."""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from ipcamera.application.ports import (
    BufferLivenessSource,
    Clock,
    Notifier,
    SnapshotSource,
)
from ipcamera.application.task_utils import BackgroundTaskGroup
from ipcamera.domain.health import (
    CameraHealthSnapshot,
    CameraHealthStatus,
    CameraHealthTracker,
    CameraHealthTransition,
)
from ipcamera.domain.models import Camera, NotificationEvent, NotificationSettings

logger = logging.getLogger(__name__)

POLL_INTERVAL_SECONDS = 30.0
BUFFER_FRESH_MAX_AGE_SECONDS = 30.0
STARTUP_GRACE_SECONDS = 60.0
RECOVERY_CHECKS = 2


@dataclass(frozen=True, slots=True)
class CameraHealthEvent:
    """Real-time camera reachability change published to UI subscribers."""

    camera_id: str
    status: CameraHealthStatus
    offline_since: datetime | None = None
    last_seen_at: datetime | None = None
    checked_at: datetime | None = None


class CameraHealthMonitorService:
    """Checks enabled cameras via pre-roll freshness first, then go2rtc snapshot fallback."""

    def __init__(
        self,
        clock: Clock,
        buffer_liveness: BufferLivenessSource,
        snapshot_source: SnapshotSource,
        load_notification_settings: Callable[[], NotificationSettings],
        *,
        on_status: Callable[[CameraHealthEvent], None] | None = None,
        notifier: Notifier | None = None,
        poll_interval_seconds: float = POLL_INTERVAL_SECONDS,
        buffer_max_age_seconds: float = BUFFER_FRESH_MAX_AGE_SECONDS,
        startup_grace_seconds: float = STARTUP_GRACE_SECONDS,
        recovery_checks: int = RECOVERY_CHECKS,
    ) -> None:
        self._clock = clock
        self._buffer_liveness = buffer_liveness
        self._snapshot_source = snapshot_source
        self._load_notification_settings = load_notification_settings
        self._on_status = on_status
        self._notifier = notifier
        self._poll_interval_seconds = poll_interval_seconds
        self._buffer_max_age_seconds = buffer_max_age_seconds
        self._tracker = CameraHealthTracker(
            startup_grace_seconds=startup_grace_seconds,
            recovery_checks=recovery_checks,
        )
        self._cameras: dict[str, Camera] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._bg_tasks = BackgroundTaskGroup()

    def start_camera(self, camera: Camera) -> None:
        """Start periodic health polling for an enabled camera."""
        self._cameras[camera.id] = camera
        if not camera.enabled or camera.id in self._tasks:
            return
        self._tracker.register(camera.id, self._clock.now())
        self._tasks[camera.id] = asyncio.create_task(
            self._run_camera_loop(camera.id),
            name=f"health-monitor-{camera.id}",
        )

    def update_camera(self, camera: Camera) -> None:
        """Update cached camera metadata without restarting polling."""
        self._cameras[camera.id] = camera
        if camera.enabled:
            self._tracker.register(camera.id, self._clock.now())

    async def stop_camera(self, camera_id: str) -> None:
        """Stop polling a camera and drop it from health tracking."""
        task = self._tasks.pop(camera_id, None)
        self._tracker.remove(camera_id)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def restart_camera(self, camera: Camera) -> None:
        """Restart health polling for a camera (or stop and forget it if disabled)."""
        await self.stop_camera(camera.id)
        self.start_camera(camera)

    async def stop_all(self) -> None:
        """Cancel all health polling tasks and pending notification dispatches."""
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        await self._bg_tasks.cancel_all()

    def snapshot(self, camera_id: str) -> CameraHealthSnapshot:
        """Return the latest tracked health snapshot for ``camera_id``."""
        return self._tracker.snapshot(camera_id)

    def counts(self, camera_ids: list[str]) -> tuple[int, int]:
        """Return ``(online_count, offline_count)`` for the given camera IDs."""
        return self._tracker.counts(camera_ids)

    async def check_camera(self, camera: Camera) -> CameraHealthSnapshot:
        """Run a single passive-first health probe for ``camera``."""
        healthy = self._buffer_liveness.is_buffer_fresh(
            camera.id,
            max_age_seconds=self._buffer_max_age_seconds,
        )
        if not healthy:
            stream_name = f"{camera.id}_sub" if camera.sub_rtsp_url else camera.id
            jpeg = await self._snapshot_source.fetch_snapshot(stream_name)
            healthy = bool(jpeg)

        now = self._clock.now()
        settings = self._load_notification_settings()
        update = self._tracker.record(
            camera.id,
            healthy=healthy,
            now=now,
            offline_grace_seconds=float(settings.camera_offline_grace_seconds),
        )
        if update.status_changed and self._on_status is not None:
            self._on_status(
                CameraHealthEvent(
                    camera_id=update.snapshot.camera_id,
                    status=update.snapshot.status,
                    offline_since=update.snapshot.offline_since,
                    last_seen_at=update.snapshot.last_seen_at,
                    checked_at=update.snapshot.checked_at,
                )
            )
        if (
            update.transition != CameraHealthTransition.NONE
            and self._notifier is not None
            and settings.enabled
            and settings.notify_on_camera_offline
            and camera.notifications_enabled
        ):
            is_offline = update.transition == CameraHealthTransition.WENT_OFFLINE
            reason = "camera_offline" if is_offline else "camera_recovered"
            cooldown_key = (
                f"health:offline:{camera.id}"
                if is_offline
                else f"health:recovered:{camera.id}"
            )
            logger.warning(
                "Camera %s health transition: %s",
                camera.id,
                reason,
            )
            self._bg_tasks.spawn(
                self._notifier.notify(
                    NotificationEvent(
                        camera_id=camera.id,
                        camera_name=camera.name,
                        reason=reason,
                        timestamp=now,
                        include_snapshot=False,
                        link_path="/info" if is_offline else None,
                        cooldown_key=cooldown_key,
                    )
                ),
                name=f"notify-health-{camera.id}",
            )
        return update.snapshot

    async def _run_camera_loop(self, camera_id: str) -> None:
        while True:
            camera = self._cameras.get(camera_id)
            if camera is None or not camera.enabled:
                return
            try:
                await self.check_camera(camera)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Health check failed for camera %s", camera_id)
            await asyncio.sleep(self._poll_interval_seconds)
