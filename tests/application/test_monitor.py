"""Unit tests for AudioMonitorService with fake ports."""

import struct
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ipcamera.application.monitor import AudioMonitorService, AudioStatusEvent
from ipcamera.domain.models import AudioTriggerConfig, Camera, RecordingClip
from ipcamera.domain.trigger import AudioTriggerDetector, TriggerState


class FakeClock:
    def __init__(self, start: datetime) -> None:
        self.current = start

    def now(self) -> datetime:
        return self.current

    def advance(self, seconds: float) -> None:
        self.current += timedelta(seconds=seconds)


class FakeAudioSource:
    async def stream_pcm(self, camera_id: str) -> AsyncIterator[bytes]:
        if False:
            yield b""


class FakeRecorder:
    def __init__(self) -> None:
        self.started: list[str] = []
        self.stopped: list[str] = []

    async def start_buffer(self, camera_id: str, pre_roll_seconds: float) -> None:
        return None

    async def stop_buffer(self, camera_id: str) -> None:
        return None

    async def start(
        self,
        camera_id: str,
        started_at: datetime,
        folder_name: str | None = None,
        trigger_reason: str = "audio",
        stream_name: str | None = None,
    ) -> None:
        self.started.append(camera_id)

    async def stop(self, camera_id: str, peak_dbfs: float) -> RecordingClip | None:
        self.stopped.append(camera_id)
        return RecordingClip(
            id="clip-1",
            camera_id=camera_id,
            started_at=datetime(2026, 11, 16, 18, 0, 0, tzinfo=UTC),
            duration_seconds=30.0,
            peak_dbfs=peak_dbfs,
            file_path=Path("recordings/rlc520a/clip-1.mp4"),
        )


class FakeClipRepo:
    def __init__(self) -> None:
        self.saved: list[RecordingClip] = []

    def save(self, clip: RecordingClip) -> None:
        self.saved.append(clip)

    def list_recent(self, camera_id: str | None = None, limit: int = 50) -> list[RecordingClip]:
        return self.saved[:limit]

    def get(self, clip_id: str) -> RecordingClip | None:
        return next((c for c in self.saved if c.id == clip_id), None)


async def test_monitor_starts_and_stops_recording_and_persists_clip() -> None:
    clock = FakeClock(datetime(2026, 11, 16, 18, 0, 0, tzinfo=UTC))
    recorder = FakeRecorder()
    clip_repo = FakeClipRepo()
    events: list[AudioStatusEvent] = []

    service = AudioMonitorService(
        clock=clock,
        audio_source=FakeAudioSource(),
        recorder=recorder,
        clip_repo=clip_repo,
        on_status=events.append,
    )
    cam = Camera(
        id="rlc520a",
        name="Reolink RLC-520A",
        vendor="reolink",
        model="RLC-520A",
        rtsp_url="rtsp://example/main",
        audio_trigger=AudioTriggerConfig(
            threshold_dbfs=-35.0,
            min_duration_seconds=0.0,
            record_duration_seconds=30.0,
            cooldown_seconds=0.0,
        ),
    )
    detector = AudioTriggerDetector(cam.audio_trigger)

    loud_pcm = struct.pack("<4h", 10000, -10000, 10000, -10000)
    quiet_pcm = struct.pack("<4h", 0, 0, 0, 0)

    await service.process_pcm_chunk("rlc520a", loud_pcm, detector)
    assert recorder.started == ["rlc520a"]
    assert events[-1].state == TriggerState.RECORDING

    clock.advance(30.0)
    await service.process_pcm_chunk("rlc520a", quiet_pcm, detector)
    assert recorder.stopped == ["rlc520a"]
    assert len(clip_repo.saved) == 1
    assert clip_repo.saved[0].id == "clip-1"
