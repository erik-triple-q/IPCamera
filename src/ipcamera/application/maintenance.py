"""Periodic maintenance: retention, DB/file reconciliation and leftover cleanup."""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta

from ipcamera.application.ports import (
    Clock,
    MaintainedClipStore,
    RecordingActivity,
    RecordingFiles,
    StorageJanitor,
)
from ipcamera.domain.models import RecordingClip

logger = logging.getLogger(__name__)

_LEFTOVER_MAX_AGE = timedelta(hours=1)


@dataclass(frozen=True, slots=True)
class MaintenanceReport:
    """Counts of what one maintenance run changed."""

    expired_removed: int = 0
    missing_removed: int = 0
    temp_files_removed: int = 0
    preroll_dirs_removed: int = 0
    empty_dirs_removed: int = 0
    unregistered_clips: int = 0

    @property
    def changed_anything(self) -> bool:
        """Return True when the run removed records or files."""
        return any(
            (
                self.expired_removed,
                self.missing_removed,
                self.temp_files_removed,
                self.preroll_dirs_removed,
                self.empty_dirs_removed,
            )
        )


class MaintenanceService:
    """Runs the maintenance tasks in order; a failing task never blocks the others."""

    def __init__(
        self,
        clock: Clock,
        clip_store: MaintainedClipStore,
        files: RecordingFiles,
        janitor: StorageJanitor,
        activity: RecordingActivity,
        retention_days: int,
        max_recordings_gb: float,
    ) -> None:
        self._clock = clock
        self._clip_store = clip_store
        self._files = files
        self._janitor = janitor
        self._activity = activity
        self._retention_days = retention_days
        self._max_recordings_gb = max_recordings_gb

    async def run(self) -> MaintenanceReport:
        """Run all tasks once and log a single summary line."""
        # Snapshot recorder state on the event loop; the file work runs in a thread.
        protected_clip_ids = self._activity.active_clip_ids()
        buffered_camera_ids = self._activity.buffered_camera_ids()
        report = await asyncio.to_thread(self._run_tasks, protected_clip_ids, buffered_camera_ids)
        if report.changed_anything or report.unregistered_clips:
            logger.info(
                "Maintenance: removed %d expired and %d missing clip record(s), "
                "%d temp file(s), %d pre-roll dir(s), %d empty dir(s); "
                "%d unregistered clip file(s) left untouched",
                report.expired_removed,
                report.missing_removed,
                report.temp_files_removed,
                report.preroll_dirs_removed,
                report.empty_dirs_removed,
                report.unregistered_clips,
            )
        return report

    def _run_tasks(
        self,
        protected_clip_ids: set[str],
        buffered_camera_ids: set[str],
    ) -> MaintenanceReport:
        now = self._clock.now()
        cutoff = now - _LEFTOVER_MAX_AGE
        no_clips: list[RecordingClip] = []
        no_ids: list[str] = []
        clips = _guarded("list clips", lambda: self._clip_store.list_recent(limit=None), no_clips)
        missing = _guarded("reconcile", lambda: self._missing_clip_ids(clips), no_ids)
        expired = _guarded(
            "retention",
            lambda: self._clip_store.expired_clip_ids(
                now, self._retention_days, self._max_recordings_gb
            ),
            no_ids,
        )
        missing_set = set(missing)
        expired_only = [cid for cid in dict.fromkeys(expired) if cid not in missing_set]
        to_delete = [*missing, *expired_only]
        deleted = (
            _guarded("delete clips", lambda: self._clip_store.delete_many(to_delete), 0)
            if to_delete
            else 0
        )
        removed_ids = set(to_delete) if deleted else set()

        temp_files = _guarded(
            "temp files",
            lambda: self._janitor.remove_stale_temp_files(cutoff, protected_clip_ids),
            0,
        )
        preroll_dirs = _guarded(
            "pre-roll dirs",
            lambda: self._janitor.remove_stale_preroll_dirs(buffered_camera_ids, cutoff),
            0,
        )
        # After temp cleanup, so directories it emptied are removed in the same run.
        empty_dirs = _guarded("empty dirs", lambda: self._janitor.remove_empty_dirs(cutoff), 0)
        known = {c.file_path for c in clips if c.id not in removed_ids}
        unregistered = _guarded(
            "unregistered clips", lambda: self._files.count_unregistered_clips(known), 0
        )

        return MaintenanceReport(
            expired_removed=len(expired_only) if deleted else 0,
            missing_removed=len(missing) if deleted else 0,
            temp_files_removed=temp_files,
            preroll_dirs_removed=preroll_dirs,
            empty_dirs_removed=empty_dirs,
            unregistered_clips=unregistered,
        )

    def _missing_clip_ids(self, clips: list[RecordingClip]) -> list[str]:
        # An unmounted disk would make every clip look missing; never purge in that case.
        if not self._files.root_available():
            logger.warning("Recordings root unavailable; skipping clip reconciliation")
            return []
        return [c.id for c in clips if not self._files.exists(c.file_path)]


def _guarded[T](task: str, action: Callable[[], T], fallback: T) -> T:
    try:
        return action()
    except Exception:
        logger.exception("Maintenance task '%s' failed", task)
        return fallback
