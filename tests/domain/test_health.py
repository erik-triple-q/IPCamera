"""Unit tests for pure camera health tracking state machine."""

from datetime import UTC, datetime, timedelta

from ipcamera.domain.health import (
    CameraHealthStatus,
    CameraHealthTracker,
    CameraHealthTransition,
)


def _utc(seconds: int) -> datetime:
    return datetime(2026, 12, 30, 10, 0, 0, tzinfo=UTC) + timedelta(seconds=seconds)


def test_startup_grace_suppresses_initial_offline_transition() -> None:
    tracker = CameraHealthTracker(startup_grace_seconds=60.0)
    tracker.register("cam1", _utc(0))

    r1 = tracker.record("cam1", healthy=False, now=_utc(10), offline_grace_seconds=90.0)
    assert r1.transition == CameraHealthTransition.NONE
    assert r1.snapshot.status == CameraHealthStatus.CHECKING

    r2 = tracker.record("cam1", healthy=False, now=_utc(59), offline_grace_seconds=90.0)
    assert r2.transition == CameraHealthTransition.NONE
    assert r2.snapshot.status == CameraHealthStatus.CHECKING

    r3 = tracker.record("cam1", healthy=False, now=_utc(150), offline_grace_seconds=90.0)
    assert r3.transition == CameraHealthTransition.WENT_OFFLINE
    assert r3.snapshot.status == CameraHealthStatus.OFFLINE
    assert r3.snapshot.offline_since == _utc(10)


def test_online_camera_requires_full_grace_before_offline() -> None:
    tracker = CameraHealthTracker(startup_grace_seconds=60.0, recovery_checks=2)
    tracker.register("cam1", _utc(0))

    r0 = tracker.record("cam1", healthy=True, now=_utc(5), offline_grace_seconds=90.0)
    assert r0.transition == CameraHealthTransition.NONE
    assert r0.snapshot.status == CameraHealthStatus.ONLINE
    assert r0.snapshot.last_seen_at == _utc(5)

    assert (
        tracker.record("cam1", healthy=False, now=_utc(30), offline_grace_seconds=90.0).transition
        == CameraHealthTransition.NONE
    )
    assert (
        tracker.record("cam1", healthy=False, now=_utc(90), offline_grace_seconds=90.0).transition
        == CameraHealthTransition.NONE
    )

    went_off = tracker.record("cam1", healthy=False, now=_utc(120), offline_grace_seconds=90.0)
    assert went_off.transition == CameraHealthTransition.WENT_OFFLINE
    assert went_off.snapshot.status == CameraHealthStatus.OFFLINE
    assert went_off.snapshot.offline_since == _utc(30)


def test_flapping_resets_failure_and_recovery_hysteresis() -> None:
    tracker = CameraHealthTracker(startup_grace_seconds=0.0, recovery_checks=2)
    tracker.register("cam1", _utc(0))
    tracker.record("cam1", healthy=True, now=_utc(0), offline_grace_seconds=60.0)

    tracker.record("cam1", healthy=False, now=_utc(10), offline_grace_seconds=60.0)
    # Single healthy check resets pending failure window.
    tracker.record("cam1", healthy=True, now=_utc(40), offline_grace_seconds=60.0)
    assert (
        tracker.record("cam1", healthy=False, now=_utc(80), offline_grace_seconds=60.0).transition
        == CameraHealthTransition.NONE
    )

    off = tracker.record("cam1", healthy=False, now=_utc(140), offline_grace_seconds=60.0)
    assert off.transition == CameraHealthTransition.WENT_OFFLINE

    # One healthy check is not enough to recover; a subsequent failure resets the streak.
    rec1 = tracker.record("cam1", healthy=True, now=_utc(170), offline_grace_seconds=60.0)
    assert rec1.transition == CameraHealthTransition.NONE
    assert rec1.snapshot.status == CameraHealthStatus.OFFLINE
    tracker.record("cam1", healthy=False, now=_utc(200), offline_grace_seconds=60.0)
    assert (
        tracker.record("cam1", healthy=True, now=_utc(230), offline_grace_seconds=60.0).transition
        == CameraHealthTransition.NONE
    )

    rec2 = tracker.record("cam1", healthy=True, now=_utc(260), offline_grace_seconds=60.0)
    assert rec2.transition == CameraHealthTransition.RECOVERED
    assert rec2.snapshot.status == CameraHealthStatus.ONLINE
    assert rec2.snapshot.offline_since is None


def test_remove_and_counts_and_live_grace_change() -> None:
    tracker = CameraHealthTracker(startup_grace_seconds=0.0)
    tracker.register("cam1", _utc(0))
    tracker.register("cam2", _utc(0))
    tracker.record("cam1", healthy=True, now=_utc(5), offline_grace_seconds=90.0)
    tracker.record("cam2", healthy=False, now=_utc(5), offline_grace_seconds=90.0)
    assert tracker.counts(["cam1", "cam2"]) == (1, 0)

    # Lowering grace from 90s to 30s triggers offline transition on next failure.
    r = tracker.record("cam2", healthy=False, now=_utc(40), offline_grace_seconds=30.0)
    assert r.transition == CameraHealthTransition.WENT_OFFLINE
    assert tracker.counts(["cam1", "cam2"]) == (1, 1)

    tracker.remove("cam2")
    assert tracker.snapshot("cam2").status == CameraHealthStatus.CHECKING
    assert tracker.counts(["cam1"]) == (1, 0)
