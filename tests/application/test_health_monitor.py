"""Unit tests for passive-first CameraHealthMonitorService."""

import asyncio
from datetime import UTC, datetime, timedelta

from ipcamera.application.health_monitor import (
    CameraHealthEvent,
    CameraHealthMonitorService,
)
from ipcamera.domain.health import CameraHealthStatus
from ipcamera.domain.models import Camera, NotificationEvent, NotificationSettings


class _FakeClock:
    def __init__(self, start: datetime) -> None:
        self.current = start

    def now(self) -> datetime:
        return self.current

    def advance(self, seconds: float) -> None:
        self.current += timedelta(seconds=seconds)


class _FakeBufferLiveness:
    def __init__(self, fresh: bool = False) -> None:
        self.fresh = fresh
        self.calls: list[str] = []

    def is_buffer_fresh(self, camera_id: str, max_age_seconds: float = 30.0) -> bool:
        self.calls.append(camera_id)
        return self.fresh


class _FakeSnapshotSource:
    def __init__(self, jpeg: bytes | None = None) -> None:
        self.jpeg = jpeg
        self.calls: list[str] = []

    async def fetch_snapshot(self, stream_name: str) -> bytes | None:
        self.calls.append(stream_name)
        return self.jpeg


class _FakeNotifier:
    def __init__(self) -> None:
        self.events: list[NotificationEvent] = []

    async def notify(self, event: NotificationEvent) -> None:
        self.events.append(event)


def _camera(
    *,
    sub_url: str | None = "rtsp://192.0.2.10/sub",
    notifications_enabled: bool = True,
) -> Camera:
    return Camera(
        id="cam1",
        name="Voordeur",
        vendor="generic",
        model="Dome",
        rtsp_url="rtsp://192.0.2.10/main",
        sub_rtsp_url=sub_url,
        enabled=True,
        notifications_enabled=notifications_enabled,
    )


async def test_passive_buffer_fresh_skips_snapshot_fallback() -> None:
    clock = _FakeClock(datetime(2026, 12, 30, 10, 0, 0, tzinfo=UTC))
    liveness = _FakeBufferLiveness(fresh=True)
    snapshots = _FakeSnapshotSource(jpeg=None)
    events: list[CameraHealthEvent] = []
    svc = CameraHealthMonitorService(
        clock=clock,
        buffer_liveness=liveness,
        snapshot_source=snapshots,
        load_notification_settings=lambda: NotificationSettings(enabled=True),
        on_status=events.append,
    )
    cam = _camera()
    svc.update_camera(cam)

    await svc.check_camera(cam)
    assert liveness.calls == ["cam1"]
    assert snapshots.calls == []
    assert len(events) == 1
    assert events[0].status == CameraHealthStatus.ONLINE

    # Second identical healthy check emits no duplicate WebSocket event.
    clock.advance(30)
    await svc.check_camera(cam)
    assert len(events) == 1


async def test_offline_and_recovery_notifications_respect_settings_and_hysteresis() -> None:
    clock = _FakeClock(datetime(2026, 12, 30, 10, 0, 0, tzinfo=UTC))
    liveness = _FakeBufferLiveness(fresh=False)
    snapshots = _FakeSnapshotSource(jpeg=None)
    notifier = _FakeNotifier()
    events: list[CameraHealthEvent] = []
    settings = NotificationSettings(
        enabled=True,
        notify_on_camera_offline=True,
        camera_offline_grace_seconds=90,
    )
    svc = CameraHealthMonitorService(
        clock=clock,
        buffer_liveness=liveness,
        snapshot_source=snapshots,
        load_notification_settings=lambda: settings,
        notifier=notifier,
        on_status=events.append,
    )
    cam = _camera()
    svc.update_camera(cam)

    # First check establishes online baseline.
    liveness.fresh = True
    await svc.check_camera(cam)
    assert svc.snapshot("cam1").status == CameraHealthStatus.ONLINE

    # Failures fall back to substream snapshot and transition offline after 90s grace.
    liveness.fresh = False
    clock.advance(30)
    await svc.check_camera(cam)
    assert snapshots.calls == ["cam1_sub"]
    clock.advance(90)
    await svc.check_camera(cam)
    await asyncio.sleep(0)

    assert svc.snapshot("cam1").status == CameraHealthStatus.OFFLINE
    assert len(notifier.events) == 1
    off_ev = notifier.events[0]
    assert off_ev.reason == "camera_offline"
    assert off_ev.include_snapshot is False
    assert off_ev.link_path == "/info"
    assert off_ev.cooldown_key == "health:offline:cam1"

    # Two consecutive healthy snapshot checks trigger recovery.
    snapshots.jpeg = b"\xff\xd8jpeg"
    clock.advance(30)
    await svc.check_camera(cam)
    assert svc.snapshot("cam1").status == CameraHealthStatus.OFFLINE
    clock.advance(30)
    await svc.check_camera(cam)
    await asyncio.sleep(0)

    assert svc.snapshot("cam1").status == CameraHealthStatus.ONLINE
    assert len(notifier.events) == 2
    rec_ev = notifier.events[1]
    assert rec_ev.reason == "camera_recovered"
    assert rec_ev.include_snapshot is False
    assert rec_ev.link_path is None
    assert rec_ev.cooldown_key == "health:recovered:cam1"
    await svc.stop_all()


async def test_health_notifications_suppressed_when_disabled_and_removed_on_stop() -> None:
    clock = _FakeClock(datetime(2026, 12, 30, 10, 0, 0, tzinfo=UTC))
    liveness = _FakeBufferLiveness(fresh=False)
    snapshots = _FakeSnapshotSource(jpeg=None)
    notifier = _FakeNotifier()
    settings = NotificationSettings(
        enabled=True,
        notify_on_camera_offline=False,
        camera_offline_grace_seconds=30,
    )
    svc = CameraHealthMonitorService(
        clock=clock,
        buffer_liveness=liveness,
        snapshot_source=snapshots,
        load_notification_settings=lambda: settings,
        notifier=notifier,
    )
    cam = _camera()
    svc.update_camera(cam)
    await svc.check_camera(cam)
    clock.advance(120)
    await svc.check_camera(cam)
    await asyncio.sleep(0)
    assert svc.snapshot("cam1").status == CameraHealthStatus.OFFLINE
    assert notifier.events == []

    await svc.stop_camera("cam1")
    assert svc.snapshot("cam1").status == CameraHealthStatus.CHECKING
