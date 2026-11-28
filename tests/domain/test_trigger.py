"""Unit tests for the audio trigger domain state machine."""

from datetime import UTC, datetime, timedelta

from ipcamera.domain.models import AudioLevelSample, AudioTriggerConfig
from ipcamera.domain.trigger import AudioTriggerDetector, TriggerAction, TriggerState


def _sample(ts: datetime, rms_dbfs: float, peak_dbfs: float | None = None) -> AudioLevelSample:
    return AudioLevelSample(
        camera_id="cam_front",
        timestamp=ts,
        rms_dbfs=rms_dbfs,
        peak_dbfs=peak_dbfs if peak_dbfs is not None else rms_dbfs,
    )


def test_stays_idle_below_threshold() -> None:
    config = AudioTriggerConfig(threshold_dbfs=-35.0, min_duration_seconds=0.5)
    detector = AudioTriggerDetector(config)
    t0 = datetime(2026, 11, 16, 18, 0, 0, tzinfo=UTC)

    decision = detector.process(_sample(t0, -50.0))

    assert decision.action == TriggerAction.NONE
    assert decision.state == TriggerState.IDLE


def test_ignores_short_spike_shorter_than_min_duration() -> None:
    config = AudioTriggerConfig(threshold_dbfs=-35.0, min_duration_seconds=0.5)
    detector = AudioTriggerDetector(config)
    t0 = datetime(2026, 11, 16, 18, 0, 0, tzinfo=UTC)

    d1 = detector.process(_sample(t0, -25.0))
    d2 = detector.process(_sample(t0 + timedelta(seconds=0.3), -45.0))

    assert d1.state == TriggerState.CONFIRMING
    assert d1.action == TriggerAction.NONE
    assert d2.state == TriggerState.IDLE
    assert d2.action == TriggerAction.NONE


def test_triggers_recording_for_configured_duration_and_stops() -> None:
    config = AudioTriggerConfig(
        threshold_dbfs=-35.0,
        min_duration_seconds=0.5,
        record_duration_seconds=30.0,
        cooldown_seconds=10.0,
        extend_on_retrigger=False,
    )
    detector = AudioTriggerDetector(config)
    t0 = datetime(2026, 11, 16, 18, 0, 0, tzinfo=UTC)

    # Confirming at t0
    d1 = detector.process(_sample(t0, -28.0, peak_dbfs=-22.0))
    assert d1.state == TriggerState.CONFIRMING

    # Sustained above threshold at t0 + 0.5s -> start recording
    d2 = detector.process(_sample(t0 + timedelta(seconds=0.5), -26.0, peak_dbfs=-20.0))
    assert d2.action == TriggerAction.START_RECORDING
    assert d2.state == TriggerState.RECORDING
    assert d2.remaining_seconds == 30.0

    # Still recording at t0 + 29.0s
    d3 = detector.process(_sample(t0 + timedelta(seconds=29.0), -60.0))
    assert d3.action == TriggerAction.NONE
    assert d3.state == TriggerState.RECORDING
    assert d3.remaining_seconds == 1.5

    # Stops at t0 + 30.5s (0.5s + 30.0s)
    d4 = detector.process(_sample(t0 + timedelta(seconds=30.5), -60.0))
    assert d4.action == TriggerAction.STOP_RECORDING
    assert d4.state == TriggerState.COOLDOWN
    assert d4.remaining_seconds == 10.0
    assert d4.peak_dbfs == -20.0


def test_extends_recording_with_tail_and_respects_max_duration() -> None:
    config = AudioTriggerConfig(
        threshold_dbfs=-35.0,
        min_duration_seconds=0.0,
        record_duration_seconds=30.0,
        extend_tail_seconds=15.0,
        max_duration_seconds=120.0,
        cooldown_seconds=0.0,
        extend_on_retrigger=True,
    )
    detector = AudioTriggerDetector(config)
    t0 = datetime(2026, 11, 16, 18, 0, 0, tzinfo=UTC)

    d_start = detector.process(_sample(t0, -25.0))
    assert d_start.action == TriggerAction.START_RECORDING

    # Sound at t0 + 10s: t0 + 10 + 15 = 25s < 30s -> does NOT shorten or extend
    d_early = detector.process(_sample(t0 + timedelta(seconds=10), -20.0))
    assert d_early.action == TriggerAction.NONE

    # Sound at t0 + 25s: extends to 25 + 15 = 40s
    d_ext = detector.process(_sample(t0 + timedelta(seconds=25), -20.0))
    assert d_ext.action == TriggerAction.EXTEND_RECORDING
    assert d_ext.state == TriggerState.RECORDING

    # At t0 + 35s, still recording because it was extended to 40s
    d_mid = detector.process(_sample(t0 + timedelta(seconds=35), -60.0))
    assert d_mid.state == TriggerState.RECORDING

    # At t0 + 40s, stops
    d_stop = detector.process(_sample(t0 + timedelta(seconds=40), -60.0))
    assert d_stop.action == TriggerAction.STOP_RECORDING
    assert d_stop.state == TriggerState.IDLE


def test_max_duration_caps_continuous_retriggering() -> None:
    config = AudioTriggerConfig(
        threshold_dbfs=-35.0,
        min_duration_seconds=0.0,
        record_duration_seconds=30.0,
        extend_tail_seconds=15.0,
        max_duration_seconds=60.0,
        cooldown_seconds=0.0,
        extend_on_retrigger=True,
    )
    detector = AudioTriggerDetector(config)
    t0 = datetime(2026, 11, 16, 18, 0, 0, tzinfo=UTC)

    detector.process(_sample(t0, -25.0))
    # Continuous sound every 10s
    for sec in (20, 30, 40, 50):
        d = detector.process(_sample(t0 + timedelta(seconds=sec), -25.0))
        assert d.state == TriggerState.RECORDING

    # At hard cap (60s), stops even if sound is still loud
    d_cap = detector.process(_sample(t0 + timedelta(seconds=60), -25.0))
    assert d_cap.action == TriggerAction.STOP_RECORDING
    assert d_cap.state == TriggerState.IDLE


def test_cooldown_prevents_immediate_retrigger() -> None:
    config = AudioTriggerConfig(
        threshold_dbfs=-35.0,
        min_duration_seconds=0.0,
        record_duration_seconds=10.0,
        cooldown_seconds=5.0,
    )
    detector = AudioTriggerDetector(config)
    t0 = datetime(2026, 11, 16, 18, 0, 0, tzinfo=UTC)

    detector.process(_sample(t0, -25.0))
    detector.process(_sample(t0 + timedelta(seconds=10), -60.0))  # -> COOLDOWN

    # Loud sound during cooldown is ignored
    d_during = detector.process(_sample(t0 + timedelta(seconds=12), -20.0))
    assert d_during.state == TriggerState.COOLDOWN
    assert d_during.action == TriggerAction.NONE

    # After cooldown expires (t0 + 15s), returns to IDLE and can trigger again
    d_after = detector.process(_sample(t0 + timedelta(seconds=15), -60.0))
    assert d_after.state == TriggerState.IDLE
    d_retrigger = detector.process(_sample(t0 + timedelta(seconds=16), -20.0))
    assert d_retrigger.action == TriggerAction.START_RECORDING


def test_auto_threshold_adapts_to_quiet_and_noisy_rooms() -> None:
    t0 = datetime(2026, 11, 16, 18, 0, 0, tzinfo=UTC)
    cfg = AudioTriggerConfig(
        auto_threshold=True,
        sensitivity_pct=60,
        min_duration_seconds=0.0,
    )

    quiet_detector = AudioTriggerDetector(cfg)
    for i in range(10):
        quiet_detector.process(_sample(t0 + timedelta(seconds=i), -62.0))
    assert quiet_detector.ambient_noise_dbfs is not None
    assert -63.0 <= quiet_detector.ambient_noise_dbfs <= -61.0
    # -45 dBFS speech easily exceeds adaptive threshold (~ -50.8 dBFS) in quiet room
    d_quiet = quiet_detector.process(_sample(t0 + timedelta(seconds=11), -45.0))
    assert d_quiet.action == TriggerAction.START_RECORDING

    noisy_detector = AudioTriggerDetector(cfg)
    for i in range(10):
        noisy_detector.process(_sample(t0 + timedelta(seconds=i), -44.0))
    # Same -41 dBFS background hum stays IDLE in noisier room (threshold ~ -32.8 dBFS)
    d_hum = noisy_detector.process(_sample(t0 + timedelta(seconds=11), -41.0))
    assert d_hum.action == TriggerAction.NONE
    assert d_hum.state == TriggerState.IDLE
    # Loud event (-28 dBFS) still triggers cleanly
    d_loud = noisy_detector.process(_sample(t0 + timedelta(seconds=12), -28.0))
    assert d_loud.action == TriggerAction.START_RECORDING


def test_auto_threshold_does_not_drift_upward_during_recording() -> None:
    t0 = datetime(2026, 11, 16, 18, 0, 0, tzinfo=UTC)
    cfg = AudioTriggerConfig(
        auto_threshold=True,
        sensitivity_pct=60,
        min_duration_seconds=0.0,
        record_duration_seconds=20.0,
    )
    detector = AudioTriggerDetector(cfg)
    detector.process(_sample(t0, -60.0))
    baseline = detector.ambient_noise_dbfs
    assert baseline == -60.0

    # Start recording on loud -18 dBFS sound and sustain it for 15 seconds
    d_start = detector.process(_sample(t0 + timedelta(seconds=1), -18.0))
    assert d_start.action == TriggerAction.START_RECORDING
    for s in range(2, 16):
        detector.process(_sample(t0 + timedelta(seconds=s), -15.0))

    assert detector.ambient_noise_dbfs == baseline


def test_auto_threshold_sensitivity_slider_scales_headroom() -> None:
    t0 = datetime(2026, 11, 16, 18, 0, 0, tzinfo=UTC)
    low_sens = AudioTriggerDetector(AudioTriggerConfig(auto_threshold=True, sensitivity_pct=20))
    high_sens = AudioTriggerDetector(AudioTriggerConfig(auto_threshold=True, sensitivity_pct=90))

    low_sens.process(_sample(t0, -58.0))
    high_sens.process(_sample(t0, -58.0))

    assert high_sens.effective_threshold_dbfs < low_sens.effective_threshold_dbfs


def _detector_in_room(ambient_dbfs: float, sensitivity_pct: int) -> AudioTriggerDetector:
    cfg = AudioTriggerConfig(
        auto_threshold=True, sensitivity_pct=sensitivity_pct, min_duration_seconds=0.0
    )
    detector = AudioTriggerDetector(cfg)
    detector.process(_sample(datetime(2026, 11, 16, 18, 0, 0, tzinfo=UTC), ambient_dbfs))
    return detector


def test_auto_threshold_when_least_sensitive_in_quiet_room_ignores_singing() -> None:
    detector = _detector_in_room(-78.0, sensitivity_pct=0)

    decision = detector.process(_sample(datetime(2026, 11, 16, 18, 0, 1, tzinfo=UTC), -35.0))

    assert decision.action == TriggerAction.NONE


def test_auto_threshold_when_least_sensitive_requires_loud_sound() -> None:
    detector = _detector_in_room(-78.0, sensitivity_pct=0)

    assert detector.effective_threshold_dbfs == -15.0


def test_auto_threshold_when_most_sensitive_sits_just_above_ambient() -> None:
    detector = _detector_in_room(-78.0, sensitivity_pct=100)

    assert detector.effective_threshold_dbfs == -74.0
