"""Tests for the periodic maintenance service (retention, reconciliation, cleanup)."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from ipcamera.application.maintenance import MaintenanceService
from ipcamera.domain.models import DiskUsage, NotificationEvent, RecordingClip, StorageSettings

_NOW = datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC)


class FakeClock:
    def now(self) -> datetime:
        return _NOW


class FakeClipStore:
    def __init__(
        self,
        clips: list[RecordingClip],
        expired: list[str] | None = None,
        sizes: dict[str, int] | None = None,
    ) -> None:
        self.clips = clips
        self.expired = expired or []
        self.sizes = sizes or {}
        self.delete_calls: list[list[str]] = []

    def list_recent(
        self, camera_id: str | None = None, limit: int | None = 50
    ) -> list[RecordingClip]:
        return list(self.clips)

    def expired_clip_ids(
        self,
        now: datetime,
        retention_days: int,
        max_recordings_gb: float,
        *,
        protect_manual: bool = False,
    ) -> list[str]:
        self.last_protect_manual_expired = protect_manual
        return list(self.expired)

    def oldest_clip_ids_for_bytes(
        self,
        bytes_to_free: int,
        *,
        exclude_ids: set[str] | None = None,
        protect_manual: bool = False,
    ) -> list[str]:
        self.last_protect_manual_disk = protect_manual
        if bytes_to_free <= 0:
            return []
        excluded = exclude_ids or set()
        ordered = sorted(self.clips, key=lambda c: c.started_at)
        selected: list[str] = []
        freed = 0
        for clip in ordered:
            if clip.id in excluded:
                continue
            if protect_manual and clip.trigger_reason == "manual":
                continue
            selected.append(clip.id)
            freed += self.sizes.get(clip.id, 100)
            if freed >= bytes_to_free:
                break
        return selected

    def delete_many(self, clip_ids: list[str]) -> int:
        self.delete_calls.append(list(clip_ids))
        self.clips = [c for c in self.clips if c.id not in clip_ids]
        return len(clip_ids)


class FakeFiles:
    def __init__(self, existing: set[Path], root_available: bool = True) -> None:
        self.existing = existing
        self.available = root_available
        self.known_for_unregistered: set[Path] | None = None

    def root_available(self) -> bool:
        return self.available

    def exists(self, path: Path) -> bool:
        return path in self.existing

    def count_unregistered_clips(self, known: set[Path]) -> int:
        self.known_for_unregistered = known
        return 0


class FakeJanitor:
    def __init__(self, fail_temp: bool = False) -> None:
        self.fail_temp = fail_temp
        self.temp_args: tuple[datetime, set[str]] | None = None
        self.preroll_args: tuple[set[str], datetime] | None = None
        self.empty_cutoff: datetime | None = None

    def remove_stale_temp_files(self, cutoff: datetime, protected_clip_ids: set[str]) -> int:
        if self.fail_temp:
            raise OSError("disk error")
        self.temp_args = (cutoff, protected_clip_ids)
        return 2

    def remove_stale_preroll_dirs(self, active_camera_ids: set[str], cutoff: datetime) -> int:
        self.preroll_args = (active_camera_ids, cutoff)
        return 1

    def remove_empty_dirs(self, cutoff: datetime) -> int:
        self.empty_cutoff = cutoff
        return 3


class FakeActivity:
    def active_clip_ids(self) -> set[str]:
        return {"rec-live"}

    def buffered_camera_ids(self) -> set[str]:
        return {"cam1"}


def _clip(clip_id: str) -> RecordingClip:
    return RecordingClip(
        id=clip_id,
        camera_id="cam1",
        started_at=_NOW - timedelta(hours=1),
        duration_seconds=10.0,
        peak_dbfs=-20.0,
        file_path=Path(f"recordings/cam1/{clip_id}.mp4"),
    )


def _service(
    store: FakeClipStore,
    files: FakeFiles,
    janitor: FakeJanitor | None = None,
) -> MaintenanceService:
    return MaintenanceService(
        clock=FakeClock(),
        clip_store=store,
        files=files,
        janitor=janitor or FakeJanitor(),
        activity=FakeActivity(),
        retention_days=14,
        max_recordings_gb=20.0,
    )


async def test_run_removes_records_whose_file_is_missing() -> None:
    store = FakeClipStore([_clip("kept"), _clip("gone")])
    files = FakeFiles(existing={Path("recordings/cam1/kept.mp4")})

    report = await _service(store, files).run()

    assert [c.id for c in store.clips] == ["kept"]
    assert report.missing_removed == 1


async def test_run_skips_reconciliation_when_recordings_root_is_unavailable() -> None:
    store = FakeClipStore([_clip("a"), _clip("b")])
    files = FakeFiles(existing=set(), root_available=False)

    report = await _service(store, files).run()

    assert store.delete_calls == []
    assert report.missing_removed == 0


async def test_run_deletes_expired_and_missing_clips_in_one_batch() -> None:
    store = FakeClipStore([_clip("old"), _clip("gone"), _clip("kept")], expired=["old", "gone"])
    files = FakeFiles(existing={Path("recordings/cam1/old.mp4"), Path("recordings/cam1/kept.mp4")})

    report = await _service(store, files).run()

    assert len(store.delete_calls) == 1
    assert sorted(store.delete_calls[0]) == ["gone", "old"]
    assert report.missing_removed == 1
    assert report.expired_removed == 1


async def test_run_protects_active_recordings_and_uses_one_hour_cutoff() -> None:
    janitor = FakeJanitor()
    store = FakeClipStore([])

    await _service(store, FakeFiles(existing=set()), janitor).run()

    assert janitor.temp_args == (_NOW - timedelta(hours=1), {"rec-live"})
    assert janitor.preroll_args == ({"cam1"}, _NOW - timedelta(hours=1))
    assert janitor.empty_cutoff == _NOW - timedelta(hours=1)


async def test_run_continues_remaining_tasks_when_one_task_fails() -> None:
    janitor = FakeJanitor(fail_temp=True)
    store = FakeClipStore([_clip("gone")])

    report = await _service(store, FakeFiles(existing=set()), janitor).run()

    assert report.missing_removed == 1
    assert report.temp_files_removed == 0
    assert report.preroll_dirs_removed == 1
    assert report.empty_dirs_removed == 3


async def test_run_counts_unregistered_clips_against_remaining_records() -> None:
    store = FakeClipStore([_clip("kept"), _clip("gone")])
    files = FakeFiles(existing={Path("recordings/cam1/kept.mp4")})

    await _service(store, files).run()

    assert files.known_for_unregistered == {Path("recordings/cam1/kept.mp4")}


def _dated_clip(clip_id: str, age_hours: int) -> RecordingClip:
    return RecordingClip(
        id=clip_id,
        camera_id="cam1",
        started_at=_NOW - timedelta(hours=age_hours),
        duration_seconds=30.0,
        peak_dbfs=-20.0,
        file_path=Path(f"recordings/cam1/{clip_id}.mp4"),
    )


async def test_enforce_disk_space_does_nothing_when_above_threshold() -> None:
    store = FakeClipStore([_dated_clip("c1", 3), _dated_clip("c2", 1)])
    cleared = 0

    def clear_cache() -> int:
        nonlocal cleared
        cleared += 1
        return 2

    service = MaintenanceService(
        clock=FakeClock(),
        clip_store=store,
        files=FakeFiles(existing=set()),
        janitor=FakeJanitor(),
        activity=FakeActivity(),
        storage_settings_for=lambda: StorageSettings(
            min_free_disk_pct=15.0, free_disk_buffer_pct=10.0
        ),
        disk_usage_for=lambda: DiskUsage(total_bytes=1000, free_bytes=200),
        clear_compat_cache=clear_cache,
    )

    report = await service.enforce_disk_space()

    assert cleared == 0
    assert store.delete_calls == []
    assert report.disk_space_removed == 0
    assert report.compat_cache_removed == 0


async def test_enforce_disk_space_clears_compat_cache_first_and_stops_if_target_reached() -> None:
    store = FakeClipStore([_dated_clip("c1", 3), _dated_clip("c2", 1)])
    # Before cache clear: 10% free (< 15%). After cache clear: 26% free (>= 25% target).
    usages = iter([DiskUsage(1000, 100), DiskUsage(1000, 260)])

    service = MaintenanceService(
        clock=FakeClock(),
        clip_store=store,
        files=FakeFiles(existing=set()),
        janitor=FakeJanitor(),
        activity=FakeActivity(),
        storage_settings_for=lambda: StorageSettings(
            min_free_disk_pct=15.0, free_disk_buffer_pct=10.0
        ),
        disk_usage_for=lambda: next(usages),
        clear_compat_cache=lambda: 3,
    )

    report = await service.enforce_disk_space()

    assert report.compat_cache_removed == 3
    assert report.disk_space_removed == 0
    assert store.delete_calls == []


async def test_enforce_disk_space_deletes_oldest_clips_until_target_with_hysteresis() -> None:
    clips = [
        _dated_clip("oldest", 5),
        _dated_clip("second", 4),
        _dated_clip("third", 3),
        _dated_clip("newest", 1),
    ]
    # Total 1000 bytes, 100 free (10% < 15%). Target 25% = 250 free -> need 150 bytes freed.
    # Each clip is 100 bytes -> deletes "oldest" + "second" (200 bytes >= 150).
    store = FakeClipStore(clips, sizes={c.id: 100 for c in clips})
    evicted: list[str] = []
    usages = iter([DiskUsage(1000, 100), DiskUsage(1000, 100), DiskUsage(1000, 300)])

    service = MaintenanceService(
        clock=FakeClock(),
        clip_store=store,
        files=FakeFiles(existing={c.file_path for c in clips}),
        janitor=FakeJanitor(),
        activity=FakeActivity(),
        storage_settings_for=lambda: StorageSettings(
            min_free_disk_pct=15.0, free_disk_buffer_pct=10.0
        ),
        disk_usage_for=lambda: next(usages),
        clear_compat_cache=lambda: 0,
        on_clips_deleted=evicted.extend,
    )

    report = await service.enforce_disk_space()

    assert report.disk_space_removed == 2
    assert store.delete_calls == [["oldest", "second"]]
    assert evicted == ["oldest", "second"]
    assert [c.id for c in store.clips] == ["third", "newest"]


async def test_enforce_disk_space_protects_active_clips_and_skips_when_disabled() -> None:
    clips = [_dated_clip("rec-live", 10), _dated_clip("normal", 5)]
    store = FakeClipStore(clips, sizes={"rec-live": 500, "normal": 500})
    usages = iter([DiskUsage(1000, 50), DiskUsage(1000, 50), DiskUsage(1000, 550)])

    service = MaintenanceService(
        clock=FakeClock(),
        clip_store=store,
        files=FakeFiles(existing={c.file_path for c in clips}),
        janitor=FakeJanitor(),
        activity=FakeActivity(),
        storage_settings_for=lambda: StorageSettings(
            min_free_disk_pct=15.0, free_disk_buffer_pct=10.0
        ),
        disk_usage_for=lambda: next(usages),
    )

    report = await service.enforce_disk_space()

    assert report.disk_space_removed == 1
    assert store.delete_calls == [["normal"]]

    # When min_free_disk_pct == 0 and free space is above the 3% emergency floor, nothing is deleted
    store2 = FakeClipStore([_dated_clip("c1", 5)])
    disabled = MaintenanceService(
        clock=FakeClock(),
        clip_store=store2,
        files=FakeFiles(existing=set()),
        janitor=FakeJanitor(),
        activity=FakeActivity(),
        storage_settings_for=lambda: StorageSettings(
            min_free_disk_pct=0.0, free_disk_buffer_pct=10.0
        ),
        disk_usage_for=lambda: DiskUsage(1000, 100),
    )
    assert (await disabled.enforce_disk_space()).disk_space_removed == 0
    assert store2.delete_calls == []


class FakeNotifier:
    def __init__(self) -> None:
        self.events: list[NotificationEvent] = []

    async def notify(self, event: NotificationEvent) -> None:
        self.events.append(event)


async def test_enforce_disk_space_sends_notification_when_clips_removed() -> None:
    clips = [_dated_clip("oldest", 5), _dated_clip("newest", 1)]
    store = FakeClipStore(clips, sizes={"oldest": 200, "newest": 200})
    notifier = FakeNotifier()
    usages = iter([DiskUsage(1000, 100), DiskUsage(1000, 300)])

    service = MaintenanceService(
        clock=FakeClock(),
        clip_store=store,
        files=FakeFiles(existing={c.file_path for c in clips}),
        janitor=FakeJanitor(),
        activity=FakeActivity(),
        storage_settings_for=lambda: StorageSettings(
            min_free_disk_pct=15.0, free_disk_buffer_pct=10.0, notify_on_cleanup=True
        ),
        disk_usage_for=lambda: next(usages),
        notifier=notifier,
    )

    report = await service.enforce_disk_space()

    assert report.disk_space_removed == 1
    assert len(notifier.events) == 1
    ev = notifier.events[0]
    assert ev.camera_id == "system_storage"
    assert ev.include_snapshot is False
    assert ev.link_path == "/settings?tab=storage"
    assert "1" in ev.reason
    assert "30.0%" in ev.reason


async def test_run_respects_notify_flag_and_notify_on_cleanup_setting() -> None:
    store = FakeClipStore([_dated_clip("old", 400)], expired=["old"])
    notifier = FakeNotifier()

    service = MaintenanceService(
        clock=FakeClock(),
        clip_store=store,
        files=FakeFiles(existing={Path("recordings/cam1/old.mp4")}),
        janitor=FakeJanitor(),
        activity=FakeActivity(),
        storage_settings_for=lambda: StorageSettings(
            retention_days=14, min_free_disk_pct=0.0, notify_on_cleanup=True
        ),
        notifier=notifier,
    )

    # Manual trigger (notify=False) suppresses push notification
    await service.run(notify=False)
    assert notifier.events == []

    # Automatic run notifies when clips are removed
    store2 = FakeClipStore([_dated_clip("old2", 400)], expired=["old2"])
    service2 = MaintenanceService(
        clock=FakeClock(),
        clip_store=store2,
        files=FakeFiles(existing={Path("recordings/cam1/old2.mp4")}),
        janitor=FakeJanitor(),
        activity=FakeActivity(),
        storage_settings_for=lambda: StorageSettings(
            retention_days=14, min_free_disk_pct=0.0, notify_on_cleanup=True
        ),
        notifier=notifier,
    )
    await service2.run()
    assert len(notifier.events) == 1
    assert "1" in notifier.events[0].reason

    # Setting notify_on_cleanup=False suppresses automatic cleanup notifications
    store3 = FakeClipStore([_dated_clip("old3", 400)], expired=["old3"])
    service3 = MaintenanceService(
        clock=FakeClock(),
        clip_store=store3,
        files=FakeFiles(existing={Path("recordings/cam1/old3.mp4")}),
        janitor=FakeJanitor(),
        activity=FakeActivity(),
        storage_settings_for=lambda: StorageSettings(
            retention_days=14, min_free_disk_pct=0.0, notify_on_cleanup=False
        ),
        notifier=notifier,
    )
    await service3.run()
    assert len(notifier.events) == 1


async def test_protect_manual_recordings_skips_manual_clips_during_cleanup() -> None:
    manual = RecordingClip(
        id="manual1",
        camera_id="cam1",
        started_at=_NOW - timedelta(hours=10),
        duration_seconds=30.0,
        peak_dbfs=-20.0,
        file_path=Path("recordings/cam1/manual1.mp4"),
        trigger_reason="manual",
    )
    auto = _dated_clip("auto1", 5)
    store = FakeClipStore([manual, auto], sizes={"manual1": 200, "auto1": 200})
    usages = iter([DiskUsage(1000, 100), DiskUsage(1000, 300)])

    service = MaintenanceService(
        clock=FakeClock(),
        clip_store=store,
        files=FakeFiles(existing={manual.file_path, auto.file_path}),
        janitor=FakeJanitor(),
        activity=FakeActivity(),
        storage_settings_for=lambda: StorageSettings(
            min_free_disk_pct=15.0,
            free_disk_buffer_pct=10.0,
            protect_manual_recordings=True,
        ),
        disk_usage_for=lambda: next(usages),
    )

    report = await service.run(notify=False)

    assert store.last_protect_manual_expired is True
    assert store.last_protect_manual_disk is True
    assert report.disk_space_removed == 1
    assert store.delete_calls == [["auto1"]]
    assert [c.id for c in store.clips] == ["manual1"]


async def test_emergency_disk_floor_removes_manual_clips_even_when_protected() -> None:
    old_manual = RecordingClip(
        id="manual-old",
        camera_id="cam1",
        started_at=_NOW - timedelta(hours=2),
        duration_seconds=30.0,
        peak_dbfs=-20.0,
        file_path=Path("recordings/cam1/manual-old.mp4"),
        trigger_reason="manual",
    )
    active_clip = RecordingClip(
        id="rec-live",
        camera_id="cam1",
        started_at=_NOW - timedelta(minutes=1),
        duration_seconds=10.0,
        peak_dbfs=-20.0,
        file_path=Path("recordings/cam1/rec-live.mp4"),
        trigger_reason="manual",
    )
    store = FakeClipStore(
        clips=[old_manual, active_clip],
        sizes={"manual-old": 4_000_000_000, "rec-live": 1_000_000_000},
    )
    service = MaintenanceService(
        clock=FakeClock(),
        clip_store=store,
        files=FakeFiles(existing={old_manual.file_path, active_clip.file_path}),
        janitor=FakeJanitor(),
        activity=FakeActivity(),
        storage_settings_for=lambda: StorageSettings(
            min_free_disk_pct=0.0,
            protect_manual_recordings=True,
        ),
        disk_usage_for=lambda: DiskUsage(total_bytes=100_000_000_000, free_bytes=2_000_000_000),
    )

    report = await service.enforce_disk_space(notify=False)
    assert report.disk_space_removed == 1
    assert store.last_protect_manual_disk is False
    assert [c.id for c in store.clips] == ["rec-live"]
