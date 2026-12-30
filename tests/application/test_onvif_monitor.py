"""Unit tests for OnvifEventMonitorService lifecycle, filtering, and recording control."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ipcamera.application.onvif_monitor import OnvifEventMonitorService, OnvifStatusEvent
from ipcamera.domain.models import Camera, NotificationEvent, RecordingClip
from ipcamera.domain.onvif_events import (
    OnvifConfig,
    OnvifEventType,
    OnvifNotificationEvent,
    OnvifProbeResult,
)


class _FakeClock:
    def __init__(self, start: datetime) -> None:
        self.current = start

    def now(self) -> datetime:
        return self.current

    def advance(self, seconds: float) -> None:
        self.current += timedelta(seconds=seconds)


class _FakeRecorder:
    def __init__(self) -> None:
        self.starts: list[tuple[str, str, str]] = []
        self.stops: list[tuple[str, str]] = []
        self.active: set[str] = set()

    async def start_buffer(self, camera_id: str, pre_roll_seconds: float) -> None:
        _ = (camera_id, pre_roll_seconds)

    async def stop_buffer(self, camera_id: str) -> None:
        _ = camera_id

    async def start(
        self,
        camera_id: str,
        started_at: datetime,
        trigger_reason: str = "audio",
        stream_name: str | None = None,
        segment_seconds: float | None = None,
        on_chunk_ready: Callable[[RecordingClip], Awaitable[None]] | None = None,
        *,
        holder: str,
    ) -> bool:
        _ = (started_at, stream_name, segment_seconds, on_chunk_ready)
        if camera_id in self.active:
            return False
        self.active.add(camera_id)
        self.starts.append((camera_id, trigger_reason, holder))
        return True

    async def stop(
        self,
        camera_id: str,
        peak_dbfs: float,
        *,
        holder: str,
        cut: bool = False,
    ) -> RecordingClip | None:
        _ = (peak_dbfs, cut)
        self.active.discard(camera_id)
        self.stops.append((camera_id, holder))
        return RecordingClip(
            id=f"{camera_id}_clip_{len(self.stops)}",
            camera_id=camera_id,
            started_at=datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC),
            duration_seconds=30.0,
            peak_dbfs=-90.0,
            file_path=Path(f"/tmp/{camera_id}.mp4"),
            trigger_reason="motion",
        )


class _FakeClipRepo:
    def __init__(self) -> None:
        self.saved: list[RecordingClip] = []

    def save(self, clip: RecordingClip) -> None:
        self.saved.append(clip)

    def list_recent(
        self,
        camera_id: str | None = None,
        limit: int | None = 50,
    ) -> list[RecordingClip]:
        _ = (camera_id, limit)
        return list(self.saved)

    def get(self, clip_id: str) -> RecordingClip | None:
        return next((c for c in self.saved if c.id == clip_id), None)


class _FakeNotifier:
    def __init__(self) -> None:
        self.events: list[NotificationEvent] = []

    async def notify(self, event: NotificationEvent) -> None:
        self.events.append(event)


class _FakeOnvifSource:
    def __init__(
        self,
        handler: Callable[[Camera], AsyncIterator[list[OnvifNotificationEvent]]] | None = None,
    ) -> None:
        self._handler = handler

    async def probe(self, camera: Camera, *, port_override: int | None = None) -> OnvifProbeResult:
        _ = (camera, port_override)
        return OnvifProbeResult(ok=True, detail="ok")

    def stream_events(self, camera: Camera) -> AsyncIterator[list[OnvifNotificationEvent]]:
        if self._handler is not None:
            return self._handler(camera)

        async def _empty() -> AsyncIterator[list[OnvifNotificationEvent]]:
            if False:
                yield []
            await asyncio.sleep(3600)

        return _empty()


def _camera(
    *,
    enabled: bool = True,
    triggers_enabled: bool = True,
    notifications_enabled: bool = True,
    onvif: OnvifConfig | None = None,
) -> Camera:
    return Camera(
        id="cam1",
        name="Front Door",
        vendor="generic",
        model="cam",
        rtsp_url="rtsp://192.0.2.10:554/stream1",
        enabled=enabled,
        triggers_enabled=triggers_enabled,
        notifications_enabled=notifications_enabled,
        onvif=onvif or OnvifConfig(enabled=True),
    )


async def test_initialized_and_inactive_events_are_suppressed() -> None:
    clock = _FakeClock(datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC))
    recorder = _FakeRecorder()
    svc = OnvifEventMonitorService(clock, _FakeOnvifSource(), recorder=recorder)
    cam = _camera()

    matched = await svc.process_events(
        cam,
        [
            OnvifNotificationEvent(
                topic="tns1:RuleEngine/CellMotionDetector/Motion",
                event_type=OnvifEventType.MOTION,
                active=True,
                property_operation="Initialized",
            ),
            OnvifNotificationEvent(
                topic="tns1:RuleEngine/CellMotionDetector/Motion",
                event_type=OnvifEventType.MOTION,
                active=False,
                property_operation="Changed",
            ),
        ],
    )
    assert matched == []
    assert recorder.starts == []
    await svc.stop_all()


async def test_event_filtering_start_extend_cap_and_notification() -> None:
    clock = _FakeClock(datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC))
    recorder = _FakeRecorder()
    clip_repo = _FakeClipRepo()
    notifier = _FakeNotifier()
    statuses: list[OnvifStatusEvent] = []
    svc = OnvifEventMonitorService(
        clock,
        _FakeOnvifSource(),
        recorder=recorder,
        clip_repo=clip_repo,
        on_status=statuses.append,
        notifier=notifier,
    )
    cam = _camera(
        onvif=OnvifConfig(
            enabled=True,
            events=[OnvifEventType.MOTION, OnvifEventType.PERSON],
            record_duration_seconds=30.0,
            extend_tail_seconds=15.0,
            max_duration_seconds=40.0,
            cooldown_seconds=5.0,
        )
    )

    # Filtered out (vehicle not selected).
    assert (
        await svc.process_events(
            cam,
            [
                OnvifNotificationEvent(
                    topic="tns1:RuleEngine/VehicleDetect/Vehicle",
                    event_type=OnvifEventType.VEHICLE,
                    active=True,
                    property_operation="Changed",
                )
            ],
        )
        == []
    )
    assert recorder.starts == []

    # Starts recording with holder="onvif" and triggers notification.
    matched = await svc.process_events(
        cam,
        [
            OnvifNotificationEvent(
                topic="tns1:RuleEngine/CellMotionDetector/Motion",
                event_type=OnvifEventType.MOTION,
                active=True,
                property_operation="Changed",
            )
        ],
    )
    assert len(matched) == 1
    assert recorder.starts == [("cam1", "motion", "onvif")]
    await asyncio.sleep(0)
    assert len(notifier.events) == 1
    assert notifier.events[0].reason == "motion"

    # Retrigger at t=28s extends to min(hard_cap=40s, 28+15=43s) => 40s (remaining 12s).
    clock.advance(28.0)
    await svc.process_events(
        cam,
        [
            OnvifNotificationEvent(
                topic="tns1:RuleEngine/PeopleDetect/People",
                event_type=OnvifEventType.PERSON,
                active=True,
                property_operation="Changed",
            )
        ],
    )
    assert statuses[-1].recording is True
    assert statuses[-1].remaining_seconds == 12.0
    assert statuses[-1].max_remaining_seconds == 12.0

    # Stop all finalizes clip and saves it to clip_repo.
    await svc.stop_all()
    assert recorder.stops == [("cam1", "onvif")]
    assert len(clip_repo.saved) == 1


async def test_empty_events_list_matches_all_and_respects_notifications_disabled() -> None:
    clock = _FakeClock(datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC))
    recorder = _FakeRecorder()
    notifier = _FakeNotifier()
    svc = OnvifEventMonitorService(
        clock,
        _FakeOnvifSource(),
        recorder=recorder,
        notifier=notifier,
    )
    cam = _camera(
        notifications_enabled=False,
        onvif=OnvifConfig(enabled=True, events=[]),
    )

    matched = await svc.process_events(
        cam,
        [
            OnvifNotificationEvent(
                topic="tns1:RuleEngine/DogCatDetect/DogCat",
                event_type=OnvifEventType.PET,
                active=True,
                property_operation=None,
            )
        ],
    )
    assert len(matched) == 1
    assert recorder.starts == [("cam1", "pet", "onvif")]
    await asyncio.sleep(0)
    assert notifier.events == []
    await svc.stop_all()


async def test_watcher_stops_recording_without_new_pull_batch_and_enforces_cooldown() -> None:
    clock = _FakeClock(datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC))
    recorder = _FakeRecorder()
    clip_repo = _FakeClipRepo()

    async def fast_sleep(_seconds: float) -> None:
        clock.advance(5.0)
        await asyncio.sleep(0)

    svc = OnvifEventMonitorService(
        clock,
        _FakeOnvifSource(),
        recorder=recorder,
        clip_repo=clip_repo,
        sleep_fn=fast_sleep,
    )
    cam = _camera(
        onvif=OnvifConfig(
            enabled=True,
            record_duration_seconds=10.0,
            max_duration_seconds=30.0,
            cooldown_seconds=8.0,
        )
    )
    await svc.process_events(
        cam,
        [
            OnvifNotificationEvent(
                topic="tns1:RuleEngine/CellMotionDetector/Motion",
                event_type=OnvifEventType.MOTION,
                active=True,
                property_operation="Changed",
            )
        ],
    )
    # Yield so the fast_sleep watcher advances clock past 10s and finalizes.
    for _ in range(5):
        await asyncio.sleep(0)
    assert recorder.stops == [("cam1", "onvif")]
    assert len(clip_repo.saved) == 1

    # Immediate retrigger within cooldown (8s) is ignored.
    await svc.process_events(
        cam,
        [
            OnvifNotificationEvent(
                topic="tns1:RuleEngine/CellMotionDetector/Motion",
                event_type=OnvifEventType.MOTION,
                active=True,
                property_operation="Changed",
            )
        ],
    )
    assert len(recorder.starts) == 1

    # Once cooldown passes, retrigger starts a second clip.
    clock.advance(10.0)
    await svc.process_events(
        cam,
        [
            OnvifNotificationEvent(
                topic="tns1:RuleEngine/CellMotionDetector/Motion",
                event_type=OnvifEventType.MOTION,
                active=True,
                property_operation="Changed",
            )
        ],
    )
    assert len(recorder.starts) == 2
    await svc.stop_all()


async def test_start_camera_skips_disabled_and_backoff_advances() -> None:
    clock = _FakeClock(datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC))
    svc_skip = OnvifEventMonitorService(clock, _FakeOnvifSource())
    svc_skip.start_camera(_camera(enabled=False))
    svc_skip.start_camera(_camera(triggers_enabled=False))
    svc_skip.start_camera(_camera(onvif=OnvifConfig(enabled=False)))
    assert svc_skip._tasks == {}

    sleeps: list[float] = []
    attempts = 0
    done = asyncio.Event()

    def failing_source(_cam: Camera) -> AsyncIterator[list[OnvifNotificationEvent]]:
        async def _gen() -> AsyncIterator[list[OnvifNotificationEvent]]:
            nonlocal attempts
            attempts += 1
            if False:
                yield []
            raise RuntimeError("boom")

        return _gen()

    async def record_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) >= 5:
            done.set()
            await asyncio.sleep(3600)
        await asyncio.sleep(0)

    svc = OnvifEventMonitorService(
        clock,
        _FakeOnvifSource(handler=failing_source),
        sleep_fn=record_sleep,
    )
    svc.start_camera(_camera())
    await asyncio.wait_for(done.wait(), timeout=2.0)
    await svc.stop_all()
    assert sleeps[:5] == [3.0, 6.0, 12.0, 30.0, 30.0]
