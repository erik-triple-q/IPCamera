"""Application service for monitoring camera audio and triggering recordings."""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from ipcamera.application.audio_math import pcm16_to_dbfs
from ipcamera.application.ports import (
    AudioClassifier,
    AudioStreamSource,
    ClipRecorder,
    ClipRepository,
    Clock,
    Notifier,
    VoiceActivityDetector,
)
from ipcamera.application.task_utils import BackgroundTaskGroup
from ipcamera.domain.audio_classes import AudioClassGroup, AudioClassification
from ipcamera.domain.models import (
    AudioLevelSample,
    AudioTriggerConfig,
    Camera,
    NotificationEvent,
    RecordingClip,
    TriggerMode,
)
from ipcamera.domain.trigger import AudioTriggerDetector, TriggerAction, TriggerState

logger = logging.getLogger(__name__)

_YAMNET_WINDOW_BYTES = 15600 * 2  # 0.975s of 16 kHz mono int16 PCM
_CLASSIFY_INTERVAL_SECONDS = 0.5
_MIN_SPEECH_STREAK = 2
_VAD_SILENCE_RESET_SECONDS = 2.0
# Audio triggers and manual recordings are coordinated here, so they share one recorder holder.
_RECORDER_HOLDER = "audio"


@dataclass(frozen=True, slots=True)
class AudioStatusEvent:
    """Real-time audio telemetry published to UI subscribers."""

    camera_id: str
    timestamp: datetime
    rms_dbfs: float
    peak_dbfs: float
    state: TriggerState
    threshold_dbfs: float
    trigger_enabled: bool = True
    trigger_mode: str = "volume"
    manual_recording: bool = False
    manual_elapsed_seconds: float | None = None
    remaining_seconds: float | None = None
    max_remaining_seconds: float | None = None
    ai_label: str | None = None
    ai_confidence: float | None = None
    trigger_reason: str | None = None
    ambient_dbfs: float | None = None
    auto_threshold: bool = False


class AudioMonitorService:
    """Monitors PCM audio streams and orchestrates audio-triggered recordings."""

    def __init__(
        self,
        clock: Clock,
        audio_source: AudioStreamSource,
        recorder: ClipRecorder,
        clip_repo: ClipRepository,
        on_status: Callable[[AudioStatusEvent], None] | None = None,
        classifier: AudioClassifier | None = None,
        notifier: Notifier | None = None,
        manual_chunk_seconds: float = 1800.0,
        vad: VoiceActivityDetector | None = None,
    ) -> None:
        self._clock = clock
        self._audio_source = audio_source
        self._recorder = recorder
        self._clip_repo = clip_repo
        self._on_status = on_status
        self._classifier = classifier
        self._vad = vad
        self._notifier = notifier
        self._manual_chunk_seconds = manual_chunk_seconds
        self._cameras: dict[str, Camera] = {}
        self._detectors: dict[str, AudioTriggerDetector] = {}
        self._pcm_buffers: dict[str, bytearray] = {}
        self._last_classified_at: dict[str, datetime] = {}
        self._last_classification: dict[str, AudioClassification] = {}
        self._speech_streak: dict[str, int] = {}
        self._vad_last_active: dict[str, datetime] = {}
        self._manual_recording: set[str] = set()
        self._manual_started_at: dict[str, datetime] = {}
        self._active_reason: dict[str, str] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._bg_tasks = BackgroundTaskGroup()

    def start_camera(self, camera: Camera) -> None:
        """Start monitoring a camera if enabled and not already running."""
        self._cameras[camera.id] = camera
        if not camera.enabled or camera.id in self._tasks:
            return
        effective_trigger = (
            camera.audio_trigger
            if camera.triggers_enabled
            else camera.audio_trigger.model_copy(update={"enabled": False})
        )
        detector = AudioTriggerDetector(effective_trigger)
        self._detectors[camera.id] = detector
        self._tasks[camera.id] = asyncio.create_task(
            self._run_camera_loop(camera.id, detector),
            name=f"audio-monitor-{camera.id}",
        )

    def update_trigger_config(self, camera_id: str, config: AudioTriggerConfig) -> None:
        """Update trigger parameters live for a monitored camera."""
        cam = self._cameras.get(camera_id)
        if cam is not None:
            self._cameras[camera_id] = cam.model_copy(update={"audio_trigger": config})
        if detector := self._detectors.get(camera_id):
            effective = (
                config
                if (cam is None or cam.triggers_enabled)
                else config.model_copy(update={"enabled": False})
            )
            detector.update_config(effective)

    def update_camera(self, camera: Camera) -> None:
        """Update cached camera settings (including master triggers_enabled) live."""
        self._cameras[camera.id] = camera
        if detector := self._detectors.get(camera.id):
            effective = (
                camera.audio_trigger
                if camera.triggers_enabled
                else camera.audio_trigger.model_copy(update={"enabled": False})
            )
            detector.update_config(effective)

    async def stop_camera(self, camera_id: str) -> None:
        """Stop monitoring a single camera cleanly."""
        self._manual_recording.discard(camera_id)
        self._manual_started_at.pop(camera_id, None)
        self._speech_streak.pop(camera_id, None)
        self._vad_last_active.pop(camera_id, None)
        if self._vad is not None:
            self._vad.reset(camera_id)
        task = self._tasks.pop(camera_id, None)
        self._detectors.pop(camera_id, None)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def start_manual_recording(self, camera: Camera) -> None:
        """Start a manual recording for a camera regardless of audio trigger state."""
        if camera.id in self._manual_recording:
            return
        now = self._clock.now()
        self._manual_recording.add(camera.id)
        self._manual_started_at[camera.id] = now
        detector = self._detectors.get(camera.id)
        if detector is None or detector.state != TriggerState.RECORDING:
            chunk_secs = self._manual_chunk_seconds if self._manual_chunk_seconds > 0 else None
            await self._recorder.start(
                camera.id,
                now,
                trigger_reason="manual",
                segment_seconds=chunk_secs,
                on_chunk_ready=self._save_chunk,
                holder=_RECORDER_HOLDER,
            )
        self._emit_manual_status(camera.id, is_manual=True)

    async def _save_chunk(self, clip: RecordingClip) -> None:
        await asyncio.to_thread(self._clip_repo.save, clip)

    async def stop_manual_recording(self, camera_id: str) -> RecordingClip | None:
        """Stop an active manual recording and persist the clip."""
        if camera_id not in self._manual_recording:
            return None
        self._manual_recording.discard(camera_id)
        self._manual_started_at.pop(camera_id, None)
        self._emit_manual_status(camera_id, is_manual=False)
        # Cut: a manual stop always yields its own clip, even while vision keeps recording.
        clip = await self._recorder.stop(camera_id, -90.0, holder=_RECORDER_HOLDER, cut=True)
        if clip is not None:
            await asyncio.to_thread(self._clip_repo.save, clip)
        return clip

    def _emit_manual_status(self, camera_id: str, is_manual: bool) -> None:
        """Broadcast an immediate status update on manual record start/stop."""
        if self._on_status is None:
            return
        detector = self._detectors.get(camera_id)
        now = self._clock.now()
        trigger_enabled = detector.config.enabled if detector is not None else False
        trigger_mode = detector.config.mode.value if detector is not None else TriggerMode.OFF.value
        threshold = (
            detector.effective_ai_gate_dbfs
            if detector is not None and detector.config.mode == TriggerMode.AI
            else (detector.effective_volume_threshold_dbfs if detector is not None else -35.0)
        )
        state = (
            TriggerState.RECORDING
            if is_manual
            else (detector.state if detector is not None else TriggerState.IDLE)
        )
        self._on_status(
            AudioStatusEvent(
                camera_id=camera_id,
                timestamp=now,
                rms_dbfs=-90.0,
                peak_dbfs=-90.0,
                state=state,
                threshold_dbfs=threshold,
                trigger_enabled=trigger_enabled,
                trigger_mode=trigger_mode,
                manual_recording=is_manual,
                manual_elapsed_seconds=0.0 if is_manual else None,
                remaining_seconds=None,
                max_remaining_seconds=None,
                trigger_reason="manual" if is_manual else None,
                ambient_dbfs=detector.ambient_noise_dbfs if detector is not None else None,
                auto_threshold=detector.config.auto_threshold if detector is not None else False,
            )
        )

    async def restart_camera(self, camera: Camera) -> None:
        """Restart monitoring for a camera (or stop it if disabled)."""
        await self.stop_camera(camera.id)
        self.start_camera(camera)

    async def stop_all(self) -> None:
        """Cancel all running monitor tasks cleanly."""
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        self._detectors.clear()
        self._speech_streak.clear()
        if self._vad is not None:
            for cam_id in list(self._vad_last_active):
                self._vad.reset(cam_id)
        self._vad_last_active.clear()
        await self._bg_tasks.cancel_all()

    async def _run_camera_loop(self, camera_id: str, detector: AudioTriggerDetector) -> None:
        try:
            # Always the native stream: copy is free, HEVC included (no transcode).
            await self._recorder.start_buffer(camera_id, detector.config.pre_roll_seconds)
            cam = self._cameras.get(camera_id)
            if cam is not None and cam.audio_mode == "off":
                await asyncio.Event().wait()
                return
            while True:
                try:
                    async for chunk in self._audio_source.stream_pcm(
                        camera_id,
                        speech_bandpass=detector.config.speech_bandpass,
                    ):
                        await self.process_pcm_chunk(camera_id, chunk, detector)
                except asyncio.CancelledError:
                    if detector.state == TriggerState.RECORDING:
                        await self._finalize_recording(camera_id, -90.0)
                    raise
                except Exception:
                    logger.exception("Audio stream error for camera %s; retrying in 3s", camera_id)
                    if detector.state == TriggerState.RECORDING:
                        await self._finalize_recording(camera_id, -90.0)
                await asyncio.sleep(3.0)
        finally:
            await self._recorder.stop_buffer(camera_id)

    async def process_pcm_chunk(
        self,
        camera_id: str,
        pcm_chunk: bytes,
        detector: AudioTriggerDetector,
    ) -> None:
        """Process a single PCM chunk through the trigger detector."""
        now = self._clock.now()
        rms_dbfs, peak_dbfs = pcm16_to_dbfs(pcm_chunk)
        classification = (
            await self._maybe_classify(camera_id, pcm_chunk, rms_dbfs, now, detector)
            if detector.config.enabled
            else None
        )

        effective_rms = rms_dbfs
        trigger_reason = "audio"
        vad_prob = await self._maybe_check_vad(camera_id, pcm_chunk, rms_dbfs, now, detector)
        vad_blocks_speech = (
            detector.config.vad_enabled
            and vad_prob is not None
            and vad_prob < detector.config.vad_threshold
        )
        vad_confirms_speech = (
            detector.config.vad_enabled
            and vad_prob is not None
            and vad_prob >= detector.config.vad_threshold
        )

        if (
            detector.config.mode == TriggerMode.VOLUME
            and detector.config.vad_enabled
            and vad_prob is not None
            and rms_dbfs >= detector.effective_volume_threshold_dbfs
        ):
            if vad_confirms_speech:
                trigger_reason = "speech"
            elif detector.state != TriggerState.RECORDING:
                effective_rms = -90.0
        elif detector.config.mode in (TriggerMode.AI, TriggerMode.AI_OR_VOLUME):
            gate = detector.effective_ai_gate_dbfs
            raw_volume_fallback = (
                detector.config.mode == TriggerMode.AI_OR_VOLUME
                and rms_dbfs >= detector.effective_volume_threshold_dbfs
            )
            is_volume_fallback = raw_volume_fallback and not vad_blocks_speech
            if rms_dbfs >= gate:
                speech_confirmed = (
                    classification is not None
                    and classification.category == AudioClassGroup.SPEECH
                    and not vad_blocks_speech
                    and (
                        detector.state == TriggerState.RECORDING
                        or self._speech_streak.get(camera_id, 0) >= _MIN_SPEECH_STREAK
                    )
                )
                non_speech_match = (
                    classification is not None
                    and classification.category is not None
                    and classification.category != AudioClassGroup.SPEECH
                )
                confident_match = (
                    classification is not None
                    and classification.confidence >= detector.config.ai_min_confidence
                    and (speech_confirmed or non_speech_match)
                    and (
                        not detector.config.ai_classes
                        or classification.category in detector.config.ai_classes
                    )
                )
                if (
                    confident_match
                    and classification is not None
                    and classification.category is not None
                ):
                    trigger_reason = classification.category.value
                elif is_volume_fallback and vad_confirms_speech:
                    trigger_reason = "speech"
                if (
                    detector.state != TriggerState.RECORDING
                    and detector.config.ai_classes
                    and not is_volume_fallback
                    and not confident_match
                ):
                    effective_rms = -90.0

        sample = AudioLevelSample(
            camera_id=camera_id,
            timestamp=now,
            rms_dbfs=effective_rms,
            peak_dbfs=peak_dbfs,
        )
        decision = detector.process(sample)
        is_manual = camera_id in self._manual_recording

        if not is_manual:
            if decision.action == TriggerAction.START_RECORDING:
                recording_started = await self._recorder.start(
                    camera_id,
                    now,
                    trigger_reason=trigger_reason,
                    holder=_RECORDER_HOLDER,
                )
                if recording_started:
                    self._active_reason[camera_id] = trigger_reason
                    logger.info(
                        "Audio trigger START for %s (rms=%.1f dBFS, reason=%s)",
                        camera_id,
                        rms_dbfs,
                        trigger_reason,
                    )
                    cam = self._cameras.get(camera_id)
                    if self._notifier is not None and (cam is None or cam.notifications_enabled):
                        self._bg_tasks.spawn(
                            self._notifier.notify(
                                NotificationEvent(
                                    camera_id=camera_id,
                                    camera_name=cam.name if cam is not None else camera_id,
                                    reason=trigger_reason,
                                    timestamp=now,
                                )
                            ),
                            name=f"notify-audio-{camera_id}",
                        )
            elif decision.action == TriggerAction.EXTEND_RECORDING:
                logger.debug(
                    "Audio trigger EXTEND for %s (rms=%.1f dBFS, remaining=%ss)",
                    camera_id,
                    rms_dbfs,
                    decision.remaining_seconds,
                )
            elif decision.action == TriggerAction.STOP_RECORDING:
                self._active_reason.pop(camera_id, None)
                logger.info(
                    "Audio trigger STOP for %s (peak=%.1f dBFS)",
                    camera_id,
                    decision.peak_dbfs,
                )
                await self._finalize_recording(camera_id, decision.peak_dbfs)

        if self._on_status is not None:
            manual_elapsed: float | None = None
            if is_manual and (started := self._manual_started_at.get(camera_id)) is not None:
                manual_elapsed = max(0.0, round((now - started).total_seconds(), 1))
            active_threshold = (
                detector.effective_ai_gate_dbfs
                if detector.config.mode == TriggerMode.AI
                else detector.effective_volume_threshold_dbfs
            )
            self._on_status(
                AudioStatusEvent(
                    camera_id=camera_id,
                    timestamp=now,
                    rms_dbfs=rms_dbfs,
                    peak_dbfs=peak_dbfs,
                    state=TriggerState.RECORDING if is_manual else decision.state,
                    threshold_dbfs=active_threshold,
                    trigger_enabled=detector.config.enabled,
                    trigger_mode=detector.config.mode.value,
                    manual_recording=is_manual,
                    manual_elapsed_seconds=manual_elapsed,
                    remaining_seconds=None if is_manual else decision.remaining_seconds,
                    max_remaining_seconds=None if is_manual else decision.max_remaining_seconds,
                    ai_label=classification.label if classification is not None else None,
                    ai_confidence=(
                        classification.confidence if classification is not None else None
                    ),
                    trigger_reason=(
                        "manual"
                        if is_manual
                        else (
                            self._active_reason.get(camera_id)
                            if decision.state == TriggerState.RECORDING
                            else None
                        )
                    ),
                    ambient_dbfs=detector.ambient_noise_dbfs,
                    auto_threshold=detector.config.auto_threshold,
                )
            )

    async def _maybe_check_vad(
        self,
        camera_id: str,
        pcm_chunk: bytes,
        rms_dbfs: float,
        now: datetime,
        detector: AudioTriggerDetector,
    ) -> float | None:
        if (
            self._vad is None
            or not detector.config.enabled
            or not detector.config.vad_enabled
        ):
            return None
        gate = (
            detector.effective_ai_gate_dbfs
            if detector.config.mode in (TriggerMode.AI, TriggerMode.AI_OR_VOLUME)
            else detector.effective_volume_threshold_dbfs
        )
        if rms_dbfs >= gate:
            self._vad_last_active[camera_id] = now
            return await asyncio.to_thread(self._vad.speech_probability, camera_id, pcm_chunk)
        last_active = self._vad_last_active.get(camera_id)
        if (
            last_active is not None
            and (now - last_active).total_seconds() >= _VAD_SILENCE_RESET_SECONDS
        ):
            self._vad.reset(camera_id)
            self._vad_last_active.pop(camera_id, None)
        return None

    async def _maybe_classify(
        self,
        camera_id: str,
        pcm_chunk: bytes,
        rms_dbfs: float,
        now: datetime,
        detector: AudioTriggerDetector,
    ) -> AudioClassification | None:
        buf = self._pcm_buffers.setdefault(camera_id, bytearray())
        buf.extend(pcm_chunk)
        if len(buf) > _YAMNET_WINDOW_BYTES:
            del buf[: len(buf) - _YAMNET_WINDOW_BYTES]

        if self._classifier is None or detector.config.mode not in (
            TriggerMode.AI,
            TriggerMode.AI_OR_VOLUME,
        ):
            self._last_classification.pop(camera_id, None)
            self._speech_streak.pop(camera_id, None)
            return None

        if rms_dbfs < detector.effective_ai_gate_dbfs:
            self._last_classification.pop(camera_id, None)
            self._speech_streak[camera_id] = 0
            return None

        last_at = self._last_classified_at.get(camera_id)
        if last_at is not None and (now - last_at).total_seconds() < _CLASSIFY_INTERVAL_SECONDS:
            return self._last_classification.get(camera_id)

        self._last_classified_at[camera_id] = now
        result = await asyncio.to_thread(self._classifier.classify_pcm16, bytes(buf))
        if (
            result is not None
            and result.category == AudioClassGroup.SPEECH
            and result.confidence >= detector.config.ai_min_confidence
        ):
            self._speech_streak[camera_id] = self._speech_streak.get(camera_id, 0) + 1
        else:
            self._speech_streak[camera_id] = 0
        if result is not None:
            self._last_classification[camera_id] = result
        return result

    async def _finalize_recording(self, camera_id: str, peak_dbfs: float) -> None:
        clip = await self._recorder.stop(camera_id, peak_dbfs, holder=_RECORDER_HOLDER)
        if clip is not None:
            await asyncio.to_thread(self._clip_repo.save, clip)
