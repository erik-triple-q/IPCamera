"""Unit tests for SQLite storage and go2rtc config generation."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml

from ipcamera.domain.models import AudioTriggerConfig, Camera, RecordingClip
from ipcamera.infrastructure.go2rtc import write_go2rtc_config
from ipcamera.infrastructure.sqlite_repo import SqliteStorage


def test_sqlite_storage_saves_and_lists_clips(tmp_path: Path) -> None:
    store = SqliteStorage(tmp_path / "test.db")
    clip = RecordingClip(
        id="c1",
        camera_id="rlc520a",
        started_at=datetime(2026, 11, 16, 18, 0, 0, tzinfo=UTC),
        duration_seconds=30.0,
        peak_dbfs=-18.5,
        file_path=tmp_path / "c1.mp4",
    )
    store.save(clip)

    loaded = store.get("c1")
    assert loaded == clip
    assert store.list_recent("rlc520a") == [clip]


def test_sqlite_storage_persists_trigger_config(tmp_path: Path) -> None:
    store = SqliteStorage(tmp_path / "test.db")
    cfg = AudioTriggerConfig(threshold_dbfs=-28.0, record_duration_seconds=45.0)
    store.save_trigger_config("rlc520a", cfg)

    loaded = store.load_trigger_configs()
    assert loaded["rlc520a"] == cfg


def test_write_go2rtc_config_includes_only_enabled_cameras(tmp_path: Path) -> None:
    cameras = [
        Camera(
            id="rlc520a",
            name="Reolink",
            vendor="reolink",
            model="RLC-520A",
            rtsp_url="rtsp://cam1/main",
            sub_rtsp_url="rtsp://cam1/sub",
            enabled=True,
        ),
        Camera(
            id="foscam_x5",
            name="Foscam",
            vendor="foscam",
            model="X5",
            rtsp_url="rtsp://cam2/main",
            enabled=False,
        ),
    ]
    out = tmp_path / "go2rtc.yaml"
    write_go2rtc_config(cameras, out, rtsp_port=8554)

    parsed = yaml.safe_load(out.read_text(encoding="utf-8"))
    assert parsed["streams"] == {
        "rlc520a": "rtsp://cam1/main",
        "rlc520a_sub": "rtsp://cam1/sub",
    }


def test_write_go2rtc_config_adds_h264_transcode_when_enabled(tmp_path: Path) -> None:
    cameras = [
        Camera(
            id="mps5020",
            name="Foscam MPS5020",
            vendor="foscam",
            model="MPS5020",
            rtsp_url="rtsp://cam3/main",
            enabled=True,
            transcode_h264=True,
        ),
    ]
    out = tmp_path / "go2rtc.yaml"
    write_go2rtc_config(cameras, out)
    parsed = yaml.safe_load(out.read_text(encoding="utf-8"))
    assert parsed["streams"] == {
        "mps5020": "rtsp://cam3/main",
        "mps5020_h264": "ffmpeg:mps5020#video=h264#audio=aac",
    }


def test_sqlite_prune_old_clips_removes_expired_files(tmp_path: Path) -> None:
    store = SqliteStorage(tmp_path / "test.db")
    now = datetime(2026, 11, 16, 18, 0, 0, tzinfo=UTC)

    old_file = tmp_path / "old.mp4"
    new_file = tmp_path / "new.mp4"
    old_file.write_bytes(b"old")
    new_file.write_bytes(b"new")

    store.save(
        RecordingClip(
            id="old",
            camera_id="rlc520a",
            started_at=now - timedelta(days=20),
            duration_seconds=30.0,
            peak_dbfs=-20.0,
            file_path=old_file,
        )
    )
    store.save(
        RecordingClip(
            id="new",
            camera_id="rlc520a",
            started_at=now - timedelta(days=1),
            duration_seconds=30.0,
            peak_dbfs=-20.0,
            file_path=new_file,
        )
    )

    deleted = store.prune_old_clips(now=now, retention_days=14, max_recordings_gb=20.0)
    assert deleted == 1
    assert not old_file.exists()
    assert new_file.exists()
    assert [c.id for c in store.list_recent()] == ["new"]


def test_sqlite_storage_notifies_on_clip_save_and_delete(tmp_path: Path) -> None:
    events: list[str | None] = []
    store = SqliteStorage(tmp_path / "notify.db", on_clips_changed=events.append)
    clip_file = tmp_path / "c1.mp4"
    clip_file.write_bytes(b"mp4")
    store.save(
        RecordingClip(
            id="c1",
            camera_id="rlc520a",
            started_at=datetime(2026, 11, 19, 0, 15, 0, tzinfo=UTC),
            duration_seconds=12.0,
            peak_dbfs=-25.0,
            file_path=clip_file,
        )
    )
    store.delete("c1")
    assert events == ["rlc520a", "rlc520a"]
