"""Periodic maintenance: retention, DB/file reconciliation and leftover cleanup."""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta

from ipcamera.application.ports import (
    Clock,
    MaintainedClipStore,
    Notifier,
    RecordingActivity,
    RecordingFiles,
    StorageJanitor,
)
from ipcamera.domain.models import DiskUsage, NotificationEvent, RecordingClip, StorageSettings

logger = logging.getLogger(__name__)

_LEFTOVER_MAX_AGE = timedelta(hours=1)
_EMERGENCY_FREE_DISK_PCT = 3.0


@dataclass(frozen=True, slots=True)
class MaintenanceReport:
    """Counts of what one maintenance run changed."""

    expired_removed: int = 0
    missing_removed: int = 0
    disk_space_removed: int = 0
    compat_cache_removed: int = 0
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
                self.disk_space_removed,
                self.compat_cache_removed,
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
        retention_days: int = 14,
        max_recordings_gb: float = 20.0,
        *,
        storage_settings_for: Callable[[], StorageSettings] | None = None,
        disk_usage_for: Callable[[], DiskUsage | None] | None = None,
        clear_compat_cache: Callable[[], int] | None = None,
        on_clips_deleted: Callable[[list[str]], None] | None = None,
        notifier: Notifier | None = None,
    ) -> None:
        self._clock = clock
        self._clip_store = clip_store
        self._files = files
        self._janitor = janitor
        self._activity = activity
        self._default_settings = StorageSettings(
            retention_days=retention_days,
            max_recordings_gb=max_recordings_gb,
            min_free_disk_pct=0.0,
            free_disk_buffer_pct=10.0,
        )
        self._storage_settings_for = storage_settings_for
        self._disk_usage_for = disk_usage_for
        self._clear_compat_cache = clear_compat_cache
        self._on_clips_deleted = on_clips_deleted
        self._notifier = notifier
        self._lock = asyncio.Lock()

    def _current_settings(self) -> StorageSettings:
        if self._storage_settings_for is not None:
            return self._storage_settings_for()
        return self._default_settings

    async def run(self, *, notify: bool = True) -> MaintenanceReport:
        """Run all tasks once and log a single summary line."""
        async with self._lock:
            # Snapshot recorder state on the event loop; the file work runs in a thread.
            protected_clip_ids = self._activity.active_clip_ids()
            buffered_camera_ids = self._activity.buffered_camera_ids()
            settings = self._current_settings()
            report, free_pct_after = await asyncio.to_thread(
                self._run_tasks, protected_clip_ids, buffered_camera_ids, settings
            )
            if report.changed_anything or report.unregistered_clips:
                logger.info(
                    "Maintenance: removed %d expired, %d low-disk, and %d missing clip record(s), "
                    "%d compat cache file(s), %d temp file(s), %d pre-roll dir(s), "
                    "%d empty dir(s); %d unregistered clip file(s) left untouched",
                    report.expired_removed,
                    report.disk_space_removed,
                    report.missing_removed,
                    report.compat_cache_removed,
                    report.temp_files_removed,
                    report.preroll_dirs_removed,
                    report.empty_dirs_removed,
                    report.unregistered_clips,
                )
            if notify:
                await self._maybe_notify_cleanup(report, settings, free_pct_after)
            return report

    async def enforce_disk_space(self, *, notify: bool = True) -> MaintenanceReport:
        """Fast check that frees compat cache and oldest clips only when disk drops below floor."""
        if self._disk_usage_for is None:
            return MaintenanceReport()
        settings = self._current_settings()
        async with self._lock:
            protected_clip_ids = self._activity.active_clip_ids()
            cache_removed, clips_removed, free_pct_after = await asyncio.to_thread(
                self._enforce_disk_space_sync, protected_clip_ids, settings
            )
            report = MaintenanceReport(
                disk_space_removed=clips_removed,
                compat_cache_removed=cache_removed,
            )
            if report.changed_anything:
                logger.info(
                    "Disk-space cleanup: removed %d compat cache file(s) and %d oldest clip(s)",
                    report.compat_cache_removed,
                    report.disk_space_removed,
                )
            if notify:
                await self._maybe_notify_cleanup(report, settings, free_pct_after)
            return report

    def _run_tasks(
        self,
        protected_clip_ids: set[str],
        buffered_camera_ids: set[str],
        settings: StorageSettings,
    ) -> tuple[MaintenanceReport, float | None]:
        now = self._clock.now()
        cutoff = now - _LEFTOVER_MAX_AGE
        no_clips: list[RecordingClip] = []
        no_ids: list[str] = []
        clips = _guarded("list clips", lambda: self._clip_store.list_recent(limit=None), no_clips)
        missing = _guarded("reconcile", lambda: self._missing_clip_ids(clips), no_ids)
        expired = _guarded(
            "retention",
            lambda: self._clip_store.expired_clip_ids(
                now,
                settings.retention_days,
                settings.max_recordings_gb,
                protect_manual=settings.protect_manual_recordings,
            ),
            no_ids,
        )
        missing_set = set(missing)
        expired_only = [cid for cid in dict.fromkeys(expired) if cid not in missing_set]
        to_delete = [*missing, *expired_only]
        deleted = (
            _guarded("delete clips", lambda: self._delete_clips(to_delete), 0) if to_delete else 0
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

        no_disk_result: tuple[int, int, float | None] = (0, 0, None)
        compat_removed, disk_removed, free_pct_after = _guarded(
            "disk space",
            lambda: self._enforce_disk_space_sync(protected_clip_ids, settings),
            no_disk_result,
        )
        if disk_removed:
            remaining_clips = _guarded(
                "list clips", lambda: self._clip_store.list_recent(limit=None), no_clips
            )
            known = {c.file_path for c in remaining_clips}
        else:
            known = {c.file_path for c in clips if c.id not in removed_ids}
        unregistered = _guarded(
            "unregistered clips", lambda: self._files.count_unregistered_clips(known), 0
        )

        return (
            MaintenanceReport(
                expired_removed=len(expired_only) if deleted else 0,
                missing_removed=len(missing) if deleted else 0,
                disk_space_removed=disk_removed,
                compat_cache_removed=compat_removed,
                temp_files_removed=temp_files,
                preroll_dirs_removed=preroll_dirs,
                empty_dirs_removed=empty_dirs,
                unregistered_clips=unregistered,
            ),
            free_pct_after,
        )

    def _enforce_disk_space_sync(
        self,
        protected_clip_ids: set[str],
        settings: StorageSettings,
    ) -> tuple[int, int, float | None]:
        if self._disk_usage_for is None:
            return 0, 0, None
        if not self._files.root_available():
            return 0, 0, None
        usage = self._disk_usage_for()
        if usage is None or usage.total_bytes <= 0:
            return 0, 0, None

        emergency = usage.free_pct < _EMERGENCY_FREE_DISK_PCT
        if not emergency and (
            settings.min_free_disk_pct <= 0.0 or usage.free_pct >= settings.min_free_disk_pct
        ):
            return 0, 0, None

        target_free_pct = min(90.0, settings.min_free_disk_pct + settings.free_disk_buffer_pct)
        if emergency:
            target_free_pct = min(90.0, max(target_free_pct, _EMERGENCY_FREE_DISK_PCT + 2.0))
            logger.warning(
                "Emergency low-disk cleanup triggered (%.1f%% free < %.1f%%); "
                "manual-clip protection temporarily overridden.",
                usage.free_pct,
                _EMERGENCY_FREE_DISK_PCT,
            )
        cache_removed = 0
        if self._clear_compat_cache is not None:
            cache_removed = self._clear_compat_cache()
            refreshed = self._disk_usage_for()
            if refreshed is not None:
                usage = refreshed
            if usage.free_pct >= target_free_pct:
                return cache_removed, 0, usage.free_pct

        target_free_bytes = int(usage.total_bytes * (target_free_pct / 100.0))
        bytes_needed = max(0, target_free_bytes - usage.free_bytes)
        if bytes_needed <= 0:
            return cache_removed, 0, usage.free_pct

        victims = self._clip_store.oldest_clip_ids_for_bytes(
            bytes_needed,
            exclude_ids=protected_clip_ids,
            protect_manual=False if emergency else settings.protect_manual_recordings,
        )
        clips_removed = self._delete_clips(victims) if victims else 0
        after = self._disk_usage_for()
        free_pct_after = after.free_pct if after is not None else usage.free_pct
        if after is not None and after.free_pct < settings.min_free_disk_pct:
            logger.warning(
                "Disk free space remains low (%.1f%% < %.1f%%) after removing %d clip(s)",
                after.free_pct,
                settings.min_free_disk_pct,
                clips_removed,
            )
        return cache_removed, clips_removed, free_pct_after

    async def _maybe_notify_cleanup(
        self,
        report: MaintenanceReport,
        settings: StorageSettings,
        free_pct_after: float | None,
    ) -> None:
        total_removed = report.expired_removed + report.disk_space_removed
        if total_removed <= 0 or not settings.notify_on_cleanup or self._notifier is None:
            return
        noun = "opname" if total_removed == 1 else "opnames"
        if report.disk_space_removed > 0 and report.expired_removed > 0:
            detail = (
                f"{report.expired_removed} verlopen, "
                f"{report.disk_space_removed} wegens schijfruimte"
            )
            reason = f"{total_removed} {noun} automatisch verwijderd ({detail})"
        elif report.disk_space_removed > 0:
            reason = f"{report.disk_space_removed} oudste {noun} automatisch verwijderd"
        else:
            reason = f"{report.expired_removed} verlopen {noun} automatisch verwijderd"
        if free_pct_after is not None:
            reason = f"{reason} ({free_pct_after:.1f}% vrij)"
        try:
            await self._notifier.notify(
                NotificationEvent(
                    camera_id="system_storage",
                    camera_name="Opslag",
                    reason=reason,
                    timestamp=self._clock.now(),
                    include_snapshot=False,
                    link_path="/settings?tab=storage",
                )
            )
        except Exception:
            logger.warning("Failed to send storage cleanup notification", exc_info=True)

    def _delete_clips(self, clip_ids: list[str]) -> int:
        deleted = self._clip_store.delete_many(clip_ids)
        if deleted and self._on_clips_deleted is not None:
            self._on_clips_deleted(clip_ids)
        return deleted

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
