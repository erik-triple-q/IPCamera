"""Unit tests for pre-roll buffer snapshotting and clip assembly."""

import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path

from ipcamera.domain.models import RecordingClip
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
    cam_buf = preroll_dir / "cam_front"
    cam_buf.mkdir(parents=True)

    # Create 4 segments with increasing mtime; seg_03 is newest (active)
    for idx in range(4):
        seg = cam_buf / f"seg_{idx:02d}.mp4"
        seg.write_bytes(b"mp4data")
        os.utime(seg, (1000 + idx, 1000 + idx))

    proc = await _dummy_proc()
    await proc.wait()
    rec._buffers["cam_front"] = _PreRollBuffer(
        camera_id="cam_front",
        pre_roll_seconds=4.0,  # ceil(4/2) = 2 completed segments
        buffer_dir=cam_buf,
        process=proc,
    )

    snapped = rec._snapshot_preroll("cam_front", "clip1")
    assert len(snapped) == 2
    assert all(p.exists() for p in snapped)


async def test_assemble_clip_without_preroll_moves_main_to_final(tmp_path: Path) -> None:
    rec = FfmpegClipRecorder(
        recordings_dir=tmp_path / "recordings",
        clock=SystemClock(),
        preroll_dir=tmp_path / "preroll",
    )
    cam_dir = tmp_path / "recordings" / "cam_front"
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
        cam_dir=cam_dir,
        main_path=main_path,
        final_path=final_path,
        preroll_files=[],
        process=proc,
    )

    await rec._assemble_clip(active)
    assert final_path.exists()
    assert final_path.read_bytes() == b"video-bytes"
    assert not main_path.exists()


async def test_flush_completed_segments_emits_finished_chunks_and_keeps_active(
    tmp_path: Path,
) -> None:
    rec = FfmpegClipRecorder(
        recordings_dir=tmp_path / "recordings",
        clock=SystemClock(),
        preroll_dir=tmp_path / "preroll",
    )
    cam_dir = tmp_path / "recordings" / "cam1"
    cam_dir.mkdir(parents=True)
    prefix = ".manual1_part_"
    part0 = cam_dir / f"{prefix}0000.mp4"
    part1 = cam_dir / f"{prefix}0001.mp4"
    part0.write_bytes(b"chunk-0-data")
    part1.write_bytes(b"chunk-1-in-progress")

    saved: list[str] = []

    async def on_ready(clip: RecordingClip) -> None:
        saved.append(clip.id)

    proc = await _dummy_proc()
    await proc.wait()
    active = _ActiveRecording(
        clip_id="manual1",
        started_at=datetime(2026, 11, 18, 20, 0, 0, tzinfo=UTC),
        trigger_reason="manual",
        cam_dir=cam_dir,
        main_path=cam_dir / ".manual1_main.mp4",
        final_path=cam_dir / "manual1.mp4",
        preroll_files=[],
        process=proc,
        segment_seconds=1800.0,
        segment_prefix=prefix,
        next_chunk_start=datetime(2026, 11, 18, 20, 0, 0, tzinfo=UTC),
        on_chunk_ready=on_ready,
    )

    # While recording: part0 is finalized and passed to on_chunk_ready, part1 stays untouched
    await rec._flush_completed_segments("cam1", active, include_last=False, peak_dbfs=-90.0)
    assert len(saved) == 1
    assert not part0.exists()
    assert part1.exists()

    # On stop: part1 is finalized and returned directly without duplicating on_chunk_ready
    last_clip = await rec._flush_completed_segments(
        "cam1", active, include_last=True, peak_dbfs=-90.0
    )
    assert last_clip is not None
    assert last_clip.file_path.exists()
    assert len(saved) == 1


def test_audio_args_respects_camera_audio_mode(tmp_path: Path) -> None:
    modes = {"cam_front": "copy", "cam_garden": "resample"}
    rec = FfmpegClipRecorder(
        recordings_dir=tmp_path / "recordings",
        clock=SystemClock(),
        preroll_dir=tmp_path / "preroll",
        audio_mode_for=lambda cid: modes.get(cid, "auto"),
    )

    assert rec._audio_args("cam_front") == ("-c:a", "copy")
    assert "-ar" in rec._audio_args("cam_garden")
    assert "48000" in rec._audio_args("cam_garden")
    assert "aresample=async=1:first_pts=0" in rec._audio_args("unknown")

    rec.set_auto_audio_mode("unknown", "copy")
    assert rec.effective_audio_mode("unknown") == "copy"
    assert rec._audio_args("unknown") == ("-c:a", "copy")


async def test_snapshot_preroll_skips_segments_when_audio_mode_mismatches(
    tmp_path: Path,
) -> None:
    preroll_dir = tmp_path / "preroll"
    rec = FfmpegClipRecorder(
        recordings_dir=tmp_path / "recordings",
        clock=SystemClock(),
        preroll_dir=preroll_dir,
    )
    cam_buf = preroll_dir / "cam_front"
    cam_buf.mkdir(parents=True)

    for idx in range(3):
        seg = cam_buf / f"seg_{idx:02d}.mp4"
        seg.write_bytes(b"mp4data")
        os.utime(seg, (1000 + idx, 1000 + idx))

    proc = await _dummy_proc()
    await proc.wait()
    rec._buffers["cam_front"] = _PreRollBuffer(
        camera_id="cam_front",
        pre_roll_seconds=4.0,
        buffer_dir=cam_buf,
        process=proc,
        audio_mode="resample",
    )
    rec.set_auto_audio_mode("cam_front", "copy")

    snapped = rec._snapshot_preroll("cam_front", "clip_mismatch")
    assert snapped == []


async def test_apply_auto_audio_mode_restarts_stale_preroll_buffer(
    tmp_path: Path,
) -> None:
    preroll_dir = tmp_path / "preroll"
    rec = FfmpegClipRecorder(
        recordings_dir=tmp_path / "recordings",
        clock=SystemClock(),
        preroll_dir=preroll_dir,
    )
    cam_buf = preroll_dir / "cam_front"
    cam_buf.mkdir(parents=True)
    proc = await _dummy_proc()
    await proc.wait()
    rec._buffers["cam_front"] = _PreRollBuffer(
        camera_id="cam_front",
        pre_roll_seconds=5.0,
        buffer_dir=cam_buf,
        process=proc,
        audio_mode="resample",
    )

    restarted: list[tuple[str, float]] = []

    async def fake_start_buffer(camera_id: str, pre_roll_seconds: float) -> None:
        restarted.append((camera_id, pre_roll_seconds))
        rec._buffers[camera_id] = _PreRollBuffer(
            camera_id=camera_id,
            pre_roll_seconds=pre_roll_seconds,
            buffer_dir=cam_buf,
            process=proc,
            audio_mode=rec.effective_audio_mode(camera_id),
        )

    rec.start_buffer = fake_start_buffer  # type: ignore[method-assign]

    await rec.apply_auto_audio_mode("cam_front", "copy")
    assert restarted == [("cam_front", 5.0)]
    assert rec._buffers["cam_front"].audio_mode == "copy"

    # Calling again with the same mode should be a no-op
    await rec.apply_auto_audio_mode("cam_front", "copy")
    assert restarted == [("cam_front", 5.0)]


async def test_concat_preroll_unifies_timescale_and_duration(tmp_path: Path) -> None:
    rec = FfmpegClipRecorder(
        recordings_dir=tmp_path / "recordings",
        clock=SystemClock(),
        preroll_dir=tmp_path / "preroll",
    )
    snap_dir = tmp_path / "preroll" / ".snap_c1"
    snap_dir.mkdir(parents=True)
    pre_seg = snap_dir / "pre_00.mp4"
    main_clip = tmp_path / "main.mp4"
    final_clip = tmp_path / "final.mp4"

    p1 = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "testsrc=size=160x120:rate=25:duration=1",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-video_track_timescale",
        "90000",
        str(pre_seg),
    )
    await p1.wait()

    p2 = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "testsrc=size=160x120:rate=25:duration=1",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-video_track_timescale",
        "90000",
        "-movflags",
        "+frag_keyframe+empty_moov",
        "-f",
        "mp4",
        str(main_clip),
    )
    await p2.wait()

    await rec._concat_preroll([pre_seg], main_clip, final_clip, "c1")
    assert final_clip.exists()
    duration = await rec._probe_duration(final_clip)
    assert 1.8 <= duration <= 2.5


def test_video_copy_args_tag_hevc_as_hvc1_once_codec_is_known(tmp_path: Path) -> None:
    rec = FfmpegClipRecorder(
        recordings_dir=tmp_path / "recordings",
        clock=SystemClock(),
        preroll_dir=tmp_path / "preroll",
    )

    assert rec._video_copy_args("cam1") == ["-c:v", "copy"]
    rec.set_video_codec("cam1", "hevc")
    assert rec._video_copy_args("cam1") == ["-c:v", "copy", "-tag:v", "hvc1"]
    rec.set_video_codec("cam1", "h264")
    assert rec._video_copy_args("cam1") == ["-c:v", "copy"]
