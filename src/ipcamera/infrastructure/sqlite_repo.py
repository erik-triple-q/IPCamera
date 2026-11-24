"""SQLite persistence for recording clips and trigger configuration overrides."""

import sqlite3
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

from ipcamera.domain.models import (
    AudioTriggerConfig,
    Camera,
    NotificationSettings,
    RecordingClip,
)


class SqliteStorage:
    """Lightweight SQLite store for clips and per-camera trigger overrides."""

    def __init__(
        self,
        db_path: Path,
        on_clips_changed: Callable[[str | None], None] | None = None,
    ) -> None:
        self._db_path = db_path
        self._on_clips_changed = on_clips_changed
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA busy_timeout=5000;")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS clips (
                    id TEXT PRIMARY KEY,
                    camera_id TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    duration_seconds REAL NOT NULL,
                    peak_dbfs REAL NOT NULL,
                    file_path TEXT NOT NULL,
                    trigger_reason TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_clips_started_at
                    ON clips (started_at DESC);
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

    def save(self, clip: RecordingClip) -> None:
        """Persist a completed recording clip."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO clips
                (id, camera_id, started_at, duration_seconds, peak_dbfs, file_path, trigger_reason)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    clip.id,
                    clip.camera_id,
                    clip.started_at.isoformat(),
                    clip.duration_seconds,
                    clip.peak_dbfs,
                    str(clip.file_path),
                    clip.trigger_reason,
                ),
            )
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

    def prune_old_clips(
        self,
        now: datetime,
        retention_days: int,
        max_recordings_gb: float,
    ) -> int:
        """Delete clips exceeding retention_days or max_recordings_gb; return count deleted."""
        deleted = 0
        if retention_days > 0:
            cutoff = (now - timedelta(days=retention_days)).isoformat()
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM clips WHERE started_at < ?",
                    (cutoff,),
                ).fetchall()
            for row in rows:
                clip = self._row_to_clip(row)
                if self.delete(clip.id) is not None:
                    deleted += 1

        if max_recordings_gb > 0.0:
            max_bytes = int(max_recordings_gb * (1024**3))
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM clips ORDER BY started_at ASC",
                ).fetchall()
            clips = [self._row_to_clip(r) for r in rows]
            total_bytes = sum(c.file_path.stat().st_size for c in clips if c.file_path.exists())
            for clip in clips:
                if total_bytes <= max_bytes:
                    break
                size = clip.file_path.stat().st_size if clip.file_path.exists() else 0
                if self.delete(clip.id) is not None:
                    total_bytes -= size
                    deleted += 1

        return deleted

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
        return RecordingClip(
            id=str(row["id"]),
            camera_id=str(row["camera_id"]),
            started_at=datetime.fromisoformat(str(row["started_at"])),
            duration_seconds=float(row["duration_seconds"]),
            peak_dbfs=float(row["peak_dbfs"]),
            file_path=Path(str(row["file_path"])),
            trigger_reason=str(row["trigger_reason"]),
        )
