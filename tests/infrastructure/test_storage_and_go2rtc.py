"""Unit tests for SQLite storage and go2rtc config generation."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml

from ipcamera.domain.models import AudioTriggerConfig, Camera, RecordingClip
from ipcamera.infrastructure.go2rtc import browser_stream_name, write_go2rtc_config
from ipcamera.infrastructure.sqlite_repo import SqliteStorage


def test_sqlite_storage_saves_and_lists_clips(tmp_path: Path) -> None:
    store = SqliteStorage(tmp_path / "test.db")
    clip = RecordingClip(
        id="c1",
        camera_id="cam_front",
        started_at=datetime(2026, 11, 16, 18, 0, 0, tzinfo=UTC),
        duration_seconds=30.0,
        peak_dbfs=-18.5,
        file_path=tmp_path / "c1.mp4",
    )
    store.save(clip)

    loaded = store.get("c1")
    assert loaded == clip
    assert store.list_recent("cam_front") == [clip]


def test_sqlite_storage_persists_trigger_config(tmp_path: Path) -> None:
    store = SqliteStorage(tmp_path / "test.db")
    cfg = AudioTriggerConfig(threshold_dbfs=-28.0, record_duration_seconds=45.0)
    store.save_trigger_config("cam_front", cfg)

    loaded = store.load_trigger_configs()
    assert loaded["cam_front"] == cfg


def test_write_go2rtc_config_includes_only_enabled_cameras(tmp_path: Path) -> None:
    cameras = [
        Camera(
            id="cam_front",
            name="Reolink",
            vendor="generic",
            model="Bullet-4MP",
            rtsp_url="rtsp://cam1/main",
            sub_rtsp_url="rtsp://cam1/sub",
            enabled=True,
        ),
        Camera(
            id="cam_garden",
            name="Garden",
            vendor="generic",
            model="Dome-2MP",
            rtsp_url="rtsp://cam2/main",
            enabled=False,
        ),
    ]
    out = tmp_path / "go2rtc.yaml"
    write_go2rtc_config(cameras, out, rtsp_port=8554)

    parsed = yaml.safe_load(out.read_text(encoding="utf-8"))
    # Native first (recorder/RTSP and capable browsers), then AAC audio, then video transcode.
    assert parsed["ffmpeg"]["h264"] == (
        "-codec:v libx264 -g:v 30 -preset:v ultrafast -tune:v zerolatency -threads 2"
    )
    assert parsed["streams"] == {
        "cam_front": [
            "rtsp://cam1/main",
            "rtsp://127.0.0.1:8554/cam_front_sub",
            "ffmpeg:cam_front#audio=aac",
            "ffmpeg:cam_front_sub#video=h264",
        ],
        "cam_front_sub": [
            "rtsp://cam1/sub",
            "ffmpeg:cam_front_sub#audio=aac",
            "ffmpeg:cam_front_sub#video=h264",
        ],
    }


def test_go2rtc_config_without_sub_stream_falls_back_to_main_transcode(tmp_path: Path) -> None:
    cameras = [
        Camera(
            id="mps5020",
            name="Hallway Camera",
            vendor="generic",
            model="Dome-2MP",
            rtsp_url="rtsp://cam3/main",
        ),
    ]
    out = tmp_path / "go2rtc.yaml"

    write_go2rtc_config(cameras, out)

    parsed = yaml.safe_load(out.read_text(encoding="utf-8"))
    assert parsed["streams"] == {
        "mps5020": [
            "rtsp://cam3/main",
            "ffmpeg:mps5020#audio=aac",
            "ffmpeg:mps5020#video=h264",
        ],
    }


def test_go2rtc_config_when_camera_audio_is_not_aac_offers_audio_before_video_transcode(
    tmp_path: Path,
) -> None:
    # go2rtc probes sources in order until every browser track is matched. For G.711 cameras
    # the audio track only matches the AAC source, so a video transcode listed before it gets
    # launched (seconds) on every connect just to be inspected.
    cameras = [
        Camera(
            id="cam_garden",
            name="Garden Camera",
            vendor="generic",
            model="Dome-2MP",
            rtsp_url="rtsp://cam2/main",
            sub_rtsp_url="rtsp://cam2/sub",
        ),
    ]
    out = tmp_path / "go2rtc.yaml"

    write_go2rtc_config(cameras, out)

    streams = yaml.safe_load(out.read_text(encoding="utf-8"))["streams"]
    for name in ("cam_garden", "cam_garden_sub"):
        sources = streams[name]
        audio_idx = next(i for i, s in enumerate(sources) if "#audio=aac" in s)
        video_idx = next(i for i, s in enumerate(sources) if "#video=h264" in s)
        assert audio_idx < video_idx, f"{name}: {sources}"


def _hevc_camera_needing_transcode() -> Camera:
    return Camera(
        id="mps5020",
        name="Garden Camera",
        vendor="generic",
        model="Dome-2MP",
        rtsp_url="rtsp://cam3/main",
        sub_rtsp_url="rtsp://cam3/sub",
        transcode_h264=True,
    )


def test_go2rtc_config_when_transcode_h264_adds_software_h264_browser_streams(
    tmp_path: Path,
) -> None:
    # Apple VideoToolbox cannot decode some cameras' HEVC (Chrome: PIPELINE_ERROR_DECODE),
    # so the transcode must also decode in software: no #hardware even when available.
    out = tmp_path / "go2rtc.yaml"

    write_go2rtc_config([_hevc_camera_needing_transcode()], out, hardware_encoding=True)

    streams = yaml.safe_load(out.read_text(encoding="utf-8"))["streams"]
    assert streams["mps5020_h264"] == ["ffmpeg:mps5020#video=h264", "ffmpeg:mps5020#audio=aac"]
    assert streams["mps5020_sub_h264"] == [
        "ffmpeg:mps5020_sub#video=h264",
        "ffmpeg:mps5020_sub#audio=aac",
    ]


def test_browser_stream_name_when_transcode_h264_routes_to_h264_stream() -> None:
    cam = _hevc_camera_needing_transcode()

    assert browser_stream_name(cam, "main") == "mps5020_h264"
    assert browser_stream_name(cam, "sub") == "mps5020_sub_h264"


def test_browser_stream_name_without_transcode_routes_to_native_streams() -> None:
    cam = _hevc_camera_needing_transcode().model_copy(update={"transcode_h264": False})

    assert browser_stream_name(cam, "main") == "mps5020"
    assert browser_stream_name(cam, "sub") == "mps5020_sub"


def test_go2rtc_config_requests_hardware_encoder_when_available(tmp_path: Path) -> None:
    cameras = [
        Camera(id="c1", name="C1", vendor="x", model="y", rtsp_url="rtsp://c1/main"),
    ]
    out = tmp_path / "go2rtc.yaml"

    write_go2rtc_config(cameras, out, hardware_encoding=True)

    parsed = yaml.safe_load(out.read_text(encoding="utf-8"))
    assert parsed["streams"]["c1"][-1] == "ffmpeg:c1#video=h264#hardware"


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
            camera_id="cam_front",
            started_at=now - timedelta(days=20),
            duration_seconds=30.0,
            peak_dbfs=-20.0,
            file_path=old_file,
        )
    )
    store.save(
        RecordingClip(
            id="new",
            camera_id="cam_front",
            started_at=now - timedelta(days=1),
            duration_seconds=30.0,
            peak_dbfs=-20.0,
            file_path=new_file,
        )
    )

    expired = store.expired_clip_ids(now=now, retention_days=14, max_recordings_gb=20.0)
    deleted = store.delete_many(expired)
    assert expired == ["old"]
    assert deleted == 1
    assert not old_file.exists()
    assert new_file.exists()
    assert [c.id for c in store.list_recent()] == ["new"]


def _saved_clip(
    store: SqliteStorage, tmp_path: Path, clip_id: str, age_days: int, size: int
) -> Path:
    path = tmp_path / f"{clip_id}.mp4"
    path.write_bytes(b"x" * size)
    store.save(
        RecordingClip(
            id=clip_id,
            camera_id="cam_front",
            started_at=datetime(2026, 11, 16, 18, 0, 0, tzinfo=UTC) - timedelta(days=age_days),
            duration_seconds=30.0,
            peak_dbfs=-20.0,
            file_path=path,
        )
    )
    return path


def test_sqlite_expired_clip_ids_selects_oldest_clips_over_size_quota(tmp_path: Path) -> None:
    store = SqliteStorage(tmp_path / "quota.db")
    one_gb = 1024**3
    _saved_clip(store, tmp_path, "oldest", age_days=3, size=10)
    _saved_clip(store, tmp_path, "middle", age_days=2, size=10)
    _saved_clip(store, tmp_path, "newest", age_days=1, size=10)

    expired = store.expired_clip_ids(
        now=datetime(2026, 11, 16, 18, 0, 0, tzinfo=UTC),
        retention_days=0,
        max_recordings_gb=15 / one_gb,
    )

    assert expired == ["oldest", "middle"]


def test_sqlite_delete_many_notifies_once_and_tolerates_missing_files(tmp_path: Path) -> None:
    events: list[str | None] = []
    store = SqliteStorage(tmp_path / "batch.db", on_clips_changed=events.append)
    gone = _saved_clip(store, tmp_path, "gone", age_days=1, size=1)
    kept_on_disk = _saved_clip(store, tmp_path, "present", age_days=1, size=1)
    gone.unlink()
    events.clear()

    deleted = store.delete_many(["gone", "present", "unknown"])

    assert deleted == 2
    assert events == [None]
    assert not kept_on_disk.exists()
    assert store.list_recent() == []


def test_sqlite_delete_many_with_no_ids_does_not_notify(tmp_path: Path) -> None:
    events: list[str | None] = []
    store = SqliteStorage(tmp_path / "empty.db", on_clips_changed=events.append)

    assert store.delete_many([]) == 0
    assert events == []


def test_sqlite_storage_notifies_on_clip_save_and_delete(tmp_path: Path) -> None:
    events: list[str | None] = []
    store = SqliteStorage(tmp_path / "notify.db", on_clips_changed=events.append)
    clip_file = tmp_path / "c1.mp4"
    clip_file.write_bytes(b"mp4")
    store.save(
        RecordingClip(
            id="c1",
            camera_id="cam_front",
            started_at=datetime(2026, 11, 19, 0, 15, 0, tzinfo=UTC),
            duration_seconds=12.0,
            peak_dbfs=-25.0,
            file_path=clip_file,
        )
    )
    store.delete("c1")
    assert events == ["cam_front", "cam_front"]


def test_write_go2rtc_config_unauthenticated_ports_bind_to_loopback_only(tmp_path: Path) -> None:
    out = tmp_path / "go2rtc.yaml"

    write_go2rtc_config([], out, rtsp_port=8554)

    parsed = yaml.safe_load(out.read_text(encoding="utf-8"))
    assert parsed["api"]["listen"] == "127.0.0.1:1984"
    assert parsed["rtsp"]["listen"] == "127.0.0.1:8554"
    # WebRTC media must stay reachable for browsers on the LAN.
    assert parsed["webrtc"]["listen"] == ":8555"


def test_sqlite_oldest_clip_ids_for_bytes_respects_order_and_exclusions(tmp_path: Path) -> None:
    store = SqliteStorage(tmp_path / "disk_free.db")
    _saved_clip(store, tmp_path, "c_old", age_days=4, size=100)
    _saved_clip(store, tmp_path, "c_active", age_days=3, size=100)
    _saved_clip(store, tmp_path, "c_mid", age_days=2, size=100)
    _saved_clip(store, tmp_path, "c_new", age_days=1, size=100)

    selected = store.oldest_clip_ids_for_bytes(150, exclude_ids={"c_active"})

    assert selected == ["c_old", "c_mid"]


def test_sqlite_storage_settings_roundtrip(tmp_path: Path) -> None:
    from ipcamera.domain.models import StorageSettings

    store = SqliteStorage(tmp_path / "settings.db")
    default = StorageSettings(
        retention_days=7, max_recordings_gb=10.0, min_free_disk_pct=12.0, free_disk_buffer_pct=8.0
    )
    assert store.load_storage_settings(default) == default

    updated = StorageSettings(
        retention_days=21, max_recordings_gb=40.0, min_free_disk_pct=15.0, free_disk_buffer_pct=10.0
    )
    store.save_storage_settings(updated)
    assert store.load_storage_settings(default) == updated


def test_sqlite_protect_manual_skips_manual_clips_in_expired_and_disk_free(
    tmp_path: Path,
) -> None:
    store = SqliteStorage(tmp_path / "manual_protect.db")
    base = datetime(2026, 11, 20, 18, 0, 0, tzinfo=UTC)
    one_gb = 1024**3

    for clip_id, age_days, reason in [
        ("old_manual", 30, "manual"),
        ("old_audio", 25, "audio"),
        ("recent_manual", 2, "manual"),
        ("recent_audio", 1, "audio"),
    ]:
        p = tmp_path / f"{clip_id}.mp4"
        p.write_bytes(b"x" * 100)
        store.save(
            RecordingClip(
                id=clip_id,
                camera_id="cam_front",
                started_at=base - timedelta(days=age_days),
                duration_seconds=30.0,
                peak_dbfs=-20.0,
                file_path=p,
                trigger_reason=reason,
            )
        )

    # Retention + quota with protect_manual=True skips manual clips
    expired = store.expired_clip_ids(
        now=base,
        retention_days=14,
        max_recordings_gb=150 / one_gb,
        protect_manual=True,
    )
    assert "old_manual" not in expired
    assert "recent_manual" not in expired
    assert "old_audio" in expired

    # Disk-space selection with protect_manual=True skips manual clips
    victims = store.oldest_clip_ids_for_bytes(250, protect_manual=True)
    assert victims == ["old_audio", "recent_audio"]

    # Default protect_manual=False still includes manual clips oldest-first
    victims_all = store.oldest_clip_ids_for_bytes(250, protect_manual=False)
    assert victims_all == ["old_manual", "old_audio", "recent_manual"]


def test_write_go2rtc_config_uses_atomic_0600_mode_and_tightens_existing(tmp_path: Path) -> None:
    import stat

    cameras = [
        Camera(
            id="cam_front",
            name="Front",
            vendor="generic",
            model="M1",
            rtsp_url="rtsp://admin:secret@192.0.2.10:554/s1",
            enabled=True,
        ),
    ]
    out = tmp_path / "go2rtc.yaml"
    assert write_go2rtc_config(cameras, out) is True
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    assert list(tmp_path.glob(".*.tmp")) == []

    # Loosening mode on disk is tightened back even when YAML contents are unchanged
    out.chmod(0o644)
    assert write_go2rtc_config(cameras, out) is False
    assert stat.S_IMODE(out.stat().st_mode) == 0o600


def test_sqlite_tracks_file_size_bytes_backfills_legacy_rows_and_sums_total(
    tmp_path: Path,
) -> None:
    import sqlite3

    db_path = tmp_path / "legacy.db"
    clip_file = tmp_path / "legacy.mp4"
    clip_file.write_bytes(b"a" * 4096)

    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE clips (
            id TEXT PRIMARY KEY,
            camera_id TEXT NOT NULL,
            started_at TEXT NOT NULL,
            duration_seconds REAL NOT NULL,
            peak_dbfs REAL NOT NULL,
            file_path TEXT NOT NULL,
            trigger_reason TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "INSERT INTO clips VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("leg1", "cam1", "2026-12-01T10:00:00+00:00", 12.0, -20.0, str(clip_file), "audio"),
    )
    conn.commit()
    conn.close()

    store = SqliteStorage(db_path)
    assert store.get_total_recordings_bytes() == 4096

    second = tmp_path / "second.mp4"
    second.write_bytes(b"b" * 1024)
    store.save(
        RecordingClip(
            id="c2",
            camera_id="cam1",
            started_at=datetime(2026, 12, 2, 10, 0, 0, tzinfo=UTC),
            duration_seconds=5.0,
            peak_dbfs=-18.0,
            file_path=second,
        )
    )
    assert store.get_total_recordings_bytes() == 5120


def test_sqlite_delete_does_not_invoke_on_clip_saved(tmp_path: Path) -> None:
    saved_events: list[str] = []
    store = SqliteStorage(
        tmp_path / "no_save_on_del.db",
        on_clip_saved=lambda clip: saved_events.append(clip.id),
    )
    clip_file = tmp_path / "c1.mp4"
    clip_file.write_bytes(b"mp4")
    store.save(
        RecordingClip(
            id="c1",
            camera_id="cam_front",
            started_at=datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC),
            duration_seconds=10.0,
            peak_dbfs=-20.0,
            file_path=clip_file,
        )
    )
    saved_events.clear()
    store.delete("c1")
    assert saved_events == []


def test_sqlite_storage_ping_returns_true_and_false_on_error(tmp_path: Path) -> None:
    import sqlite3

    store = SqliteStorage(tmp_path / "ping.db")
    assert store.ping() is True

    def _boom() -> sqlite3.Connection:
        raise sqlite3.OperationalError("disk unavailable")

    store._connect = _boom  # type: ignore[method-assign]
    assert store.ping() is False


async def test_go2rtc_fetch_snapshot_uses_generous_timeout_and_logs_timeout(
    tmp_path: Path,
    caplog: object,
) -> None:
    import logging

    import httpx
    from pytest import LogCaptureFixture

    from ipcamera.infrastructure.go2rtc import Go2RtcClient

    assert isinstance(caplog, LogCaptureFixture)
    seen_timeouts: list[float | None] = []

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        timeout_ext = request.extensions.get("timeout", {})
        seen_timeouts.append(timeout_ext.get("read"))
        return httpx.Response(200, content=b"\xff\xd8ok")

    client = Go2RtcClient(base_url="http://127.0.0.1:1984", config_path=tmp_path / "go2rtc.yaml")
    client._client = httpx.AsyncClient(
        base_url="http://127.0.0.1:1984",
        transport=httpx.MockTransport(_ok_handler),
    )
    try:
        data = await client.fetch_snapshot("foscam_x5_sub")
        assert data == b"\xff\xd8ok"
        assert seen_timeouts and seen_timeouts[0] is not None and seen_timeouts[0] >= 10.0

        def _timeout_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("timed out", request=request)

        await client.close()
        client._client = httpx.AsyncClient(
            base_url="http://127.0.0.1:1984",
            transport=httpx.MockTransport(_timeout_handler),
        )
        with caplog.at_level(logging.WARNING):
            result = await client.fetch_snapshot("foscam_x5_sub")
        assert result is None
        assert "foscam_x5_sub" in caplog.text
        assert "ReadTimeout" in caplog.text
    finally:
        await client.close()
