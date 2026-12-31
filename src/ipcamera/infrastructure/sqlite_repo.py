"""SQLite persistence for recording clips and trigger configuration overrides."""

import contextlib
import json
import os
import sqlite3
import stat
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from pathlib import Path

from ipcamera.domain.models import (
    AudioTriggerConfig,
    Camera,
    NotificationSettings,
    RecordingAudioSettings,
    RecordingClip,
    StorageSettings,
)


def _tighten_file_mode(path: Path) -> None:
    """Tighten an existing regular file to 0o600 without following symlinks."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return
    try:
        with contextlib.suppress(OSError):
            if stat.S_ISREG(os.fstat(fd).st_mode):
                os.fchmod(fd, 0o600)
    finally:
        os.close(fd)


def _parse_session_epoch(raw: object) -> int:
    """Parse a persisted session_epoch strictly as a non-negative integer."""
    if isinstance(raw, bool):
        raise ValueError(f"Corrupt session_epoch value: {raw!r}")
    if isinstance(raw, int):
        value = raw
    elif isinstance(raw, str) and raw.isascii() and raw.isdigit():
        value = int(raw)
    else:
        raise ValueError(f"Corrupt session_epoch value: {raw!r}")
    if value < 0:
        raise ValueError(f"Corrupt session_epoch value: {raw!r}")
    return value


class SqliteStorage:
    """Lightweight SQLite store for clips and per-camera trigger overrides."""

    def __init__(
        self,
        db_path: Path,
        on_clips_changed: Callable[[str | None], None] | None = None,
        on_clip_saved: Callable[[RecordingClip], None] | None = None,
    ) -> None:
        self._db_path = db_path
        self._on_clips_changed = on_clips_changed
        self._on_clip_saved = on_clip_saved
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextlib.contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with contextlib.closing(sqlite3.connect(self._db_path, timeout=10.0)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout=10000;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA temp_store=MEMORY;")
            with conn:
                yield conn

    def ping(self) -> bool:
        """Return True when SQLite responds to a lightweight read probe."""
        try:
            with self._connect() as conn:
                conn.execute("SELECT 1").fetchone()
            return True
        except sqlite3.Error:
            return False

    def _init_schema(self) -> None:
        create_flags = os.O_CREAT | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
        with contextlib.suppress(OSError):
            fd = os.open(self._db_path, create_flags, 0o600)
            os.close(fd)
        _tighten_file_mode(self._db_path)
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS clips (
                    id TEXT PRIMARY KEY,
                    camera_id TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    duration_seconds REAL NOT NULL,
                    peak_dbfs REAL NOT NULL,
                    file_path TEXT NOT NULL,
                    trigger_reason TEXT NOT NULL,
                    file_size_bytes INTEGER NOT NULL DEFAULT 0,
                    video_codec TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_clips_started_at
                    ON clips (started_at DESC);
                CREATE INDEX IF NOT EXISTS idx_clips_camera_started
                    ON clips (camera_id, started_at DESC);
                CREATE TABLE IF NOT EXISTS trigger_configs (
                    camera_id TEXT PRIMARY KEY,
                    config_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS camera_configs (
                    camera_id TEXT PRIMARY KEY,
                    config_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS app_settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL
                );
                """
            )
            cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(clips)").fetchall()}
            if "file_size_bytes" not in cols:
                conn.execute(
                    "ALTER TABLE clips ADD COLUMN file_size_bytes INTEGER NOT NULL DEFAULT 0"
                )
            if "video_codec" not in cols:
                conn.execute("ALTER TABLE clips ADD COLUMN video_codec TEXT")
            zero_rows = conn.execute(
                "SELECT id, file_path FROM clips WHERE file_size_bytes = 0"
            ).fetchall()
            for row in zero_rows:
                size = self._file_size(Path(str(row["file_path"])))
                if size > 0:
                    conn.execute(
                        "UPDATE clips SET file_size_bytes = ? WHERE id = ?",
                        (size, str(row["id"])),
                    )
        for path in (
            self._db_path,
            Path(f"{self._db_path}-wal"),
            Path(f"{self._db_path}-shm"),
        ):
            _tighten_file_mode(path)

    def save(self, clip: RecordingClip) -> None:
        """Persist a completed recording clip."""
        file_size_bytes = self._file_size(clip.file_path)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO clips
                (
                    id, camera_id, started_at, duration_seconds, peak_dbfs,
                    file_path, trigger_reason, file_size_bytes, video_codec
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    clip.id,
                    clip.camera_id,
                    clip.started_at.isoformat(),
                    clip.duration_seconds,
                    clip.peak_dbfs,
                    str(clip.file_path),
                    clip.trigger_reason,
                    file_size_bytes,
                    clip.video_codec,
                ),
            )
        if self._on_clip_saved is not None:
            self._on_clip_saved(clip)
        if self._on_clips_changed is not None:
            self._on_clips_changed(clip.camera_id)

    def list_recent(
        self,
        camera_id: str | None = None,
        limit: int | None = 50,
    ) -> list[RecordingClip]:
        """Return recent clips ordered newest first (all clips when limit is None)."""
        with self._connect() as conn:
            if camera_id is not None and limit is not None:
                rows = conn.execute(
                    """
                    SELECT * FROM clips
                    WHERE camera_id = ?
                    ORDER BY started_at DESC
                    LIMIT ?
                    """,
                    (camera_id, limit),
                ).fetchall()
            elif camera_id is not None:
                rows = conn.execute(
                    """
                    SELECT * FROM clips
                    WHERE camera_id = ?
                    ORDER BY started_at DESC
                    """,
                    (camera_id,),
                ).fetchall()
            elif limit is not None:
                rows = conn.execute(
                    "SELECT * FROM clips ORDER BY started_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM clips ORDER BY started_at DESC",
                ).fetchall()
        return [self._row_to_clip(row) for row in rows]

    def get(self, clip_id: str) -> RecordingClip | None:
        """Return a clip by ID, or None if not found."""
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM clips WHERE id = ?", (clip_id,)).fetchone()
        return self._row_to_clip(row) if row is not None else None

    def set_video_codec(self, clip_id: str, video_codec: str) -> None:
        """Persist the probed video codec for an existing clip."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE clips SET video_codec = ? WHERE id = ?",
                (video_codec.lower(), clip_id),
            )

    def delete(self, clip_id: str) -> RecordingClip | None:
        """Delete a clip record by ID and return it, or None if not found."""
        clip = self.get(clip_id)
        if clip is None:
            return None
        with self._connect() as conn:
            conn.execute("DELETE FROM clips WHERE id = ?", (clip_id,))
        clip.file_path.unlink(missing_ok=True)
        if self._on_clips_changed is not None:
            self._on_clips_changed(clip.camera_id)
        return clip

    def expired_clip_ids(
        self,
        now: datetime,
        retention_days: int,
        max_recordings_gb: float,
        *,
        protect_manual: bool = False,
    ) -> list[str]:
        """Return IDs of clips past retention_days or, oldest first, over max_recordings_gb."""
        expired: list[str] = []
        if retention_days > 0:
            cutoff = (now - timedelta(days=retention_days)).isoformat()
            query = (
                "SELECT id FROM clips WHERE started_at < ? AND trigger_reason != 'manual' "
                "ORDER BY started_at ASC"
                if protect_manual
                else "SELECT id FROM clips WHERE started_at < ? ORDER BY started_at ASC"
            )
            with self._connect() as conn:
                rows = conn.execute(query, (cutoff,)).fetchall()
            expired = [str(row["id"]) for row in rows]

        if max_recordings_gb > 0.0:
            max_bytes = int(max_recordings_gb * (1024**3))
            already = set(expired)
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT id, file_size_bytes, trigger_reason FROM clips ORDER BY started_at ASC",
                ).fetchall()
            sized = [
                (
                    str(row["id"]),
                    int(row["file_size_bytes"]),
                    str(row["trigger_reason"]),
                )
                for row in rows
                if str(row["id"]) not in already
            ]
            total_bytes = sum(size for _, size, _ in sized)
            for clip_id, size, reason in sized:
                if total_bytes <= max_bytes:
                    break
                if protect_manual and reason == "manual":
                    continue
                expired.append(clip_id)
                total_bytes -= size
        return expired

    def oldest_clip_ids_for_bytes(
        self,
        bytes_to_free: int,
        *,
        exclude_ids: set[str] | None = None,
        protect_manual: bool = False,
    ) -> list[str]:
        """Return oldest clip IDs whose combined file size covers at least ``bytes_to_free``."""
        if bytes_to_free <= 0:
            return []
        excluded = exclude_ids or set()
        query = (
            "SELECT id, file_size_bytes FROM clips WHERE trigger_reason != 'manual' "
            "ORDER BY started_at ASC"
            if protect_manual
            else "SELECT id, file_size_bytes FROM clips ORDER BY started_at ASC"
        )
        with self._connect() as conn:
            rows = conn.execute(query).fetchall()
        selected: list[str] = []
        freed = 0
        for row in rows:
            clip_id = str(row["id"])
            if clip_id in excluded:
                continue
            selected.append(clip_id)
            freed += int(row["file_size_bytes"])
            if freed >= bytes_to_free:
                break
        return selected

    def get_total_recordings_bytes(self) -> int:
        """Return total persisted clip size in bytes from SQLite without walking disk."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(file_size_bytes), 0) AS total_bytes FROM clips"
            ).fetchone()
        return int(row["total_bytes"]) if row is not None else 0

    def delete_many(self, clip_ids: list[str]) -> int:
        """Delete clip records and their files in one batch; notify listeners once."""
        if not clip_ids:
            return 0
        ids_json = json.dumps(clip_ids)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT file_path FROM clips WHERE id IN (SELECT value FROM json_each(?))",
                (ids_json,),
            ).fetchall()
            conn.execute(
                "DELETE FROM clips WHERE id IN (SELECT value FROM json_each(?))",
                (ids_json,),
            )
        for row in rows:
            Path(str(row["file_path"])).unlink(missing_ok=True)
        if rows and self._on_clips_changed is not None:
            self._on_clips_changed(None)
        return len(rows)

    @staticmethod
    def _file_size(path: Path) -> int:
        try:
            return path.stat().st_size
        except FileNotFoundError:
            return 0

    def get_clip_counts(self) -> dict[str, int]:
        """Return total persisted clip count grouped by camera_id."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT camera_id, COUNT(*) AS cnt FROM clips GROUP BY camera_id"
            ).fetchall()
        return {str(row["camera_id"]): int(row["cnt"]) for row in rows}

    def load_notification_settings(self) -> NotificationSettings:
        """Load persisted global notification settings, or defaults if unset."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value_json FROM app_settings WHERE key = 'notifications'"
            ).fetchone()
        if row is None:
            return NotificationSettings()
        return NotificationSettings.model_validate_json(str(row["value_json"]))

    def save_notification_settings(self, settings: NotificationSettings) -> None:
        """Persist global notification settings."""
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO app_settings (key, value_json) VALUES ('notifications', ?)",
                (settings.model_dump_json(),),
            )

    def load_recording_audio_settings(
        self,
        default: RecordingAudioSettings | None = None,
    ) -> RecordingAudioSettings:
        """Load persisted global recording audio settings, or ``default`` if unset."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value_json FROM app_settings WHERE key = 'recording_audio'"
            ).fetchone()
        if row is None:
            return default or RecordingAudioSettings()
        return RecordingAudioSettings.model_validate_json(str(row["value_json"]))

    def save_recording_audio_settings(self, settings: RecordingAudioSettings) -> None:
        """Persist global recording audio settings."""
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO app_settings (key, value_json) "
                "VALUES ('recording_audio', ?)",
                (settings.model_dump_json(),),
            )

    def load_storage_settings(
        self,
        default: StorageSettings | None = None,
    ) -> StorageSettings:
        """Load persisted global storage settings, or ``default`` if unset."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value_json FROM app_settings WHERE key = 'storage'"
            ).fetchone()
        if row is None:
            return default or StorageSettings()
        return StorageSettings.model_validate_json(str(row["value_json"]))

    def save_storage_settings(self, settings: StorageSettings) -> None:
        """Persist global storage retention and low-disk settings."""
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO app_settings (key, value_json) VALUES ('storage', ?)",
                (settings.model_dump_json(),),
            )

    def load_session_epoch(self) -> int:
        """Load the persisted session revocation epoch, defaulting to 0."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value_json FROM app_settings WHERE key = 'session_epoch'"
            ).fetchone()
        if row is None:
            return 0
        return _parse_session_epoch(row["value_json"])

    def bump_session_epoch(self) -> int:
        """Atomically increment and return the persisted session revocation epoch."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT value_json FROM app_settings WHERE key = 'session_epoch'"
            ).fetchone()
            current = 0 if row is None else _parse_session_epoch(row["value_json"])
            next_epoch = current + 1
            conn.execute(
                "INSERT OR REPLACE INTO app_settings (key, value_json) "
                "VALUES ('session_epoch', ?)",
                (str(next_epoch),),
            )
            return next_epoch

    def save_trigger_config(self, camera_id: str, config: AudioTriggerConfig) -> None:
        """Persist a camera's audio trigger configuration."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO trigger_configs (camera_id, config_json)
                VALUES (?, ?)
                """,
                (camera_id, config.model_dump_json()),
            )

    def load_trigger_configs(self) -> dict[str, AudioTriggerConfig]:
        """Load all persisted audio trigger overrides."""
        with self._connect() as conn:
            rows = conn.execute("SELECT camera_id, config_json FROM trigger_configs").fetchall()
        return {
            str(row["camera_id"]): AudioTriggerConfig.model_validate_json(str(row["config_json"]))
            for row in rows
        }

    def save_camera_config(self, camera: Camera) -> None:
        """Persist a full camera configuration override."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO camera_configs (camera_id, config_json)
                VALUES (?, ?)
                """,
                (camera.id, camera.model_dump_json()),
            )

    def load_camera_configs(self) -> dict[str, Camera]:
        """Load all persisted camera configuration overrides."""
        with self._connect() as conn:
            rows = conn.execute("SELECT camera_id, config_json FROM camera_configs").fetchall()
        return {
            str(row["camera_id"]): Camera.model_validate_json(str(row["config_json"]))
            for row in rows
        }

    @staticmethod
    def _row_to_clip(row: sqlite3.Row) -> RecordingClip:
        keys = row.keys()
        size = int(row["file_size_bytes"]) if "file_size_bytes" in keys else 0
        raw_codec = row["video_codec"] if "video_codec" in keys else None
        codec = str(raw_codec) if raw_codec is not None else None
        return RecordingClip(
            id=str(row["id"]),
            camera_id=str(row["camera_id"]),
            started_at=datetime.fromisoformat(str(row["started_at"])),
            duration_seconds=float(row["duration_seconds"]),
            peak_dbfs=float(row["peak_dbfs"]),
            file_path=Path(str(row["file_path"])),
            trigger_reason=str(row["trigger_reason"]),
            file_size_bytes=size,
            video_codec=codec,
        )
