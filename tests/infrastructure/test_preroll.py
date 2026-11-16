"""Unit tests for pre-roll buffer snapshotting and clip assembly."""

import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path

from ipcamera.infrastructure.clock import SystemClock
from ipcamera.infrastructure.ffmpeg_recorder import (
    FfmpegClipRecorder,
    _ActiveRecording,
    _PreRollBuffer,
)


async def _dummy_proc() -> asyncio.subprocess.Process:
    return await asyncio.create_subprocess_exec("true")


async def test_snapshot_preroll_excludes_newest_active_segment(tmp_path: Path) -> None:
    preroll_dir = tmp_path / "preroll"
    rec = FfmpegClipRecorder(
        recordings_dir=tmp_path / "recordings",
        clock=SystemClock(),
        preroll_dir=preroll_dir,
    )
    cam_buf = preroll_dir / "rlc520a"
    cam_buf.mkdir(parents=True)

    # Create 4 segments with increasing mtime; seg_03 is newest (active)
    for idx in range(4):
        seg = cam_buf / f"seg_{idx:02d}.mp4"
        seg.write_bytes(b"mp4data")
        os.utime(seg, (1000 + idx, 1000 + idx))

    proc = await _dummy_proc()
    await proc.wait()
    rec._buffers["rlc520a"] = _PreRollBuffer(
        camera_id="rlc520a",
        pre_roll_seconds=4.0,  # ceil(4/2) = 2 completed segments
        buffer_dir=cam_buf,
        process=proc,
    )

    snapped = rec._snapshot_preroll("rlc520a", "clip1")
    assert len(snapped) == 2
    assert all(p.exists() for p in snapped)


async def test_assemble_clip_without_preroll_moves_main_to_final(tmp_path: Path) -> None:
    rec = FfmpegClipRecorder(
        recordings_dir=tmp_path / "recordings",
        clock=SystemClock(),
        preroll_dir=tmp_path / "preroll",
    )
    cam_dir = tmp_path / "recordings" / "rlc520a"
    cam_dir.mkdir(parents=True)
    main_path = cam_dir / ".clip1_main.mp4"
    final_path = cam_dir / "clip1.mp4"
    main_path.write_bytes(b"video-bytes")

    proc = await _dummy_proc()
    await proc.wait()
    active = _ActiveRecording(
        clip_id="clip1",
        started_at=datetime(2026, 11, 16, 20, 0, 0, tzinfo=UTC),
        trigger_reason="audio",
        main_path=main_path,
        final_path=final_path,
        preroll_files=[],
        process=proc,
    )

    await rec._assemble_clip(active)
    assert final_path.exists()
    assert final_path.read_bytes() == b"video-bytes"
    assert not main_path.exists()
