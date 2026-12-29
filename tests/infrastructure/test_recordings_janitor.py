"""Tests for filesystem cleanup of recordings and pre-roll leftovers."""

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ipcamera.infrastructure.recordings_janitor import RecordingsJanitor

_CUTOFF = datetime(2026, 11, 28, 11, 0, 0, tzinfo=UTC)
_OLD_TS = (_CUTOFF - timedelta(hours=2)).timestamp()
_FRESH_TS = (_CUTOFF + timedelta(minutes=30)).timestamp()


def _make(path: Path, mtime: float, *, is_dir: bool = False) -> Path:
    if is_dir:
        path.mkdir(parents=True)
        (path / "part_000000.mp4").write_bytes(b"x")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
    os.utime(path, (mtime, mtime))
    return path


def _janitor(tmp_path: Path) -> RecordingsJanitor:
    return RecordingsJanitor(tmp_path / "recordings", tmp_path / "preroll")


def test_remove_stale_temp_files_removes_old_leftovers_but_keeps_protected_and_fresh(
    tmp_path: Path,
) -> None:
    cam = tmp_path / "recordings" / "cam1"
    stale_main = _make(cam / ".20261127_100000_audio_aaaaaaaa_main.mp4", _OLD_TS)
    stale_part = _make(cam / ".20261127_100000_manual_bbbbbbbb_part_0003.mp4", _OLD_TS)
    stale_parts_dir = _make(cam / ".20261127_100000_person_cccccccc_parts", _OLD_TS, is_dir=True)
    protected = _make(cam / ".20261127_100000_manual_dddddddd_part_0000.mp4", _OLD_TS)
    fresh = _make(cam / ".20261128_105500_audio_eeeeeeee_main.mp4", _FRESH_TS)

    removed = _janitor(tmp_path).remove_stale_temp_files(
        _CUTOFF, protected_clip_ids={"20261127_100000_manual_dddddddd"}
    )

    assert removed == 3
    assert not stale_main.exists()
    assert not stale_part.exists()
    assert not stale_parts_dir.exists()
    assert protected.exists()
    assert fresh.exists()


def test_remove_stale_temp_files_never_touches_finished_or_unknown_files(tmp_path: Path) -> None:
    cam = tmp_path / "recordings" / "cam1"
    finished = _make(cam / "20261127_100000_audio_aaaaaaaa.mp4", _OLD_TS)
    unknown_hidden = _make(cam / ".DS_Store", _OLD_TS)

    removed = _janitor(tmp_path).remove_stale_temp_files(_CUTOFF, protected_clip_ids=set())

    assert removed == 0
    assert finished.exists()
    assert unknown_hidden.exists()


def test_remove_stale_preroll_dirs_keeps_running_and_just_created_buffers(
    tmp_path: Path,
) -> None:
    preroll = tmp_path / "preroll"
    for name, mtime in (("cam1", _OLD_TS), ("removed_cam", _OLD_TS), ("starting", _FRESH_TS)):
        (preroll / name).mkdir(parents=True)
        os.utime(preroll / name, (mtime, mtime))

    removed = _janitor(tmp_path).remove_stale_preroll_dirs(
        active_camera_ids={"cam1"}, cutoff=_CUTOFF
    )

    assert removed == 1
    assert sorted(p.name for p in preroll.iterdir()) == ["cam1", "starting"]


def test_remove_empty_dirs_removes_only_old_empty_camera_dirs(tmp_path: Path) -> None:
    root = tmp_path / "recordings"
    old_empty = root / "Garden_Cam"
    fresh_empty = root / "cam2"
    with_clip = root / "cam1"
    old_empty.mkdir(parents=True)
    fresh_empty.mkdir()
    _make(with_clip / "20261127_100000_audio_aaaaaaaa.mp4", _OLD_TS)
    os.utime(old_empty, (_OLD_TS, _OLD_TS))
    os.utime(fresh_empty, (_FRESH_TS, _FRESH_TS))
    os.utime(with_clip, (_OLD_TS, _OLD_TS))

    removed = _janitor(tmp_path).remove_empty_dirs(_CUTOFF)

    assert removed == 1
    assert sorted(p.name for p in root.iterdir()) == ["cam1", "cam2"]


def test_count_unregistered_clips_ignores_known_and_hidden_files(tmp_path: Path) -> None:
    cam = tmp_path / "recordings" / "cam1"
    known = _make(cam / "20261127_100000_audio_aaaaaaaa.mp4", _OLD_TS)
    _make(cam / "20261127_110000_audio_bbbbbbbb.mp4", _OLD_TS)
    _make(cam / ".20261127_120000_audio_cccccccc_main.mp4", _OLD_TS)

    count = _janitor(tmp_path).count_unregistered_clips(known={known})

    assert count == 1


def test_root_available_is_false_when_recordings_dir_is_missing(tmp_path: Path) -> None:
    assert _janitor(tmp_path).root_available() is False
    assert _janitor(tmp_path).disk_usage() is None
    (tmp_path / "recordings").mkdir()
    assert _janitor(tmp_path).root_available() is True
    usage = _janitor(tmp_path).disk_usage()
    assert usage is not None
    assert usage.total_bytes > 0
    assert 0.0 <= usage.free_pct <= 100.0


def test_clip_transcoder_clear_cache_removes_finished_mp4_only(tmp_path: Path) -> None:
    from ipcamera.infrastructure.clip_transcoder import ClipTranscoder

    cache_dir = tmp_path / "compat_cache"
    cache_dir.mkdir()
    finished = cache_dir / "clip1.mp4"
    in_progress = cache_dir / ".clip2.tmp.mp4"
    finished.write_bytes(b"mp4")
    in_progress.write_bytes(b"tmp")

    removed = ClipTranscoder(cache_dir=cache_dir).clear_cache()

    assert removed == 1
    assert not finished.exists()
    assert in_progress.exists()


def test_purge_orphan_preroll_dirs_removes_age_zero_orphans_and_parts(tmp_path: Path) -> None:
    preroll = tmp_path / "preroll"
    for name in ("cam1", "removed_cam", ".parts_20261230_000000_audio_12345678"):
        (preroll / name).mkdir(parents=True)

    removed = _janitor(tmp_path).purge_orphan_preroll_dirs(active_camera_ids={"cam1"})

    assert removed == 2
    assert sorted(p.name for p in preroll.iterdir()) == ["cam1"]
