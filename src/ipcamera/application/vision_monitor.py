"""Application service for periodic snapshot vision detection (person/cat/dog)."""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

import numpy as np
import numpy.typing as npt

from ipcamera.application.ports import (
    ClipRecorder,
    ClipRepository,
    Clock,
    Notifier,
    SnapshotSource,
    VideoFrameSource,
    VisionDetector,
)
from ipcamera.application.task_utils import BackgroundTaskGroup
from ipcamera.domain.models import Camera, NotificationEvent
from ipcamera.domain.vision_classes import VisionDetection
from ipcamera.infrastructure.yolo_vision import compute_motion_score, decode_gray_thumb

logger = logging.getLogger(__name__)


_RECORDER_HOLDER = "vision"
_STREAM_RETRY_SECONDS = 3.0


@dataclass(frozen=True, slots=True)
class VisionStatusEvent:
    """Real-time vision detection update pushed to connected UI clients."""

    camera_id: str
    timestamp: datetime
    label: str | None = None
    confidence: float | None = None
    count: int = 0
    recording: bool = False
    remaining_seconds: float | None = None
    max_remaining_seconds: float | None = None
    trigger_reason: str | None = None


class VisionMonitorService:
    """Polls camera snapshots, applies motion gating, and runs local YOLO detection."""

    def __init__(
        self,
        clock: Clock,
        snapshot_source: SnapshotSource,
        detector: VisionDetector,
        recorder: ClipRecorder | None = None,
        clip_repo: ClipRepository | None = None,
        on_status: Callable[[VisionStatusEvent], None] | None = None,
        notifier: Notifier | None = None,
        frame_source: VideoFrameSource | None = None,
    ) -> None:
        self._clock = clock
        self._snapshot_source = snapshot_source
        self._frame_source = frame_source
        self._detector = detector
        self._recorder = recorder
        self._clip_repo = clip_repo
        self._on_status = on_status
        self._notifier = notifier
        self._cameras: dict[str, Camera] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._prev_thumbs: dict[str, npt.NDArray[np.uint8]] = {}
        self._recording_started_at: dict[str, datetime] = {}
        self._recording_until: dict[str, datetime] = {}
        self._recording_hard_cap: dict[str, datetime] = {}
        self._recording_reason: dict[str, str] = {}
        self._consecutive_hits: dict[str, int] = {}
        self._bg_tasks = BackgroundTaskGroup()

    def start_camera(self, camera: Camera) -> None:
        """Start vision polling for a camera if enabled and detector is ready."""
        self._cameras[camera.id] = camera
        if (
            not camera.enabled
            or not camera.triggers_enabled
            or not camera.vision.enabled
            or camera.id in self._tasks
        ):
            return
        if not self._detector.is_ready():
            return
        logger.info(
            "Vision monitor started for %s (classes=%s, record_on_detect=%s)",
            camera.id,
            [c.value for c in camera.vision.classes] or ["all"],
            camera.vision.record_on_detect,
        )
        self._tasks[camera.id] = asyncio.create_task(
            self._run_camera_loop(camera.id),
            name=f"vision-monitor-{camera.id}",
        )

    async def stop_camera(self, camera_id: str) -> None:
        """Stop vision polling for a single camera."""
        task = self._tasks.pop(camera_id, None)
        self._prev_thumbs.pop(camera_id, None)
        self._consecutive_hits.pop(camera_id, None)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if camera_id in self._recording_until:
            await self._finalize_recording(camera_id)
        self._emit_status(camera_id, self._clock.now(), [])

    def update_camera_metadata(self, camera: Camera) -> None:
        """Update cached camera metadata without restarting active polling."""
        self._cameras[camera.id] = camera

    async def restart_camera(self, camera: Camera) -> None:
        """Restart vision polling with updated camera configuration."""
        await self.stop_camera(camera.id)
        self.start_camera(camera)

    async def stop_all(self) -> None:
        """Cancel all running vision polling tasks."""
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        self._prev_thumbs.clear()
        self._consecutive_hits.clear()
        for camera_id in list(self._recording_until):
            await self._finalize_recording(camera_id)
        await self._bg_tasks.cancel_all()

    async def _run_camera_loop(self, camera_id: str) -> None:
        if self._frame_source is not None:
            await self._run_stream_loop(camera_id, self._frame_source)
            return
        while True:
            camera = self._cameras.get(camera_id)
            if camera is None or not camera.enabled or not camera.vision.enabled:
                return
            stream_name = f"{camera.id}_sub" if camera.sub_rtsp_url else camera.id
            try:
                jpeg = await self._snapshot_source.fetch_snapshot(stream_name)
                if jpeg:
                    await self.process_snapshot(camera, jpeg)
                else:
                    now = self._clock.now()
                    await self._maybe_stop_recording(camera.id, now)
                    self._emit_status(camera.id, now, [])
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Vision poll error for camera %s", camera_id)
            await asyncio.sleep(camera.vision.poll_interval_seconds)

    async def _run_stream_loop(
        self,
        camera_id: str,
        frame_source: VideoFrameSource,
    ) -> None:
        while True:
            camera = self._cameras.get(camera_id)
            if camera is None or not camera.enabled or not camera.vision.enabled:
                return
            stream_name = f"{camera.id}_sub" if camera.sub_rtsp_url else camera.id
            try:
                async for jpeg in frame_source.stream_frames(
                    stream_name,
                    poll_interval_seconds=camera.vision.poll_interval_seconds,
                ):
                    current = self._cameras.get(camera_id)
                    if current is None or not current.enabled or not current.vision.enabled:
                        return
                    await self.process_snapshot(current, jpeg)
                now = self._clock.now()
                await self._maybe_stop_recording(camera_id, now)
                self._emit_status(camera_id, now, [])
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(
                    "Vision stream error for camera %s; retrying in %.0fs",
                    camera_id,
                    _STREAM_RETRY_SECONDS,
                )
                now = self._clock.now()
                await self._maybe_stop_recording(camera_id, now)
                self._emit_status(camera_id, now, [])
            await asyncio.sleep(_STREAM_RETRY_SECONDS)

    async def process_snapshot(self, camera: Camera, jpeg_bytes: bytes) -> list[VisionDetection]:
        """Evaluate a JPEG snapshot through motion gate and YOLO detector."""
        now = self._clock.now()
        vision_cfg = camera.vision
        already_recording = camera.id in self._recording_until

        if vision_cfg.motion_threshold > 0.0:
            thumb = await asyncio.to_thread(decode_gray_thumb, jpeg_bytes)
            prev = self._prev_thumbs.get(camera.id)
            self._prev_thumbs[camera.id] = thumb
            pending_confirm = (
                0 < self._consecutive_hits.get(camera.id, 0) < vision_cfg.min_consecutive_frames
            )
            keep_checking = already_recording and vision_cfg.extend_on_retrigger
            if (
                prev is not None
                and not pending_confirm
                and not keep_checking
                and compute_motion_score(prev, thumb) < vision_cfg.motion_threshold
            ):
                self._consecutive_hits[camera.id] = 0
                await self._maybe_stop_recording(camera.id, now)
                self._emit_status(camera.id, now, [])
                return []

        raw = await asyncio.to_thread(
            self._detector.detect_jpeg,
            jpeg_bytes,
            vision_cfg.min_confidence,
        )
        matched = (
            [d for d in raw if d.category in vision_cfg.classes] if vision_cfg.classes else raw
        )

        if matched:
            hits = self._consecutive_hits.get(camera.id, 0) + 1
            self._consecutive_hits[camera.id] = hits
        else:
            hits = 0
            self._consecutive_hits[camera.id] = 0

        confirmed = (
            matched if (already_recording or hits >= vision_cfg.min_consecutive_frames) else []
        )

        if vision_cfg.record_on_detect and self._recorder is not None:
            if confirmed:
                await self._start_or_extend_recording(camera, now, confirmed[0].category.value)
            else:
                await self._maybe_stop_recording(camera.id, now)

        self._emit_status(camera.id, now, confirmed)
        return confirmed

    def _emit_status(
        self,
        camera_id: str,
        now: datetime,
        detections: list[VisionDetection],
    ) -> None:
        if self._on_status is None:
            return
        top = detections[0] if detections else None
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
            max(0.0, round((hard_cap - now).total_seconds(), 1)) if recording and hard_cap else None
        )
        self._on_status(
            VisionStatusEvent(
                camera_id=camera_id,
                timestamp=now,
                label=top.label if top is not None else None,
                confidence=top.confidence if top is not None else None,
                count=len(detections),
                recording=recording,
                remaining_seconds=remaining,
                max_remaining_seconds=max_remaining,
                trigger_reason=self._recording_reason.get(camera_id) if recording else None,
            )
        )

    async def _start_or_extend_recording(
        self,
        camera: Camera,
        now: datetime,
        reason: str,
    ) -> None:
        assert self._recorder is not None
        vision_cfg = camera.vision
        is_new = camera.id not in self._recording_until
        if is_new:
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
                seconds=vision_cfg.record_duration_seconds
            )
            self._recording_hard_cap[camera.id] = now + timedelta(
                seconds=vision_cfg.max_duration_seconds
            )
            self._recording_reason[camera.id] = reason
            logger.info("Vision trigger START for %s (reason=%s)", camera.id, reason)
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
                    name=f"notify-vision-{camera.id}",
                )
            return

        started_at = self._recording_started_at[camera.id]
        hard_cap = started_at + timedelta(seconds=vision_cfg.max_duration_seconds)
        self._recording_hard_cap[camera.id] = hard_cap
        current_until = self._recording_until[camera.id]
        if now >= current_until or now >= hard_cap:
            await self._finalize_recording(camera.id)
            return
        if vision_cfg.extend_on_retrigger:
            desired_until = min(
                hard_cap,
                now + timedelta(seconds=vision_cfg.extend_tail_seconds),
            )
            if desired_until > current_until:
                self._recording_until[camera.id] = desired_until
                logger.debug(
                    "Vision trigger EXTEND for %s (reason=%s, remaining=%.1fs)",
                    camera.id,
                    reason,
                    max(0.0, (desired_until - now).total_seconds()),
                )

    async def _maybe_stop_recording(self, camera_id: str, now: datetime) -> None:
        until = self._recording_until.get(camera_id)
        if until is None:
            return
        hard_cap = self._recording_hard_cap.get(camera_id)
        if now >= until or (hard_cap is not None and now >= hard_cap):
            await self._finalize_recording(camera_id)

    async def _finalize_recording(self, camera_id: str) -> None:
        self._recording_started_at.pop(camera_id, None)
        self._recording_until.pop(camera_id, None)
        self._recording_hard_cap.pop(camera_id, None)
        self._recording_reason.pop(camera_id, None)
        if self._recorder is None:
            return
        logger.info("Vision trigger STOP for %s", camera_id)
        clip = await self._recorder.stop(camera_id, -90.0, holder=_RECORDER_HOLDER)
        if clip is not None and self._clip_repo is not None:
            await asyncio.to_thread(self._clip_repo.save, clip)
