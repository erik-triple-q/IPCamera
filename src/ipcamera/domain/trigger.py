"""Pure state machine for audio-level triggered recording."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from ipcamera.domain.models import AudioLevelSample, AudioTriggerConfig, TriggerMode

_AUTO_MIN_MARGIN_DB = 4.0
_AUTO_LOUD_THRESHOLD_DBFS = -15.0


class TriggerState(StrEnum):
    """Lifecycle states of the audio trigger detector."""

    IDLE = "idle"
    CONFIRMING = "confirming"
    RECORDING = "recording"
    COOLDOWN = "cooldown"


class TriggerAction(StrEnum):
    """Actions emitted by the detector for the application layer."""

    NONE = "none"
    START_RECORDING = "start_recording"
    EXTEND_RECORDING = "extend_recording"
    STOP_RECORDING = "stop_recording"


@dataclass(frozen=True, slots=True)
class TriggerDecision:
    """Outcome of processing a single audio level sample."""

    action: TriggerAction
    state: TriggerState
    peak_dbfs: float
    remaining_seconds: float | None = None
    max_remaining_seconds: float | None = None


class AudioTriggerDetector:
    """Deterministic state machine that decides when to start, extend, or stop recording."""

    def __init__(self, config: AudioTriggerConfig) -> None:
        self._config = config
        self._state = TriggerState.IDLE
        self._confirm_since: datetime | None = None
        self._recording_started_at: datetime | None = None
        self._record_until: datetime | None = None
        self._cooldown_since: datetime | None = None
        self._peak_dbfs: float = -90.0
        self._ambient_dbfs: float | None = None

    @property
    def state(self) -> TriggerState:
        """Return the current detector state."""
        return self._state

    @property
    def config(self) -> AudioTriggerConfig:
        """Return the active trigger configuration."""
        return self._config

    @property
    def ambient_noise_dbfs(self) -> float | None:
        """Return the estimated background room noise level in dBFS, if measured."""
        return round(self._ambient_dbfs, 1) if self._ambient_dbfs is not None else None

    @property
    def effective_volume_threshold_dbfs(self) -> float:
        """Return the active volume threshold (adaptive when auto_threshold is on)."""
        if not self._config.auto_threshold or self._ambient_dbfs is None:
            return self._config.threshold_dbfs
        # Interpolate from "just above the room" (100%) to "only loud sound" (0%). The quadratic
        # curve keeps the middle of the slider close to the room so normal speech still triggers,
        # while the strict end reaches a fixed loud level regardless of how quiet the room is.
        most_sensitive = self._ambient_dbfs + _AUTO_MIN_MARGIN_DB
        strictness = (1.0 - self._config.sensitivity_pct / 100.0) ** 2
        span = max(0.0, _AUTO_LOUD_THRESHOLD_DBFS - most_sensitive)
        return round(most_sensitive + strictness * span, 1)

    @property
    def effective_ai_gate_dbfs(self) -> float:
        """Return the active AI noise-floor gate (adaptive when auto_threshold is on)."""
        if not self._config.auto_threshold or self._ambient_dbfs is None:
            return self._config.ai_noise_floor_dbfs
        margin_db = 12.0 - 0.09 * self._config.sensitivity_pct
        return round(max(-75.0, min(-20.0, self._ambient_dbfs + margin_db)), 1)

    @property
    def effective_threshold_dbfs(self) -> float:
        """Return the primary active dBFS threshold for UI display and gating."""
        return self._active_threshold()

    def update_config(self, config: AudioTriggerConfig) -> None:
        """Apply updated trigger configuration without losing active state."""
        self._config = config

    def process(self, sample: AudioLevelSample) -> TriggerDecision:
        """Evaluate an audio sample and return the resulting state and action."""
        ts = sample.timestamp
        if self._ambient_dbfs is None and sample.rms_dbfs > -89.5:
            self._ambient_dbfs = max(-78.0, min(-25.0, sample.rms_dbfs))

        if not self._config.enabled:
            return self._handle_disabled()

        if self._state == TriggerState.IDLE:
            return self._handle_idle(sample, ts)
        if self._state == TriggerState.CONFIRMING:
            return self._handle_confirming(sample, ts)
        if self._state == TriggerState.RECORDING:
            return self._handle_recording(sample, ts)
        return self._handle_cooldown(sample, ts)

    def _handle_disabled(self) -> TriggerDecision:
        if self._state == TriggerState.RECORDING:
            peak = self._peak_dbfs
            self._reset_to_idle()
            return TriggerDecision(TriggerAction.STOP_RECORDING, TriggerState.IDLE, peak)
        self._reset_to_idle()
        return TriggerDecision(TriggerAction.NONE, TriggerState.IDLE, -90.0)

    def _active_threshold(self) -> float:
        if self._config.mode == TriggerMode.AI:
            return self.effective_ai_gate_dbfs
        if self._config.mode == TriggerMode.AI_OR_VOLUME:
            return min(self.effective_ai_gate_dbfs, self.effective_volume_threshold_dbfs)
        return self.effective_volume_threshold_dbfs

    def _update_ambient_floor(self, rms_dbfs: float) -> None:
        if rms_dbfs <= -89.5:
            return
        clamped = max(-78.0, min(-25.0, rms_dbfs))
        if self._ambient_dbfs is None:
            self._ambient_dbfs = clamped
            return
        if clamped < self._ambient_dbfs:
            self._ambient_dbfs += 0.22 * (clamped - self._ambient_dbfs)
        else:
            step = min(1.5, clamped - self._ambient_dbfs)
            self._ambient_dbfs += 0.04 * step
        self._ambient_dbfs = max(-78.0, min(-25.0, self._ambient_dbfs))

    def _handle_idle(self, sample: AudioLevelSample, ts: datetime) -> TriggerDecision:
        if sample.rms_dbfs < self._active_threshold():
            self._update_ambient_floor(sample.rms_dbfs)
            return TriggerDecision(TriggerAction.NONE, TriggerState.IDLE, sample.peak_dbfs)

        if self._config.min_duration_seconds <= 0.0:
            return self._start_recording(sample, ts)

        self._state = TriggerState.CONFIRMING
        self._confirm_since = ts
        self._peak_dbfs = sample.peak_dbfs
        return TriggerDecision(
            TriggerAction.NONE,
            TriggerState.CONFIRMING,
            sample.peak_dbfs,
            round(self._config.min_duration_seconds, 1),
        )

    def _handle_confirming(self, sample: AudioLevelSample, ts: datetime) -> TriggerDecision:
        if sample.rms_dbfs < self._active_threshold():
            self._reset_to_idle()
            return TriggerDecision(TriggerAction.NONE, TriggerState.IDLE, sample.peak_dbfs)

        self._peak_dbfs = max(self._peak_dbfs, sample.peak_dbfs)
        assert self._confirm_since is not None
        elapsed = (ts - self._confirm_since).total_seconds()
        if elapsed >= self._config.min_duration_seconds:
            return self._start_recording(sample, ts)

        rem = max(0.0, round(self._config.min_duration_seconds - elapsed, 1))
        return TriggerDecision(TriggerAction.NONE, TriggerState.CONFIRMING, self._peak_dbfs, rem)

    def _handle_recording(self, sample: AudioLevelSample, ts: datetime) -> TriggerDecision:
        self._peak_dbfs = max(self._peak_dbfs, sample.peak_dbfs)
        assert self._record_until is not None
        assert self._recording_started_at is not None

        hard_cap = self._recording_started_at + timedelta(seconds=self._config.max_duration_seconds)
        if ts >= self._record_until or ts >= hard_cap:
            peak = self._peak_dbfs
            self._enter_cooldown(ts)
            cooldown_rem = (
                round(self._config.cooldown_seconds, 1)
                if self._state == TriggerState.COOLDOWN
                else None
            )
            return TriggerDecision(
                TriggerAction.STOP_RECORDING,
                self._state,
                peak,
                cooldown_rem,
            )

        if self._config.extend_on_retrigger and sample.rms_dbfs >= self._active_threshold():
            desired_until = min(
                hard_cap,
                ts + timedelta(seconds=self._config.extend_tail_seconds),
            )
            if desired_until > self._record_until:
                self._record_until = desired_until
                return TriggerDecision(
                    TriggerAction.EXTEND_RECORDING,
                    TriggerState.RECORDING,
                    self._peak_dbfs,
                    self._remaining_seconds(ts, hard_cap),
                    self._max_remaining_seconds(ts, hard_cap),
                )

        return TriggerDecision(
            TriggerAction.NONE,
            TriggerState.RECORDING,
            self._peak_dbfs,
            self._remaining_seconds(ts, hard_cap),
            self._max_remaining_seconds(ts, hard_cap),
        )

    def _handle_cooldown(self, sample: AudioLevelSample, ts: datetime) -> TriggerDecision:
        assert self._cooldown_since is not None
        elapsed = (ts - self._cooldown_since).total_seconds()
        if elapsed >= self._config.cooldown_seconds:
            self._reset_to_idle()
            return self._handle_idle(sample, ts)
        rem = max(0.0, round(self._config.cooldown_seconds - elapsed, 1))
        return TriggerDecision(TriggerAction.NONE, TriggerState.COOLDOWN, sample.peak_dbfs, rem)

    def _start_recording(self, sample: AudioLevelSample, ts: datetime) -> TriggerDecision:
        self._state = TriggerState.RECORDING
        self._confirm_since = None
        self._recording_started_at = ts
        self._peak_dbfs = max(self._peak_dbfs, sample.peak_dbfs)
        self._record_until = ts + timedelta(seconds=self._config.record_duration_seconds)
        hard_cap = ts + timedelta(seconds=self._config.max_duration_seconds)
        return TriggerDecision(
            TriggerAction.START_RECORDING,
            TriggerState.RECORDING,
            self._peak_dbfs,
            self._remaining_seconds(ts, hard_cap),
            self._max_remaining_seconds(ts, hard_cap),
        )

    def _remaining_seconds(self, ts: datetime, hard_cap: datetime) -> float:
        assert self._record_until is not None
        effective_until = min(self._record_until, hard_cap)
        return max(0.0, round((effective_until - ts).total_seconds(), 1))

    @staticmethod
    def _max_remaining_seconds(ts: datetime, hard_cap: datetime) -> float:
        return max(0.0, round((hard_cap - ts).total_seconds(), 1))

    def _enter_cooldown(self, ts: datetime) -> None:
        self._recording_started_at = None
        self._record_until = None
        if self._config.cooldown_seconds <= 0.0:
            self._reset_to_idle()
            return
        self._state = TriggerState.COOLDOWN
        self._cooldown_since = ts

    def _reset_to_idle(self) -> None:
        self._state = TriggerState.IDLE
        self._confirm_since = None
        self._recording_started_at = None
        self._record_until = None
        self._cooldown_since = None
        self._peak_dbfs = -90.0
