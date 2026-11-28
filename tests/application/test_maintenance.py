"""Tests for the periodic maintenance service (retention, reconciliation, cleanup)."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from ipcamera.application.maintenance import MaintenanceService
from ipcamera.domain.models import RecordingClip

_NOW = datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC)


class FakeClock:
    def now(self) -> datetime:
        return _NOW


class FakeClipStore:
    def __init__(self, clips: list[RecordingClip], expired: list[str] | None = None) -> None:
        self.clips = clips
        self.expired = expired or []
        self.delete_calls: list[list[str]] = []

    def list_recent(
        self, camera_id: str | None = None, limit: int | None = 50
    ) -> list[RecordingClip]:
        return list(self.clips)

    def expired_clip_ids(
        self, now: datetime, retention_days: int, max_recordings_gb: float
    ) -> list[str]:
        return list(self.expired)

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
