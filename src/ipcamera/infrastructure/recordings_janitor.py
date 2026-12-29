"""Filesystem cleanup of leftover recording and pre-roll files."""

import re
import shutil
from datetime import datetime
from pathlib import Path

from ipcamera.domain.models import DiskUsage

# Hidden working files of a recording: ".<clip_id>_main.mp4", ".<clip_id>_part_0001.mp4"
# and ".<clip_id>_parts/". clip_id is "<YYYYmmdd>_<HHMMSS>_<reason>_<8 hex>".
_TEMP_NAME_RE = re.compile(
    r"^\.(?P<clip_id>\d{8}_\d{6}_.+_[0-9a-f]{8})_(?:main\.mp4|part_\d+\.mp4|parts)$"
)


class RecordingsJanitor:
    """Inspects and cleans the recordings tree and the pre-roll buffer directory."""

    def __init__(self, recordings_dir: Path, preroll_dir: Path) -> None:
        self._recordings_dir = recordings_dir
        self._preroll_dir = preroll_dir

    def root_available(self) -> bool:
        """Return True when the recordings root exists (e.g. the disk is mounted)."""
        return self._recordings_dir.is_dir()

    def disk_usage(self) -> DiskUsage | None:
        """Return total and free bytes on the recordings volume, or None when unmounted."""
        if not self.root_available():
            return None
        usage = shutil.disk_usage(self._recordings_dir)
        return DiskUsage(total_bytes=usage.total, free_bytes=usage.free)

    def exists(self, path: Path) -> bool:
        """Return True when a clip file is present on disk."""
        return path.is_file()

    def count_unregistered_clips(self, known: set[Path]) -> int:
        """Count finished clip files that no database record points to."""
        known_resolved = {p.resolve() for p in known}
        return sum(
            1
            for cam_dir in self._camera_dirs()
            for path in cam_dir.glob("*.mp4")
            if not path.name.startswith(".") and path.resolve() not in known_resolved
        )

    def remove_stale_temp_files(self, cutoff: datetime, protected_clip_ids: set[str]) -> int:
        """Remove working files of unfinished recordings untouched since ``cutoff``."""
        removed = 0
        for cam_dir in self._camera_dirs():
            for entry in cam_dir.iterdir():
                match = _TEMP_NAME_RE.match(entry.name)
                if match is None or match.group("clip_id") in protected_clip_ids:
                    continue
                if entry.stat().st_mtime >= cutoff.timestamp():
                    continue
                if entry.is_dir():
                    shutil.rmtree(entry, ignore_errors=True)
                else:
                    entry.unlink(missing_ok=True)
                removed += 1
        return removed

    def remove_stale_preroll_dirs(self, active_camera_ids: set[str], cutoff: datetime) -> int:
        """Remove pre-roll directories without a running buffer, untouched since ``cutoff``."""
        if not self._preroll_dir.is_dir():
            return 0
        removed = 0
        for entry in self._preroll_dir.iterdir():
            # A buffer creates its directory before it is registered as running.
            if (
                entry.is_dir()
                and entry.name not in active_camera_ids
                and entry.stat().st_mtime < cutoff.timestamp()
            ):
                shutil.rmtree(entry, ignore_errors=True)
                removed += 1
        return removed

    def purge_orphan_preroll_dirs(self, active_camera_ids: set[str]) -> int:
        """Remove all preroll subdirectories (including crashed .parts_* dirs) not active."""
        if not self._preroll_dir.is_dir():
            return 0
        removed = 0
        for entry in self._preroll_dir.iterdir():
            if entry.is_dir() and entry.name not in active_camera_ids:
                shutil.rmtree(entry, ignore_errors=True)
                removed += 1
        return removed

    def remove_empty_dirs(self, cutoff: datetime) -> int:
        """Remove empty camera directories untouched since ``cutoff``."""
        removed = 0
        for cam_dir in self._camera_dirs():
            # The age check avoids racing a recorder that just created the directory.
            if any(cam_dir.iterdir()) or cam_dir.stat().st_mtime >= cutoff.timestamp():
                continue
            cam_dir.rmdir()
            removed += 1
        return removed

    def _camera_dirs(self) -> list[Path]:
        if not self._recordings_dir.is_dir():
            return []
        return [
            entry
            for entry in self._recordings_dir.iterdir()
            if entry.is_dir() and not entry.name.startswith(".")
        ]
