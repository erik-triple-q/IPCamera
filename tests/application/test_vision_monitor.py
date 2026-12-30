"""Tests for VisionMonitorService motion gate, class filtering, and recording."""

import asyncio
import io
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from PIL import Image

from ipcamera.application.vision_monitor import VisionMonitorService, VisionStatusEvent
from ipcamera.domain.models import Camera, NotificationEvent, RecordingClip, VisionConfig
from ipcamera.domain.vision_classes import BoundingBox, VisionClass, VisionDetection


class FakeClock:
    def __init__(self, start: datetime) -> None:
        self._now = start

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now += timedelta(seconds=seconds)


class FakeSnapshotSource:
    async def fetch_snapshot(self, stream_name: str) -> bytes | None:
        return None


class FakeVisionDetector:
    def __init__(self, detections: list[VisionDetection]) -> None:
        self.detections = detections
        self.calls = 0

    def is_ready(self) -> bool:
        return True

    def detect_jpeg(
        self,
        jpeg_bytes: bytes,
        min_confidence: float = 0.45,
    ) -> list[VisionDetection]:
        self.calls += 1
        return [d for d in self.detections if d.confidence >= min_confidence]


class FakeRecorder:
    def __init__(self) -> None:
        self.started: list[tuple[str, str]] = []
        self.stopped: list[str] = []
        self.active: set[str] = set()
        self.holders: list[str] = []
        self.cuts: list[bool] = []

    async def start_buffer(self, camera_id: str, pre_roll_seconds: float) -> None:
        pass

    async def stop_buffer(self, camera_id: str) -> None:
        pass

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
        self.holders.append(holder)
        if camera_id in self.active:
            return False
        self.active.add(camera_id)
        self.started.append((camera_id, trigger_reason))
        return True

    async def stop(
        self, camera_id: str, peak_dbfs: float, *, holder: str, cut: bool = False
    ) -> RecordingClip | None:
        self.holders.append(holder)
        self.cuts.append(cut)
        self.active.discard(camera_id)
        self.stopped.append(camera_id)
        return RecordingClip(
            id="v1",
            camera_id=camera_id,
            started_at=datetime(2026, 11, 17, 3, 0, 0, tzinfo=UTC),
            duration_seconds=30.0,
            peak_dbfs=peak_dbfs,
            file_path=Path("recordings/cam1/v1.mp4"),
            trigger_reason="person",
        )


class FakeNotifier:
    def __init__(self) -> None:
        self.events: list[NotificationEvent] = []

    async def notify(self, event: NotificationEvent) -> None:
        self.events.append(event)


class FakeClipRepo:
    def __init__(self) -> None:
        self.saved: list[RecordingClip] = []

    def save(self, clip: RecordingClip) -> None:
        self.saved.append(clip)

    def list_recent(
        self,
        camera_id: str | None = None,
        limit: int | None = 50,
    ) -> list[RecordingClip]:
        return self.saved if limit is None else self.saved[:limit]

    def get(self, clip_id: str) -> RecordingClip | None:
        return None


def _make_jpeg(color: tuple[int, int, int]) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (128, 128), color=color).save(buf, format="JPEG")
    return buf.getvalue()


async def test_vision_motion_gate_skips_yolo_on_still_frames_and_triggers_on_match() -> None:
    clock = FakeClock(datetime(2026, 11, 17, 3, 0, 0, tzinfo=UTC))
    detector = FakeVisionDetector(
        [
            VisionDetection(
                label="person",
                confidence=0.82,
                category=VisionClass.PERSON,
                bbox=BoundingBox(0.1, 0.1, 0.5, 0.9),
            )
        ]
    )
    recorder = FakeRecorder()
    clip_repo = FakeClipRepo()
    events: list[VisionStatusEvent] = []

    service = VisionMonitorService(
        clock=clock,
        snapshot_source=FakeSnapshotSource(),
        detector=detector,
        recorder=recorder,
        clip_repo=clip_repo,
        on_status=events.append,
    )
    cam = Camera(
        id="cam1",
        name="Voordeur",
        vendor="generic",
        model="Bullet-4MP",
        rtsp_url="rtsp://example/main",
        vision=VisionConfig(
            enabled=True,
            classes=[VisionClass.PERSON, VisionClass.CAT],
            motion_threshold=0.05,
            min_consecutive_frames=1,
            record_duration_seconds=30.0,
            extend_on_retrigger=False,
        ),
    )

    frame_a = _make_jpeg((40, 40, 40))
    frame_b = _make_jpeg((220, 220, 220))

    # First frame runs YOLO and starts person recording
    matched = await service.process_snapshot(cam, frame_a)
    assert len(matched) == 1
    assert detector.calls == 1
    assert recorder.started == [("cam1", "person")]
    assert events[-1].label == "person"

    # Identical frame is skipped by motion gate (detector.calls stays 1)
    clock.advance(1.0)
    await service.process_snapshot(cam, frame_a)
    assert detector.calls == 1

    # Changed frame runs YOLO again; after 30s with no detections it stops recording
    detector.detections = []
    clock.advance(31.0)
    await service.process_snapshot(cam, frame_b)
    assert detector.calls == 2
    assert recorder.stopped == ["cam1"]
    assert len(clip_repo.saved) == 1
    assert recorder.holders == ["vision", "vision"]


async def test_vision_notifies_only_when_recording_actually_starts() -> None:
    clock = FakeClock(datetime(2026, 11, 17, 3, 0, 0, tzinfo=UTC))
    detector = FakeVisionDetector(
        [
            VisionDetection(
                label="person",
                confidence=0.82,
                category=VisionClass.PERSON,
                bbox=BoundingBox(0.1, 0.1, 0.5, 0.9),
            )
        ]
    )
    recorder = FakeRecorder()
    recorder.active.add("cam1")
    notifier = FakeNotifier()

    service = VisionMonitorService(
        clock=clock,
        snapshot_source=FakeSnapshotSource(),
        detector=detector,
        recorder=recorder,
        clip_repo=FakeClipRepo(),
        notifier=notifier,
    )
    cam = Camera(
        id="cam1",
        name="Voordeur",
        vendor="generic",
        model="Bullet-4MP",
        rtsp_url="rtsp://example/main",
        vision=VisionConfig(
            enabled=True,
            classes=[VisionClass.PERSON],
            motion_threshold=0.0,
            min_consecutive_frames=1,
            record_on_detect=True,
            record_duration_seconds=30.0,
        ),
    )

    frame = _make_jpeg((40, 40, 40))

    # Recording already active elsewhere: no new recording, no notification
    await service.process_snapshot(cam, frame)
    await asyncio.sleep(0)
    assert recorder.started == []
    assert notifier.events == []

    # After existing recording ends, next detection starts recording and notifies once
    recorder.active.clear()
    await service.process_snapshot(cam, frame)
    await asyncio.sleep(0)
    assert recorder.started == [("cam1", "person")]
    assert len(notifier.events) == 1
    assert notifier.events[0].reason == "person"

    # Subsequent detection while recording extends without another notification
    clock.advance(5.0)
    await service.process_snapshot(cam, frame)
    await asyncio.sleep(0)
    assert len(notifier.events) == 1


async def test_vision_requires_consecutive_frames_to_filter_false_positives() -> None:
    clock = FakeClock(datetime(2026, 11, 19, 0, 30, 0, tzinfo=UTC))
    detector = FakeVisionDetector(
        [
            VisionDetection(
                label="person",
                confidence=0.72,
                category=VisionClass.PERSON,
                bbox=BoundingBox(0.2, 0.2, 0.5, 0.8),
            )
        ]
    )
    recorder = FakeRecorder()
    service = VisionMonitorService(
        clock=clock,
        snapshot_source=FakeSnapshotSource(),
        detector=detector,
        recorder=recorder,
        clip_repo=FakeClipRepo(),
    )
    cam = Camera(
        id="cam_garden",
        name="Backyard Camera",
        vendor="generic",
        model="Indoor-1080p",
        rtsp_url="rtsp://example/main",
        vision=VisionConfig(
            enabled=True,
            classes=[VisionClass.PERSON],
            motion_threshold=0.0,
            min_consecutive_frames=2,
        ),
    )
    frame = _make_jpeg((40, 40, 40))

    # Single glitch frame does not start recording
    first = await service.process_snapshot(cam, frame)
    assert first == []
    assert recorder.started == []

    # Second consecutive frame confirms detection and starts recording
    clock.advance(1.0)
    second = await service.process_snapshot(cam, frame)
    assert len(second) == 1
    assert recorder.started == [("cam_garden", "person")]


async def test_vision_confirms_pending_detection_even_when_second_frame_is_still() -> None:
    clock = FakeClock(datetime(2026, 11, 19, 0, 45, 0, tzinfo=UTC))
    detector = FakeVisionDetector(
        [
            VisionDetection(
                label="person",
                confidence=0.78,
                category=VisionClass.PERSON,
                bbox=BoundingBox(0.2, 0.2, 0.5, 0.8),
            )
        ]
    )
    recorder = FakeRecorder()
    events: list[VisionStatusEvent] = []
    service = VisionMonitorService(
        clock=clock,
        snapshot_source=FakeSnapshotSource(),
        detector=detector,
        recorder=recorder,
        clip_repo=FakeClipRepo(),
        on_status=events.append,
    )
    cam = Camera(
        id="cam_hall",
        name="Garden Camera",
        vendor="generic",
        model="Dome-2MP",
        rtsp_url="rtsp://example/main",
        vision=VisionConfig(
            enabled=True,
            classes=[VisionClass.PERSON],
            motion_threshold=0.05,
            min_consecutive_frames=2,
        ),
    )
    frame_a = _make_jpeg((40, 40, 40))
    frame_b = _make_jpeg((220, 220, 220))

    # Frame 1: motion triggers YOLO, 1st hit is pending confirmation
    await service.process_snapshot(cam, frame_a)
    assert recorder.started == []
    assert detector.calls == 1

    # Frame 2: person stops moving (identical frame), confirmation still runs YOLO
    clock.advance(1.0)
    confirmed = await service.process_snapshot(cam, frame_a)
    assert len(confirmed) == 1
    assert detector.calls == 2
    assert recorder.started == [("cam_hall", "person")]
    assert events[-1].label == "person"
    assert events[-1].recording is True

    # Frame 3: while recording with extend_on_retrigger=True, still frame still runs YOLO
    clock.advance(1.0)
    still_confirmed = await service.process_snapshot(cam, frame_a)
    assert len(still_confirmed) == 1
    assert detector.calls == 3

    # Object leaves and recording expires -> motion gate resumes for idle still frames
    detector.detections = []
    clock.advance(31.0)
    assert await service.process_snapshot(cam, frame_b) == []
    assert detector.calls == 4
    assert recorder.stopped == ["cam_hall"]

    clock.advance(1.0)
    assert await service.process_snapshot(cam, frame_b) == []
    assert detector.calls == 4


async def test_vision_extends_recording_for_still_object_using_tail_and_max_duration() -> None:
    clock = FakeClock(datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC))
    person = VisionDetection(
        label="person",
        confidence=0.84,
        category=VisionClass.PERSON,
        bbox=BoundingBox(0.2, 0.2, 0.5, 0.8),
    )
    detector = FakeVisionDetector([person])
    recorder = FakeRecorder()
    clip_repo = FakeClipRepo()
    events: list[VisionStatusEvent] = []
    service = VisionMonitorService(
        clock=clock,
        snapshot_source=FakeSnapshotSource(),
        detector=detector,
        recorder=recorder,
        clip_repo=clip_repo,
        on_status=events.append,
    )
    cam = Camera(
        id="cam_living",
        name="Woonkamer",
        vendor="generic",
        model="Bullet-4MP",
        rtsp_url="rtsp://example/main",
        vision=VisionConfig(
            enabled=True,
            classes=[VisionClass.PERSON],
            motion_threshold=0.05,
            min_consecutive_frames=1,
            record_on_detect=True,
            record_duration_seconds=30.0,
            extend_tail_seconds=15.0,
            max_duration_seconds=60.0,
            extend_on_retrigger=True,
        ),
    )
    still_frame = _make_jpeg((90, 90, 90))

    # t=0: person enters and starts 30s recording
    await service.process_snapshot(cam, still_frame)
    assert recorder.started == [("cam_living", "person")]
    assert events[-1].remaining_seconds == 30.0
    assert events[-1].max_remaining_seconds == 60.0

    # t=10: person stands completely still; YOLO still runs, initial 30s is not shortened
    clock.advance(10.0)
    await service.process_snapshot(cam, still_frame)
    assert detector.calls == 2
    assert events[-1].remaining_seconds == 20.0

    # t=20: person still standing still; extends to 20 + 15 = 35s
    clock.advance(10.0)
    await service.process_snapshot(cam, still_frame)
    assert detector.calls == 3
    assert events[-1].recording is True
    assert events[-1].remaining_seconds == 15.0
    assert events[-1].max_remaining_seconds == 40.0

    # t=32: person leaves; still recording until extended 35s
    detector.detections = []
    clock.advance(12.0)
    await service.process_snapshot(cam, still_frame)
    assert recorder.stopped == []
    assert events[-1].recording is True
    assert events[-1].remaining_seconds == 3.0

    # t=35: stops and persists clip
    clock.advance(3.0)
    await service.process_snapshot(cam, still_frame)
    assert recorder.stopped == ["cam_living"]
    assert len(clip_repo.saved) == 1
    assert events[-1].recording is False


async def test_vision_respects_configured_max_duration_cap() -> None:
    clock = FakeClock(datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC))
    detector = FakeVisionDetector(
        [
            VisionDetection(
                label="dog",
                confidence=0.80,
                category=VisionClass.DOG,
                bbox=BoundingBox(0.2, 0.2, 0.6, 0.7),
            )
        ]
    )
    recorder = FakeRecorder()
    service = VisionMonitorService(
        clock=clock,
        snapshot_source=FakeSnapshotSource(),
        detector=detector,
        recorder=recorder,
        clip_repo=FakeClipRepo(),
    )
    cam = Camera(
        id="cam_dog",
        name="Tuin",
        vendor="generic",
        model="Bullet-4MP",
        rtsp_url="rtsp://example/main",
        vision=VisionConfig(
            enabled=True,
            classes=[VisionClass.DOG],
            motion_threshold=0.0,
            min_consecutive_frames=1,
            record_on_detect=True,
            record_duration_seconds=20.0,
            extend_tail_seconds=15.0,
            max_duration_seconds=45.0,
            extend_on_retrigger=True,
        ),
    )
    frame = _make_jpeg((100, 100, 100))

    await service.process_snapshot(cam, frame)
    for _ in range(4):
        clock.advance(10.0)
        await service.process_snapshot(cam, frame)
    assert recorder.stopped == []

    # At t=45s hard cap is reached even though dog is still detected
    clock.advance(5.0)
    await service.process_snapshot(cam, frame)
    assert recorder.stopped == ["cam_dog"]


async def test_vision_does_not_extend_when_extend_on_retrigger_is_false() -> None:
    clock = FakeClock(datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC))
    detector = FakeVisionDetector(
        [
            VisionDetection(
                label="person",
                confidence=0.85,
                category=VisionClass.PERSON,
                bbox=BoundingBox(0.2, 0.2, 0.5, 0.8),
            )
        ]
    )
    recorder = FakeRecorder()
    service = VisionMonitorService(
        clock=clock,
        snapshot_source=FakeSnapshotSource(),
        detector=detector,
        recorder=recorder,
        clip_repo=FakeClipRepo(),
    )
    cam = Camera(
        id="cam_noext",
        name="Gang",
        vendor="generic",
        model="Bullet-4MP",
        rtsp_url="rtsp://example/main",
        vision=VisionConfig(
            enabled=True,
            classes=[VisionClass.PERSON],
            motion_threshold=0.05,
            min_consecutive_frames=1,
            record_on_detect=True,
            record_duration_seconds=30.0,
            extend_tail_seconds=15.0,
            max_duration_seconds=120.0,
            extend_on_retrigger=False,
        ),
    )
    frame_a = _make_jpeg((40, 40, 40))
    frame_b = _make_jpeg((220, 220, 220))

    await service.process_snapshot(cam, frame_a)
    assert recorder.started == [("cam_noext", "person")]

    # Still frame is still gated when extend_on_retrigger is False
    clock.advance(5.0)
    await service.process_snapshot(cam, frame_a)
    assert detector.calls == 1

    # Moving frame with person at t=25s does NOT extend beyond 30s
    clock.advance(20.0)
    await service.process_snapshot(cam, frame_b)
    assert recorder.stopped == []

    clock.advance(5.0)
    await service.process_snapshot(cam, frame_a)
    assert recorder.stopped == ["cam_noext"]


async def test_vision_monitor_uses_frame_source_stream_and_handles_eof_and_stop() -> None:
    from collections.abc import AsyncIterator

    clock = FakeClock(datetime(2026, 12, 30, 14, 0, 0, tzinfo=UTC))
    frame_a = _make_jpeg((50, 50, 50))
    frame_b = _make_jpeg((210, 210, 210))
    calls: list[tuple[str, float]] = []
    stream_done = asyncio.Event()

    class _FakeFrameSource:
        def __init__(self) -> None:
            self._attempt = 0

        async def stream_frames(
            self,
            stream_name: str,
            *,
            poll_interval_seconds: float = 1.0,
        ) -> AsyncIterator[bytes]:
            calls.append((stream_name, poll_interval_seconds))
            self._attempt += 1
            if self._attempt == 1:
                yield frame_a
                clock.advance(31.0)
                yield frame_b
                stream_done.set()
            else:
                await asyncio.Event().wait()

    detector = FakeVisionDetector(
        [
            VisionDetection(
                label="person",
                confidence=0.88,
                category=VisionClass.PERSON,
                bbox=BoundingBox(0.2, 0.2, 0.5, 0.8),
            )
        ]
    )
    recorder = FakeRecorder()
    clip_repo = FakeClipRepo()
    service = VisionMonitorService(
        clock=clock,
        snapshot_source=FakeSnapshotSource(),
        frame_source=_FakeFrameSource(),
        detector=detector,
        recorder=recorder,
        clip_repo=clip_repo,
    )
    cam = Camera(
        id="cam_stream",
        name="Voordeur",
        vendor="generic",
        model="Bullet-4MP",
        rtsp_url="rtsp://example/main",
        sub_rtsp_url="rtsp://example/sub",
        vision=VisionConfig(
            enabled=True,
            classes=[VisionClass.PERSON],
            motion_threshold=0.0,
            min_consecutive_frames=1,
            poll_interval_seconds=1.5,
            record_on_detect=True,
            record_duration_seconds=30.0,
            extend_on_retrigger=False,
        ),
    )

    service.start_camera(cam)
    await asyncio.wait_for(stream_done.wait(), timeout=2.0)
    await asyncio.sleep(0.05)

    assert calls == [("cam_stream_sub", 1.5)]
    assert recorder.started == [("cam_stream", "person")]
    assert recorder.stopped == ["cam_stream"]
    assert len(clip_repo.saved) == 1

    await service.stop_camera("cam_stream")
    assert "cam_stream" not in service._tasks
