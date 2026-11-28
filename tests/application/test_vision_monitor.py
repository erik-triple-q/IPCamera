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

    # Frame 3: once confirmed, identical still frame is gated again
    clock.advance(1.0)
    await service.process_snapshot(cam, frame_a)
    assert detector.calls == 2

    # Motion resumes and object is gone -> consecutive hits reset
    detector.detections = []
    clock.advance(1.0)
    assert await service.process_snapshot(cam, frame_b) == []
    assert detector.calls == 3
