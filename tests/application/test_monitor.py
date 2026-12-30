"""Unit tests for AudioMonitorService with fake ports."""

import asyncio
import struct
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ipcamera.application.monitor import AudioMonitorService, AudioStatusEvent
from ipcamera.domain.audio_classes import AudioClassGroup, AudioClassification
from ipcamera.domain.models import (
    AudioTriggerConfig,
    Camera,
    NotificationEvent,
    RecordingClip,
    TriggerMode,
)
from ipcamera.domain.trigger import AudioTriggerDetector, TriggerState


class FakeClock:
    def __init__(self, start: datetime) -> None:
        self.current = start

    def now(self) -> datetime:
        return self.current

    def advance(self, seconds: float) -> None:
        self.current += timedelta(seconds=seconds)


class FakeAudioSource:
    async def stream_pcm(
        self,
        camera_id: str,
        *,
        speech_bandpass: bool = False,
    ) -> AsyncIterator[bytes]:
        if False:
            yield b""


class FakeRecorder:
    def __init__(self) -> None:
        self.started: list[str] = []
        self.stopped: list[str] = []
        self.active: set[str] = set()
        self.holders: list[str] = []
        self.cuts: list[bool] = []
        self.start_kwargs: list[dict[str, object]] = []

    async def start_buffer(self, camera_id: str, pre_roll_seconds: float) -> None:
        return None

    async def stop_buffer(self, camera_id: str) -> None:
        return None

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
        self.started.append(camera_id)
        self.start_kwargs.append(
            {
                "segment_seconds": segment_seconds,
                "on_chunk_ready": on_chunk_ready,
                "stream_name": stream_name,
            }
        )
        return True

    async def stop(
        self, camera_id: str, peak_dbfs: float, *, holder: str, cut: bool = False
    ) -> RecordingClip | None:
        self.holders.append(holder)
        self.cuts.append(cut)
        self.active.discard(camera_id)
        self.stopped.append(camera_id)
        return RecordingClip(
            id="clip-1",
            camera_id=camera_id,
            started_at=datetime(2026, 11, 16, 18, 0, 0, tzinfo=UTC),
            duration_seconds=30.0,
            peak_dbfs=peak_dbfs,
            file_path=Path("recordings/cam_front/clip-1.mp4"),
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
        id="cam_front",
        name="Front Door Camera",
        vendor="generic",
        model="Bullet-4MP",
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

    await service.process_pcm_chunk("cam_front", loud_pcm, detector)
    assert recorder.started == ["cam_front"]
    assert events[-1].state == TriggerState.RECORDING

    clock.advance(30.0)
    await service.process_pcm_chunk("cam_front", quiet_pcm, detector)
    assert recorder.stopped == ["cam_front"]
    assert len(clip_repo.saved) == 1
    assert clip_repo.saved[0].id == "clip-1"
    assert recorder.holders == ["audio", "audio"]


class FakeClassifier:
    def __init__(self, result: AudioClassification) -> None:
        self.result = result

    def classify_pcm16(self, pcm_bytes: bytes) -> AudioClassification | None:
        return self.result


async def test_ai_class_filter_blocks_non_matching_and_allows_matching() -> None:
    clock = FakeClock(datetime(2026, 11, 16, 18, 0, 0, tzinfo=UTC))
    recorder = FakeRecorder()
    clip_repo = FakeClipRepo()
    classifier = FakeClassifier(
        AudioClassification(label="Speech", confidence=0.85, category=AudioClassGroup.SPEECH)
    )
    events: list[AudioStatusEvent] = []

    service = AudioMonitorService(
        clock=clock,
        audio_source=FakeAudioSource(),
        recorder=recorder,
        clip_repo=clip_repo,
        on_status=events.append,
        classifier=classifier,
    )
    detector = AudioTriggerDetector(
        AudioTriggerConfig(
            mode=TriggerMode.AI,
            threshold_dbfs=-20.0,  # High volume threshold should NOT block AI whisper
            ai_noise_floor_dbfs=-60.0,
            min_duration_seconds=0.0,
            record_duration_seconds=30.0,
            ai_classes=[AudioClassGroup.CAT],
            ai_min_confidence=0.30,
        )
    )

    loud_pcm = struct.pack("<4h", 10000, -10000, 10000, -10000)

    # Speech is ignored when only CAT is enabled, but label is still reported live
    await service.process_pcm_chunk("cam_front", loud_pcm, detector)
    assert recorder.started == []
    assert events[-1].ai_label == "Speech"

    # Advance past 0.5s classify throttle and switch to Meow (CAT)
    clock.advance(1.0)
    classifier.result = AudioClassification(
        label="Meow", confidence=0.78, category=AudioClassGroup.CAT
    )
    await service.process_pcm_chunk("cam_front", loud_pcm, detector)
    assert recorder.started == ["cam_front"]
    assert events[-1].ai_label == "Meow"


async def test_ai_or_volume_fallback_triggers_on_loud_unrecognized_sound() -> None:
    clock = FakeClock(datetime(2026, 11, 16, 18, 0, 0, tzinfo=UTC))
    recorder = FakeRecorder()
    clip_repo = FakeClipRepo()
    classifier = FakeClassifier(AudioClassification(label="Music", confidence=0.90, category=None))
    events: list[AudioStatusEvent] = []

    service = AudioMonitorService(
        clock=clock,
        audio_source=FakeAudioSource(),
        recorder=recorder,
        clip_repo=clip_repo,
        on_status=events.append,
        classifier=classifier,
    )
    detector = AudioTriggerDetector(
        AudioTriggerConfig(
            mode=TriggerMode.AI_OR_VOLUME,
            threshold_dbfs=-20.0,
            ai_noise_floor_dbfs=-60.0,
            min_duration_seconds=0.0,
            record_duration_seconds=30.0,
            ai_classes=[AudioClassGroup.SPEECH],
            ai_min_confidence=0.30,
        )
    )

    moderate_pcm = struct.pack("<4h", 300, -300, 300, -300)  # ~ -40.8 dBFS
    loud_pcm = struct.pack("<4h", 10000, -10000, 10000, -10000)  # ~ -10.3 dBFS

    # Moderate unrecognized sound (-40.8 dBFS) does not trigger
    await service.process_pcm_chunk("cam_front", moderate_pcm, detector)
    assert recorder.started == []

    # Loud unrecognized sound (-10.3 dBFS >= -20.0 dBFS) triggers via volume fallback
    clock.advance(1.0)
    await service.process_pcm_chunk("cam_front", loud_pcm, detector)
    assert recorder.started == ["cam_front"]


async def test_audio_notifies_only_when_recording_actually_starts() -> None:
    clock = FakeClock(datetime(2026, 11, 16, 18, 0, 0, tzinfo=UTC))
    recorder = FakeRecorder()
    recorder.active.add("cam_front")
    notifier = FakeNotifier()

    service = AudioMonitorService(
        clock=clock,
        audio_source=FakeAudioSource(),
        recorder=recorder,
        clip_repo=FakeClipRepo(),
        notifier=notifier,
    )
    detector = AudioTriggerDetector(
        AudioTriggerConfig(
            threshold_dbfs=-35.0,
            min_duration_seconds=0.0,
            record_duration_seconds=30.0,
            cooldown_seconds=0.0,
        )
    )
    loud_pcm = struct.pack("<4h", 10000, -10000, 10000, -10000)

    # Recording already active elsewhere: no new recording, no notification
    await service.process_pcm_chunk("cam_front", loud_pcm, detector)
    await asyncio.sleep(0)
    assert recorder.started == []
    assert notifier.events == []

    # After recording stops and detector resets, a real start triggers notification
    recorder.active.clear()
    clock.advance(31.0)
    await service.process_pcm_chunk("cam_front", struct.pack("<4h", 0, 0, 0, 0), detector)
    clock.advance(1.0)
    await service.process_pcm_chunk("cam_front", loud_pcm, detector)
    await asyncio.sleep(0)
    assert recorder.started == ["cam_front"]
    assert len(notifier.events) == 1


async def test_disabled_master_triggers_skips_ai_classifier_and_emits_disabled() -> None:
    clock = FakeClock(datetime(2026, 11, 16, 18, 0, 0, tzinfo=UTC))
    recorder = FakeRecorder()
    classifier_calls = 0

    class CountingClassifier:
        def classify_pcm16(self, pcm_bytes: bytes) -> AudioClassification | None:
            nonlocal classifier_calls
            classifier_calls += 1
            return AudioClassification(
                label="Speech", confidence=0.9, category=AudioClassGroup.SPEECH
            )

    events: list[AudioStatusEvent] = []
    service = AudioMonitorService(
        clock=clock,
        audio_source=FakeAudioSource(),
        recorder=recorder,
        clip_repo=FakeClipRepo(),
        on_status=events.append,
        classifier=CountingClassifier(),
    )
    cam = Camera(
        id="cam_front",
        name="Voordeur",
        vendor="generic",
        model="Bullet-4MP",
        rtsp_url="rtsp://example/main",
        triggers_enabled=False,
        audio_trigger=AudioTriggerConfig(
            mode=TriggerMode.AI,
            ai_noise_floor_dbfs=-60.0,
            min_duration_seconds=0.0,
            record_duration_seconds=30.0,
        ),
    )
    service._cameras[cam.id] = cam
    detector = AudioTriggerDetector(cam.audio_trigger.model_copy(update={"enabled": False}))
    loud_pcm = struct.pack("<4h", 10000, -10000, 10000, -10000)

    await service.process_pcm_chunk("cam_front", loud_pcm, detector)
    assert classifier_calls == 0
    assert recorder.started == []
    assert events[-1].trigger_enabled is False
    assert events[-1].ai_label is None


async def test_manual_recording_enables_chunking_and_persists_completed_chunks() -> None:
    clock = FakeClock(datetime(2026, 11, 18, 20, 0, 0, tzinfo=UTC))
    recorder = FakeRecorder()
    clip_repo = FakeClipRepo()
    service = AudioMonitorService(
        clock=clock,
        audio_source=FakeAudioSource(),
        recorder=recorder,
        clip_repo=clip_repo,
        manual_chunk_seconds=1800.0,
    )
    cam = Camera(
        id="cam1",
        name="Voordeur",
        vendor="generic",
        model="RTSP",
        rtsp_url="rtsp://example/main",
    )

    await service.start_manual_recording(cam)
    assert recorder.started == ["cam1"]
    assert recorder.start_kwargs[0]["segment_seconds"] == 1800.0

    cb = recorder.start_kwargs[0]["on_chunk_ready"]
    assert callable(cb)
    chunk_clip = RecordingClip(
        id="chunk-0",
        camera_id="cam1",
        started_at=clock.now(),
        duration_seconds=1800.0,
        peak_dbfs=-90.0,
        file_path=Path("recordings/cam1/chunk-0.mp4"),
        trigger_reason="manual",
    )
    await cb(chunk_clip)
    assert clip_repo.saved == [chunk_clip]


async def test_manual_stop_cuts_shared_recording_so_manual_gets_own_clip() -> None:
    clock = FakeClock(datetime(2026, 11, 27, 20, 0, 0, tzinfo=UTC))
    recorder = FakeRecorder()
    clip_repo = FakeClipRepo()
    service = AudioMonitorService(
        clock=clock,
        audio_source=FakeAudioSource(),
        recorder=recorder,
        clip_repo=clip_repo,
    )
    cam = Camera(id="cam1", name="Tuin", vendor="generic", model="RTSP", rtsp_url="rtsp://x")
    await service.start_manual_recording(cam)

    clip = await service.stop_manual_recording("cam1")

    assert clip is not None
    assert recorder.cuts == [True]
    assert clip_repo.saved == [clip]


async def test_speech_requires_two_consecutive_windows_to_trigger() -> None:
    clock = FakeClock(datetime(2026, 11, 24, 20, 0, 0, tzinfo=UTC))
    recorder = FakeRecorder()
    classifier = FakeClassifier(
        AudioClassification(label="Speech", confidence=0.80, category=AudioClassGroup.SPEECH)
    )
    service = AudioMonitorService(
        clock=clock,
        audio_source=FakeAudioSource(),
        recorder=recorder,
        clip_repo=FakeClipRepo(),
        classifier=classifier,
    )
    detector = AudioTriggerDetector(
        AudioTriggerConfig(
            mode=TriggerMode.AI,
            ai_noise_floor_dbfs=-60.0,
            min_duration_seconds=0.0,
            record_duration_seconds=30.0,
            ai_classes=[AudioClassGroup.SPEECH, AudioClassGroup.DOG],
            ai_min_confidence=0.40,
        )
    )
    loud_pcm = struct.pack("<4h", 8000, -8000, 8000, -8000)

    # Single 0.5s Speech spike does not start recording
    await service.process_pcm_chunk("cam_front", loud_pcm, detector)
    assert recorder.started == []

    # Second consecutive Speech window confirms and starts recording
    clock.advance(0.6)
    await service.process_pcm_chunk("cam_front", loud_pcm, detector)
    assert recorder.started == ["cam_front"]


async def test_manual_recording_uses_native_stream_even_for_legacy_transcode_cameras() -> None:
    recorder = FakeRecorder()
    service = AudioMonitorService(
        clock=FakeClock(datetime(2026, 11, 28, 20, 0, 0, tzinfo=UTC)),
        audio_source=FakeAudioSource(),
        recorder=recorder,
        clip_repo=FakeClipRepo(),
    )
    cam = Camera(
        id="cam1",
        name="HEVC",
        vendor="generic",
        model="RTSP",
        rtsp_url="rtsp://x",
        transcode_h264=True,
    )

    await service.start_manual_recording(cam)

    assert recorder.start_kwargs[0]["stream_name"] in (None, "cam1")


async def test_ai_mode_extends_recording_on_ongoing_sound_above_gate_without_reclassification() -> (
    None
):
    clock = FakeClock(datetime(2026, 11, 28, 20, 0, 0, tzinfo=UTC))
    recorder = FakeRecorder()
    clip_repo = FakeClipRepo()
    classifier = FakeClassifier(
        AudioClassification(label="Bark", confidence=0.85, category=AudioClassGroup.DOG)
    )
    service = AudioMonitorService(
        clock=clock,
        audio_source=FakeAudioSource(),
        recorder=recorder,
        clip_repo=clip_repo,
        classifier=classifier,
    )
    detector = AudioTriggerDetector(
        AudioTriggerConfig(
            mode=TriggerMode.AI,
            ai_noise_floor_dbfs=-60.0,
            min_duration_seconds=0.0,
            record_duration_seconds=30.0,
            extend_tail_seconds=15.0,
            max_duration_seconds=120.0,
            cooldown_seconds=0.0,
            extend_on_retrigger=True,
            ai_classes=[AudioClassGroup.DOG],
            ai_min_confidence=0.50,
        )
    )
    loud_pcm = struct.pack("<4h", 8000, -8000, 8000, -8000)
    quiet_pcm = struct.pack("<4h", 0, 0, 0, 0)

    # Dog bark starts the recording
    await service.process_pcm_chunk("cam_front", loud_pcm, detector)
    assert recorder.started == ["cam_front"]
    assert detector.state == TriggerState.RECORDING

    # At t=20s sound continues above the gate, but YAMNet classifies non-target chatter/music
    clock.advance(20.0)
    classifier.result = AudioClassification(label="Music", confidence=0.70, category=None)
    await service.process_pcm_chunk("cam_front", loud_pcm, detector)
    assert detector.state == TriggerState.RECORDING
    assert recorder.stopped == []

    # At t=32s (past initial 30s) recording is still active because t=20s extended until t=35s
    clock.advance(12.0)
    await service.process_pcm_chunk("cam_front", quiet_pcm, detector)
    assert detector.state == TriggerState.RECORDING
    assert recorder.stopped == []

    # At t=35s silence reaches extended end and stops cleanly
    clock.advance(3.0)
    await service.process_pcm_chunk("cam_front", quiet_pcm, detector)
    assert recorder.stopped == ["cam_front"]
    assert len(clip_repo.saved) == 1


async def test_ai_mode_respects_extend_on_retrigger_false_during_ongoing_sound() -> None:
    clock = FakeClock(datetime(2026, 11, 28, 20, 0, 0, tzinfo=UTC))
    recorder = FakeRecorder()
    classifier = FakeClassifier(
        AudioClassification(label="Bark", confidence=0.85, category=AudioClassGroup.DOG)
    )
    service = AudioMonitorService(
        clock=clock,
        audio_source=FakeAudioSource(),
        recorder=recorder,
        clip_repo=FakeClipRepo(),
        classifier=classifier,
    )
    detector = AudioTriggerDetector(
        AudioTriggerConfig(
            mode=TriggerMode.AI,
            ai_noise_floor_dbfs=-60.0,
            min_duration_seconds=0.0,
            record_duration_seconds=30.0,
            extend_tail_seconds=15.0,
            max_duration_seconds=120.0,
            cooldown_seconds=0.0,
            extend_on_retrigger=False,
            ai_classes=[AudioClassGroup.DOG],
            ai_min_confidence=0.50,
        )
    )
    loud_pcm = struct.pack("<4h", 8000, -8000, 8000, -8000)

    await service.process_pcm_chunk("cam_front", loud_pcm, detector)
    assert recorder.started == ["cam_front"]

    clock.advance(20.0)
    await service.process_pcm_chunk("cam_front", loud_pcm, detector)
    clock.advance(10.0)
    await service.process_pcm_chunk("cam_front", loud_pcm, detector)
    assert recorder.stopped == ["cam_front"]


async def test_audio_mode_off_keeps_preroll_buffer_without_streaming_pcm() -> None:
    started_buffers: list[str] = []
    stopped_buffers: list[str] = []
    stream_calls: list[str] = []

    class TrackingAudioSource:
        async def stream_pcm(
            self,
            camera_id: str,
            *,
            speech_bandpass: bool = False,
        ) -> AsyncIterator[bytes]:
            stream_calls.append(camera_id)
            if False:
                yield b""

    class TrackingRecorder(FakeRecorder):
        async def start_buffer(self, camera_id: str, pre_roll_seconds: float) -> None:
            started_buffers.append(camera_id)

        async def stop_buffer(self, camera_id: str) -> None:
            stopped_buffers.append(camera_id)

    service = AudioMonitorService(
        clock=FakeClock(datetime(2026, 12, 30, 0, 0, 0, tzinfo=UTC)),
        audio_source=TrackingAudioSource(),
        recorder=TrackingRecorder(),
        clip_repo=FakeClipRepo(),
    )
    cam = Camera(
        id="cam_silent",
        name="Silent",
        vendor="generic",
        model="RTSP",
        rtsp_url="rtsp://example/main",
        audio_mode="off",
    )
    service.start_camera(cam)
    await asyncio.sleep(0.05)

    assert started_buffers == ["cam_silent"]
    assert stream_calls == []

    await service.stop_camera("cam_silent")
    assert stopped_buffers == ["cam_silent"]


class _ReasonRecorder(FakeRecorder):
    def __init__(self) -> None:
        super().__init__()
        self.reasons: list[tuple[str, str]] = []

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
        ok = await super().start(
            camera_id,
            started_at,
            trigger_reason=trigger_reason,
            stream_name=stream_name,
            segment_seconds=segment_seconds,
            on_chunk_ready=on_chunk_ready,
            holder=holder,
        )
        if ok:
            self.reasons.append((camera_id, trigger_reason))
        return ok


class _FakeVad:
    def __init__(self, prob: float | None = 0.0) -> None:
        self.prob = prob
        self.calls: list[str] = []
        self.resets: list[str] = []

    def is_ready(self) -> bool:
        return self.prob is not None

    def speech_probability(self, camera_id: str, pcm16_bytes: bytes) -> float | None:
        self.calls.append(camera_id)
        return self.prob

    def reset(self, camera_id: str) -> None:
        self.resets.append(camera_id)


async def test_vad_in_volume_mode_blocks_non_speech_and_triggers_speech_on_voice() -> None:
    clock = FakeClock(datetime(2026, 12, 30, 15, 0, 0, tzinfo=UTC))
    recorder = _ReasonRecorder()
    vad = _FakeVad(prob=0.15)
    service = AudioMonitorService(
        clock=clock,
        audio_source=FakeAudioSource(),
        recorder=recorder,
        clip_repo=FakeClipRepo(),
        vad=vad,
    )
    detector = AudioTriggerDetector(
        AudioTriggerConfig(
            mode=TriggerMode.VOLUME,
            threshold_dbfs=-35.0,
            min_duration_seconds=0.0,
            vad_enabled=True,
            vad_threshold=0.50,
        )
    )
    loud_pcm = struct.pack("<4h", 12000, -12000, 12000, -12000)

    await service.process_pcm_chunk("cam1", loud_pcm, detector)
    assert recorder.reasons == []
    assert vad.calls == ["cam1"]

    vad.prob = 0.82
    clock.advance(0.1)
    await service.process_pcm_chunk("cam1", loud_pcm, detector)
    assert recorder.reasons == [("cam1", "speech")]


async def test_vad_in_ai_mode_sharpens_speech_without_blocking_non_speech_classes() -> None:
    class _SwitchClassifier:
        def __init__(self, result: AudioClassification) -> None:
            self.result = result

        def classify_pcm16(self, pcm_bytes: bytes) -> AudioClassification | None:
            return self.result

    clock = FakeClock(datetime(2026, 12, 30, 15, 0, 0, tzinfo=UTC))
    recorder = _ReasonRecorder()
    classifier = _SwitchClassifier(
        AudioClassification(label="Dog", confidence=0.90, category=AudioClassGroup.DOG)
    )
    vad = _FakeVad(prob=0.05)
    service = AudioMonitorService(
        clock=clock,
        audio_source=FakeAudioSource(),
        recorder=recorder,
        clip_repo=FakeClipRepo(),
        classifier=classifier,
        vad=vad,
    )
    detector = AudioTriggerDetector(
        AudioTriggerConfig(
            mode=TriggerMode.AI,
            ai_noise_floor_dbfs=-60.0,
            min_duration_seconds=0.0,
            ai_classes=[AudioClassGroup.SPEECH, AudioClassGroup.DOG],
            ai_min_confidence=0.40,
            vad_enabled=True,
            vad_threshold=0.50,
        )
    )
    loud_pcm = struct.pack("<4h", 8000, -8000, 8000, -8000)

    # Non-speech class (Dog) is never blocked by low VAD score.
    await service.process_pcm_chunk("cam_dog", loud_pcm, detector)
    assert recorder.reasons == [("cam_dog", "dog")]

    # Speech class with low VAD is blocked; high VAD across 2 windows triggers speech.
    detector_sp = AudioTriggerDetector(
        AudioTriggerConfig(
            mode=TriggerMode.AI,
            ai_noise_floor_dbfs=-60.0,
            min_duration_seconds=0.0,
            ai_classes=[AudioClassGroup.SPEECH, AudioClassGroup.DOG],
            ai_min_confidence=0.40,
            vad_enabled=True,
            vad_threshold=0.50,
        )
    )
    classifier.result = AudioClassification(
        label="Speech", confidence=0.90, category=AudioClassGroup.SPEECH
    )
    vad.prob = 0.10
    clock.advance(1.0)
    await service.process_pcm_chunk("cam_sp", loud_pcm, detector_sp)
    clock.advance(0.6)
    await service.process_pcm_chunk("cam_sp", loud_pcm, detector_sp)
    assert ("cam_sp", "speech") not in recorder.reasons

    vad.prob = 0.80
    clock.advance(0.6)
    await service.process_pcm_chunk("cam_sp", loud_pcm, detector_sp)
    assert recorder.reasons[-1] == ("cam_sp", "speech")


async def test_vad_in_ai_or_volume_blocks_non_speech_volume_fallback() -> None:
    class _MusicClassifier:
        def classify_pcm16(self, pcm_bytes: bytes) -> AudioClassification | None:
            return AudioClassification(label="Music", confidence=0.80, category=None)

    clock = FakeClock(datetime(2026, 12, 30, 15, 0, 0, tzinfo=UTC))
    recorder = _ReasonRecorder()
    vad = _FakeVad(prob=0.05)
    service = AudioMonitorService(
        clock=clock,
        audio_source=FakeAudioSource(),
        recorder=recorder,
        clip_repo=FakeClipRepo(),
        classifier=_MusicClassifier(),
        vad=vad,
    )
    detector = AudioTriggerDetector(
        AudioTriggerConfig(
            mode=TriggerMode.AI_OR_VOLUME,
            threshold_dbfs=-35.0,
            ai_noise_floor_dbfs=-60.0,
            min_duration_seconds=0.0,
            ai_classes=[AudioClassGroup.SPEECH],
            vad_enabled=True,
            vad_threshold=0.50,
        )
    )
    loud_pcm = struct.pack("<4h", 12000, -12000, 12000, -12000)

    await service.process_pcm_chunk("cam1", loud_pcm, detector)
    assert recorder.reasons == []

    vad.prob = 0.85
    clock.advance(0.6)
    await service.process_pcm_chunk("cam1", loud_pcm, detector)
    assert recorder.reasons == [("cam1", "speech")]


async def test_vad_skips_in_silence_resets_after_idle_and_falls_back_when_model_unavailable() -> (
    None
):
    clock = FakeClock(datetime(2026, 12, 30, 15, 0, 0, tzinfo=UTC))
    recorder = _ReasonRecorder()
    vad = _FakeVad(prob=0.80)
    service = AudioMonitorService(
        clock=clock,
        audio_source=FakeAudioSource(),
        recorder=recorder,
        clip_repo=FakeClipRepo(),
        vad=vad,
    )
    detector = AudioTriggerDetector(
        AudioTriggerConfig(
            mode=TriggerMode.VOLUME,
            threshold_dbfs=-35.0,
            min_duration_seconds=0.0,
            vad_enabled=True,
            vad_threshold=0.50,
        )
    )
    quiet_pcm = struct.pack("<4h", 5, -5, 5, -5)
    loud_pcm = struct.pack("<4h", 12000, -12000, 12000, -12000)

    # Silence skips VAD completely.
    await service.process_pcm_chunk("cam1", quiet_pcm, detector)
    assert vad.calls == []

    # Active sound marks VAD active; >= 2s of silence afterwards resets state.
    await service.process_pcm_chunk("cam1", loud_pcm, detector)
    assert len(vad.calls) == 1
    clock.advance(2.5)
    await service.process_pcm_chunk("cam1", quiet_pcm, detector)
    assert vad.resets == ["cam1"]

    # When model is unavailable (None), volume mode falls back instead of blocking everything.
    vad.prob = None
    recorder2 = _ReasonRecorder()
    service2 = AudioMonitorService(
        clock=clock,
        audio_source=FakeAudioSource(),
        recorder=recorder2,
        clip_repo=FakeClipRepo(),
        vad=vad,
    )
    detector2 = AudioTriggerDetector(
        AudioTriggerConfig(
            mode=TriggerMode.VOLUME,
            threshold_dbfs=-35.0,
            min_duration_seconds=0.0,
            vad_enabled=True,
        )
    )
    await service2.process_pcm_chunk("cam2", loud_pcm, detector2)
    assert recorder2.reasons == [("cam2", "audio")]
