"""Application service for camera-side ONVIF PullPoint event monitoring."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from ipcamera.application.ports import (
    ClipRecorder,
    ClipRepository,
    Clock,
    Notifier,
    OnvifEventSource,
)
from ipcamera.application.task_utils import BackgroundTaskGroup
from ipcamera.domain.models import Camera, NotificationEvent
from ipcamera.domain.onvif_events import OnvifNotificationEvent

logger = logging.getLogger(__name__)

_RECORDER_HOLDER = "onvif"
_BACKOFF_STEPS_SECONDS: tuple[float, ...] = (3.0, 6.0, 12.0, 30.0)
_WATCHER_INTERVAL_SECONDS = 1.0


@dataclass(frozen=True, slots=True)
class OnvifStatusEvent:
    """Real-time ONVIF event update pushed to connected UI clients."""

    camera_id: str
    timestamp: datetime
    event_type: str | None = None
    recording: bool = False
    remaining_seconds: float | None = None
    max_remaining_seconds: float | None = None
    trigger_reason: str | None = None


class OnvifEventMonitorService:
    """Consumes camera ONVIF PullPoint events and drives holder='onvif' recordings."""

    def __init__(
        self,
        clock: Clock,
        event_source: OnvifEventSource,
        recorder: ClipRecorder | None = None,
        clip_repo: ClipRepository | None = None,
        on_status: Callable[[OnvifStatusEvent], None] | None = None,
        notifier: Notifier | None = None,
        *,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._clock = clock
        self._event_source = event_source
        self._recorder = recorder
        self._clip_repo = clip_repo
        self._on_status = on_status
        self._notifier = notifier
        self._sleep_fn = sleep_fn
        self._cameras: dict[str, Camera] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._watchers: dict[str, asyncio.Task[None]] = {}
        self._recording_started_at: dict[str, datetime] = {}
        self._recording_until: dict[str, datetime] = {}
        self._recording_hard_cap: dict[str, datetime] = {}
        self._recording_reason: dict[str, str] = {}
        self._cooldown_until: dict[str, datetime] = {}
        self._bg_tasks = BackgroundTaskGroup()

    def start_camera(self, camera: Camera) -> None:
        """Start ONVIF PullPoint monitoring if enabled on the camera."""
        self._cameras[camera.id] = camera
        if (
            not camera.enabled
            or not camera.triggers_enabled
            or not camera.onvif.enabled
            or camera.id in self._tasks
        ):
            return
        logger.info(
            "ONVIF monitor started for %s (port=%d, events=%s)",
            camera.id,
            camera.onvif.port,
            [e.value for e in camera.onvif.events] or ["all"],
        )
        self._tasks[camera.id] = asyncio.create_task(
            self._run_camera_loop(camera.id),
            name=f"onvif-monitor-{camera.id}",
        )

    async def stop_camera(self, camera_id: str) -> None:
        """Stop ONVIF PullPoint monitoring and finalize any active recording."""
        task = self._tasks.pop(camera_id, None)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await self._cancel_watcher(camera_id)
        if camera_id in self._recording_until:
            await self._finalize_recording(camera_id, apply_cooldown=False)
        self._cooldown_until.pop(camera_id, None)
        self._emit_status(camera_id, self._clock.now(), None)

    def update_camera_metadata(self, camera: Camera) -> None:
        """Update cached camera metadata without restarting PullPoint polling."""
        self._cameras[camera.id] = camera

    async def restart_camera(self, camera: Camera) -> None:
        """Restart ONVIF monitoring with updated camera configuration."""
        await self.stop_camera(camera.id)
        self.start_camera(camera)

    async def stop_all(self) -> None:
        """Cancel all stream loops, watchers, and pending notification tasks."""
        tasks = list(self._tasks.values())
        self._tasks.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        watchers = list(self._watchers.values())
        self._watchers.clear()
        for watcher in watchers:
            watcher.cancel()
        if watchers:
            await asyncio.gather(*watchers, return_exceptions=True)

        for camera_id in list(self._recording_until):
            await self._finalize_recording(camera_id, apply_cooldown=False)
        self._cooldown_until.clear()
        await self._bg_tasks.cancel_all()

    async def _run_camera_loop(self, camera_id: str) -> None:
        attempt = 0
        while True:
            camera = self._cameras.get(camera_id)
            if (
                camera is None
                or not camera.enabled
                or not camera.triggers_enabled
                or not camera.onvif.enabled
            ):
                return
            try:
                async for batch in self._event_source.stream_events(camera):
                    attempt = 0
                    current = self._cameras.get(camera_id)
                    if (
                        current is None
                        or not current.enabled
                        or not current.triggers_enabled
                        or not current.onvif.enabled
                    ):
                        return
                    if batch:
                        await self.process_events(current, batch)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                delay = _BACKOFF_STEPS_SECONDS[min(attempt, len(_BACKOFF_STEPS_SECONDS) - 1)]
                attempt += 1
                logger.warning(
                    "ONVIF stream error for camera %s (%s); retrying in %.0fs",
                    camera_id,
                    type(exc).__name__,
                    delay,
                )
                await self._sleep_fn(delay)

    async def process_events(
        self,
        camera: Camera,
        events: list[OnvifNotificationEvent],
    ) -> list[OnvifNotificationEvent]:
        """Filter a batch of ONVIF events and drive start/extend recording rules."""
        self._cameras.setdefault(camera.id, camera)
        now = self._clock.now()
        onvif_cfg = camera.onvif
        allowed = set(onvif_cfg.events)
        matched = [
            ev
            for ev in events
            if ev.active
            and ev.property_operation != "Initialized"
            and (not allowed or ev.event_type in allowed)
        ]
        if not matched:
            return []

        cooldown_until = self._cooldown_until.get(camera.id)
        in_cooldown = cooldown_until is not None and now < cooldown_until
        if camera.id not in self._recording_until and in_cooldown:
            return matched

        top_reason = matched[0].event_type.value
        if self._recorder is not None:
            await self._start_or_extend_recording(camera, now, top_reason)
        self._emit_status(camera.id, now, top_reason)
        return matched

    async def _start_or_extend_recording(
        self,
        camera: Camera,
        now: datetime,
        reason: str,
    ) -> None:
        assert self._recorder is not None
        onvif_cfg = camera.onvif
        if camera.id not in self._recording_until:
            started = await self._recorder.start(
                camera.id,
                now,
                trigger_reason=reason,
                holder=_RECORDER_HOLDER,
            )
            if not started:
                return
            self._recording_started_at[camera.id] = now
            self._recording_until[camera.id] = now + timedelta(
                seconds=onvif_cfg.record_duration_seconds
            )
            self._recording_hard_cap[camera.id] = now + timedelta(
                seconds=onvif_cfg.max_duration_seconds
            )
            self._recording_reason[camera.id] = reason
            self._ensure_watcher(camera.id)
            logger.info("ONVIF trigger START for %s (reason=%s)", camera.id, reason)
            if self._notifier is not None and camera.notifications_enabled:
                self._bg_tasks.spawn(
                    self._notifier.notify(
                        NotificationEvent(
                            camera_id=camera.id,
                            camera_name=camera.name,
                            reason=reason,
                            timestamp=now,
                        )
                    ),
                    name=f"notify-onvif-{camera.id}",
                )
            return

        started_at = self._recording_started_at[camera.id]
        hard_cap = started_at + timedelta(seconds=onvif_cfg.max_duration_seconds)
        self._recording_hard_cap[camera.id] = hard_cap
        current_until = self._recording_until[camera.id]
        if now >= current_until or now >= hard_cap:
            await self._finalize_recording(camera.id, apply_cooldown=True)
            return
        if onvif_cfg.extend_on_retrigger:
            desired_until = min(
                hard_cap,
                now + timedelta(seconds=onvif_cfg.extend_tail_seconds),
            )
            if desired_until > current_until:
                self._recording_until[camera.id] = desired_until
                logger.debug(
                    "ONVIF trigger EXTEND for %s (reason=%s, remaining=%.1fs)",
                    camera.id,
                    reason,
                    max(0.0, (desired_until - now).total_seconds()),
                )

    def _ensure_watcher(self, camera_id: str) -> None:
        existing = self._watchers.get(camera_id)
        if existing is not None and not existing.done():
            return
        self._watchers[camera_id] = asyncio.create_task(
            self._watch_recording(camera_id),
            name=f"onvif-watcher-{camera_id}",
        )

    async def _cancel_watcher(self, camera_id: str) -> None:
        watcher = self._watchers.pop(camera_id, None)
        if watcher is not None and watcher is not asyncio.current_task():
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)

    async def _watch_recording(self, camera_id: str) -> None:
        try:
            while camera_id in self._recording_until:
                await self._sleep_fn(_WATCHER_INTERVAL_SECONDS)
                now = self._clock.now()
                until = self._recording_until.get(camera_id)
                if until is None:
                    return
                hard_cap = self._recording_hard_cap.get(camera_id)
                effective_until = min(until, hard_cap) if hard_cap is not None else until
                if now >= effective_until:
                    await self._finalize_recording(camera_id, apply_cooldown=True)
                    self._emit_status(camera_id, now, None)
                    return
                self._emit_status(camera_id, now, None)
        except asyncio.CancelledError:
            raise
        finally:
            if self._watchers.get(camera_id) is asyncio.current_task():
                self._watchers.pop(camera_id, None)

    async def _finalize_recording(self, camera_id: str, *, apply_cooldown: bool) -> None:
        self._recording_started_at.pop(camera_id, None)
        self._recording_until.pop(camera_id, None)
        self._recording_hard_cap.pop(camera_id, None)
        self._recording_reason.pop(camera_id, None)
        await self._cancel_watcher(camera_id)
        camera = self._cameras.get(camera_id)
        if apply_cooldown and camera is not None and camera.onvif.cooldown_seconds > 0:
            self._cooldown_until[camera_id] = self._clock.now() + timedelta(
                seconds=camera.onvif.cooldown_seconds
            )
        if self._recorder is None:
            return
        logger.info("ONVIF trigger STOP for %s", camera_id)
        clip = await self._recorder.stop(camera_id, -90.0, holder=_RECORDER_HOLDER)
        if clip is not None and self._clip_repo is not None:
            await asyncio.to_thread(self._clip_repo.save, clip)

    def _emit_status(
        self,
        camera_id: str,
        now: datetime,
        event_type: str | None,
    ) -> None:
        if self._on_status is None:
            return
        until = self._recording_until.get(camera_id)
        hard_cap = self._recording_hard_cap.get(camera_id)
        effective_until = min(until, hard_cap) if until and hard_cap else until
        recording = effective_until is not None and now < effective_until
        remaining = (
            max(0.0, round((effective_until - now).total_seconds(), 1))
            if recording and effective_until
            else None
        )
        max_remaining = (
            max(0.0, round((hard_cap - now).total_seconds(), 1))
            if recording and hard_cap
            else None
        )
        self._on_status(
            OnvifStatusEvent(
                camera_id=camera_id,
                timestamp=now,
                event_type=event_type,
                recording=recording,
                remaining_seconds=remaining,
                max_remaining_seconds=max_remaining,
                trigger_reason=self._recording_reason.get(camera_id) if recording else None,
            )
        )
