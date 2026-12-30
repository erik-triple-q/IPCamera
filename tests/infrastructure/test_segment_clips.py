"""Tests for buffered clip assembly and shared recording ownership in the clip recorder."""

import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path

from ipcamera.infrastructure.clock import SystemClock
from ipcamera.infrastructure.ffmpeg_recorder import FfmpegClipRecorder, _PreRollBuffer
from ipcamera.infrastructure.segment_clips import (
    BufferedRecording,
    concat_parts,
    harvest_segments,
    preroll_start_index,
    prune_segments,
)

_MAX_FRAME_GAP_SECONDS = 0.2


async def _run(*args: str) -> bytes:
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    stdout, _ = await proc.communicate()
    return stdout


async def _write_camera_like_segments(
    buffer_dir: Path, seconds: int, start_number: int = 0
) -> None:
    """Mimic the pre-roll ffmpeg output: 16 fps, 2.5 s GOP, AAC audio, 2 s segment target."""
    await asyncio.to_thread(buffer_dir.mkdir, parents=True, exist_ok=True)
    await _run(
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=16",
        "-f", "lavfi", "-i", "sine=f=440:r=16000",
        "-t", str(seconds),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "40", "-keyint_min", "40",
        "-sc_threshold", "0", "-bf", "0",
        "-c:a", "aac", "-ar", "16000",
        "-f", "segment", "-segment_time", "2", "-reset_timestamps", "1",
        "-segment_start_number", str(start_number),
        "-segment_format", "mp4",
        "-segment_format_options", "video_track_timescale=90000",
        str(buffer_dir / "seg_%08d.mp4"),
    )  # fmt: skip


async def _video_pts(path: Path) -> list[float]:
    out = await _run(
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "packet=pts_time", "-of", "csv=p=0", str(path),
    )  # fmt: skip
    return sorted(float(line) for line in out.decode().split() if line.strip())


async def _exited_process() -> asyncio.subprocess.Process:
    proc = await asyncio.create_subprocess_exec("true")
    await proc.wait()
    return proc


def _touch_segments(buffer_dir: Path, indices: range) -> None:
    buffer_dir.mkdir(parents=True, exist_ok=True)
    for idx in indices:
        (buffer_dir / f"seg_{idx:08d}.mp4").write_bytes(b"segment")


def _recording(tmp_path: Path, next_index: int) -> BufferedRecording:
    cam_dir = tmp_path / "recordings" / "cam1"
    parts_dir = cam_dir / ".clip1_parts"
    parts_dir.mkdir(parents=True)
    return BufferedRecording(
        clip_id="clip1",
        started_at=datetime(2026, 11, 27, 10, 0, 0, tzinfo=UTC),
        trigger_reason="audio",
        final_path=cam_dir / "clip1.mp4",
        parts_dir=parts_dir,
        next_index=next_index,
    )


async def _buffered_recorder(tmp_path: Path, seconds: int) -> FfmpegClipRecorder:
    """Recorder whose cam1 pre-roll buffer already holds ``seconds`` of finished segments."""
    buffer_dir = tmp_path / "preroll" / "cam1"
    await _write_camera_like_segments(buffer_dir, seconds=seconds)
    rec = FfmpegClipRecorder(
        recordings_dir=tmp_path / "recordings",
        clock=SystemClock(),
        preroll_dir=tmp_path / "preroll",
    )
    rec._buffers["cam1"] = _PreRollBuffer(
        camera_id="cam1",
        pre_roll_seconds=5.0,
        buffer_dir=buffer_dir,
        process=await _exited_process(),
    )
    return rec


async def test_buffered_clip_with_preroll_has_no_video_freeze_at_trigger_point(
    tmp_path: Path,
) -> None:
    rec = await _buffered_recorder(tmp_path, seconds=12)

    started = await rec.start("cam1", datetime.now(UTC), trigger_reason="audio", holder="audio")
    clip = await rec.stop("cam1", -20.0, holder="audio")

    assert started is True
    assert clip is not None
    pts = await _video_pts(clip.file_path)
    largest_gap = max(b - a for a, b in zip(pts, pts[1:], strict=False))
    assert largest_gap <= _MAX_FRAME_GAP_SECONDS
    assert pts[-1] - pts[0] >= 9.0


def test_preroll_start_index_picks_first_segment_ending_inside_preroll_window(
    tmp_path: Path,
) -> None:
    # 3 s segments (camera GOP) closing at t=1000, 1003, ..., 1015; seg 8 still being written
    buffer_dir = tmp_path / "buf"
    _touch_segments(buffer_dir, range(3, 9))
    for idx in range(3, 9):
        close_at = 1000 + 3 * (idx - 3)
        os.utime(buffer_dir / f"seg_{idx:08d}.mp4", (close_at, close_at))

    start = preroll_start_index(buffer_dir, pre_roll_seconds=5.0, now_ts=1016.0)

    # Window starts at 1011: seg 7 (covers 1009-1012) is the first segment overlapping it
    assert start == 7


def test_preroll_start_index_without_completed_segments_starts_at_newest(
    tmp_path: Path,
) -> None:
    buffer_dir = tmp_path / "buf"
    _touch_segments(buffer_dir, range(4, 5))

    assert preroll_start_index(buffer_dir, pre_roll_seconds=5.0, now_ts=2_000_000_000.0) == 4


def test_harvest_moves_completed_segments_from_start_index_and_keeps_in_progress(
    tmp_path: Path,
) -> None:
    buffer_dir = tmp_path / "buf"
    _touch_segments(buffer_dir, range(0, 5))
    recording = _recording(tmp_path, next_index=2)

    harvest_segments(buffer_dir, recording, include_newest=False)

    assert [p.name for p in recording.parts] == ["part_000000.mp4", "part_000001.mp4"]
    assert recording.next_index == 4
    assert sorted(p.name for p in buffer_dir.iterdir()) == [
        "seg_00000000.mp4",
        "seg_00000001.mp4",
        "seg_00000004.mp4",
    ]


def test_harvest_including_newest_moves_final_segment(tmp_path: Path) -> None:
    buffer_dir = tmp_path / "buf"
    _touch_segments(buffer_dir, range(0, 3))
    recording = _recording(tmp_path, next_index=1)

    harvest_segments(buffer_dir, recording, include_newest=True)

    assert len(recording.parts) == 2
    assert recording.next_index == 3


def test_prune_keeps_only_newest_completed_segments_and_in_progress(tmp_path: Path) -> None:
    buffer_dir = tmp_path / "buf"
    _touch_segments(buffer_dir, range(0, 10))

    prune_segments(buffer_dir, keep_completed=3)

    assert sorted(p.name for p in buffer_dir.iterdir()) == [
        "seg_00000006.mp4",
        "seg_00000007.mp4",
        "seg_00000008.mp4",
        "seg_00000009.mp4",
    ]


async def test_stop_by_non_holder_keeps_other_sources_recording_running(tmp_path: Path) -> None:
    rec = await _buffered_recorder(tmp_path, seconds=6)
    await rec.start("cam1", datetime.now(UTC), trigger_reason="person", holder="vision")

    foreign_stop = await rec.stop("cam1", -90.0, holder="audio")
    clip = await rec.stop("cam1", -90.0, holder="vision")

    assert foreign_stop is None
    assert clip is not None
    assert clip.trigger_reason == "person"


async def test_second_source_joins_running_recording_and_last_stop_finalizes(
    tmp_path: Path,
) -> None:
    rec = await _buffered_recorder(tmp_path, seconds=6)
    await rec.start("cam1", datetime.now(UTC), trigger_reason="person", holder="vision")

    joined = await rec.start("cam1", datetime.now(UTC), trigger_reason="speech", holder="audio")
    first_stop = await rec.stop("cam1", -90.0, holder="vision")
    last_stop = await rec.stop("cam1", -12.0, holder="audio")

    assert joined is True
    assert first_stop is None
    assert last_stop is not None
    assert last_stop.trigger_reason == "person"
    assert last_stop.peak_dbfs == -12.0


async def test_repeated_start_by_same_holder_is_rejected(tmp_path: Path) -> None:
    rec = await _buffered_recorder(tmp_path, seconds=6)
    await rec.start("cam1", datetime.now(UTC), holder="audio")

    again = await rec.start("cam1", datetime.now(UTC), holder="audio")

    assert again is False
    assert await rec.stop("cam1", -90.0, holder="audio") is not None


async def test_cut_by_joined_holder_returns_own_clip_and_others_continue_seamlessly(
    tmp_path: Path,
) -> None:
    rec = await _buffered_recorder(tmp_path, seconds=6)
    await rec.start("cam1", datetime.now(UTC), trigger_reason="person", holder="vision")
    await rec.start("cam1", datetime.now(UTC), trigger_reason="manual", holder="audio")

    manual_clip = await rec.stop("cam1", -90.0, holder="audio", cut=True)
    await _write_camera_like_segments(tmp_path / "preroll" / "cam1", seconds=5, start_number=100)
    vision_clip = await rec.stop("cam1", -90.0, holder="vision")

    assert manual_clip is not None
    assert manual_clip.trigger_reason == "manual"
    assert vision_clip is not None
    assert vision_clip.trigger_reason == "person"
    vision_pts = await _video_pts(vision_clip.file_path)
    assert 4.0 <= vision_pts[-1] - vision_pts[0] <= 5.5  # only the new footage, no pre-roll


async def test_clips_are_stored_in_folder_named_after_camera_id(tmp_path: Path) -> None:
    rec = await _buffered_recorder(tmp_path, seconds=6)
    await rec.start("cam1", datetime.now(UTC), holder="audio")

    clip = await rec.stop("cam1", -90.0, holder="audio")

    assert clip is not None
    assert clip.file_path.parent == tmp_path / "recordings" / "cam1"


async def test_recorder_reports_running_clip_and_buffered_cameras(tmp_path: Path) -> None:
    rec = await _buffered_recorder(tmp_path, seconds=6)
    await rec.start("cam1", datetime.now(UTC), holder="audio")

    active = rec.active_clip_ids()
    clip = await rec.stop("cam1", -90.0, holder="audio")

    assert clip is not None
    assert active == {clip.id}
    assert rec.active_clip_ids() == set()
    assert rec.buffered_camera_ids() == {"cam1"}


async def _long_running_process() -> asyncio.subprocess.Process:
    return await asyncio.create_subprocess_exec(
        "sleep", "30", stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL
    )


async def test_dead_buffer_is_restarted_with_continued_segment_numbering(tmp_path: Path) -> None:
    rec = FfmpegClipRecorder(
        recordings_dir=tmp_path / "recordings",
        clock=SystemClock(),
        preroll_dir=tmp_path / "preroll",
    )
    buffer_dir = tmp_path / "preroll" / "cam1"
    _touch_segments(buffer_dir, range(0, 5))
    buf = _PreRollBuffer(
        camera_id="cam1",
        pre_roll_seconds=5.0,
        buffer_dir=buffer_dir,
        process=await _exited_process(),
    )
    spawned: list[int] = []

    async def fake_spawn(
        camera_id: str, target_dir: Path, start_number: int
    ) -> asyncio.subprocess.Process:
        spawned.append(start_number)
        return await _long_running_process()

    rec._spawn_buffer_process = fake_spawn  # type: ignore[method-assign]

    await rec._ensure_buffer_alive(buf)
    await rec._ensure_buffer_alive(buf)

    assert spawned == [5]
    assert buf.process.returncode is None
    buf.process.kill()
    await buf.process.wait()


async def test_dead_buffer_restart_backs_off_after_repeated_failures(tmp_path: Path) -> None:
    rec = FfmpegClipRecorder(
        recordings_dir=tmp_path / "recordings",
        clock=SystemClock(),
        preroll_dir=tmp_path / "preroll",
    )
    buf = _PreRollBuffer(
        camera_id="cam1",
        pre_roll_seconds=5.0,
        buffer_dir=tmp_path / "preroll" / "cam1",
        process=await _exited_process(),
    )
    spawned: list[int] = []

    async def failing_spawn(
        camera_id: str, target_dir: Path, start_number: int
    ) -> asyncio.subprocess.Process:
        spawned.append(start_number)
        return await _exited_process()

    rec._spawn_buffer_process = failing_spawn  # type: ignore[method-assign]

    await rec._ensure_buffer_alive(buf)
    await rec._ensure_buffer_alive(buf)

    assert len(spawned) == 1  # the immediate second attempt waits for the backoff


async def _codec_tag(path: Path) -> str:
    out = await _run(
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=codec_tag_string", "-of", "csv=p=0", str(path),
    )  # fmt: skip
    return out.decode().strip()


async def test_concat_tags_hevc_as_hvc1_so_safari_can_play_it(tmp_path: Path) -> None:
    parts_dir = tmp_path / "parts"
    await asyncio.to_thread(parts_dir.mkdir)
    await _run(
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=10", "-t", "4",
        "-c:v", "libx265", "-x265-params", "log-level=error", "-g", "10",
        "-f", "segment", "-segment_time", "2", "-reset_timestamps", "1",
        "-segment_format", "mp4", str(parts_dir / "part_%06d.mp4"),
    )  # fmt: skip
    parts = sorted(await asyncio.to_thread(lambda: list(parts_dir.glob("part_*.mp4"))))
    final = tmp_path / "clip.mp4"

    ok = await concat_parts(parts, final)

    assert ok
    assert await _codec_tag(parts[0]) == "hev1"
    assert await _codec_tag(final) == "hvc1"


async def test_concat_mkv_g711_segments_produces_clean_aac_mp4(tmp_path: Path) -> None:
    from ipcamera.domain.models import RecordingAudioSettings
    from ipcamera.infrastructure.ffmpeg_recorder import build_audio_args

    parts_dir = tmp_path / "mkv_parts"
    await asyncio.to_thread(parts_dir.mkdir)
    await _run(
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=15",
        "-f", "lavfi", "-i", "sine=f=440:r=8000",
        "-t", "6",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "30", "-keyint_min", "30",
        "-sc_threshold", "0", "-bf", "0",
        "-c:a", "pcm_mulaw", "-ar", "8000", "-ac", "1",
        "-f", "segment", "-segment_time", "2", "-reset_timestamps", "1",
        "-segment_format", "matroska",
        str(parts_dir / "part_%06d.mkv"),
    )  # fmt: skip
    parts = sorted(await asyncio.to_thread(lambda: list(parts_dir.glob("part_*.mkv"))))
    final = tmp_path / "clean_aac.mp4"

    ok = await concat_parts(
        parts,
        final,
        audio_args=build_audio_args(
            RecordingAudioSettings(mode="aac", sample_rate=16000, bitrate="64k")
        ),
    )

    assert ok
    audio_info = await _run(
        "ffprobe", "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=codec_name,sample_rate,channels",
        "-of", "csv=p=0", str(final),
    )  # fmt: skip
    assert audio_info.decode().strip() == "aac,16000,1"


async def test_concat_copy_mode_falls_back_to_aac_for_g711_mkv_segments(tmp_path: Path) -> None:
    from ipcamera.domain.models import RecordingAudioSettings
    from ipcamera.infrastructure.ffmpeg_recorder import build_audio_args

    parts_dir = tmp_path / "g711_parts"
    await asyncio.to_thread(parts_dir.mkdir)
    await _run(
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=10",
        "-f", "lavfi", "-i", "sine=f=440:r=8000",
        "-t", "4",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "20", "-keyint_min", "20",
        "-sc_threshold", "0", "-bf", "0",
        "-c:a", "pcm_mulaw", "-ar", "8000", "-ac", "1",
        "-f", "segment", "-segment_time", "2", "-reset_timestamps", "1",
        "-segment_format", "matroska",
        str(parts_dir / "part_%06d.mkv"),
    )  # fmt: skip
    parts = sorted(await asyncio.to_thread(lambda: list(parts_dir.glob("part_*.mkv"))))
    final = tmp_path / "fallback_aac.mp4"

    ok = await concat_parts(
        parts,
        final,
        audio_args=("-c:a", "copy"),
        fallback_audio_args=build_audio_args(
            RecordingAudioSettings(mode="aac", sample_rate=16000, bitrate="64k")
        ),
    )

    assert ok
    audio_info = await _run(
        "ffprobe", "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=codec_name,sample_rate,channels",
        "-of", "csv=p=0", str(final),
    )  # fmt: skip
    assert audio_info.decode().strip() == "aac,16000,1"


async def test_manual_segmented_recording_uses_mkv_buffer_without_freeze_or_noise(
    tmp_path: Path,
) -> None:
    buffer_dir = tmp_path / "preroll" / "cam_g711"
    await asyncio.to_thread(buffer_dir.mkdir, parents=True)
    await _run(
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=10",
        "-f", "lavfi", "-i", "sine=f=440:r=8000",
        "-t", "8",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "20", "-keyint_min", "20",
        "-sc_threshold", "0", "-bf", "0",
        "-c:a", "pcm_mulaw", "-ar", "8000", "-ac", "1",
        "-f", "segment", "-segment_time", "2", "-reset_timestamps", "1",
        "-segment_format", "matroska",
        str(buffer_dir / "seg_%08d.mkv"),
    )  # fmt: skip
    rec = FfmpegClipRecorder(
        recordings_dir=tmp_path / "recordings",
        clock=SystemClock(),
        preroll_dir=tmp_path / "preroll",
    )
    rec._buffers["cam_g711"] = _PreRollBuffer(
        camera_id="cam_g711",
        pre_roll_seconds=5.0,
        buffer_dir=buffer_dir,
        process=await _exited_process(),
    )

    started = await rec.start(
        "cam_g711",
        datetime.now(UTC),
        trigger_reason="manual",
        segment_seconds=1800.0,
        holder="audio",
    )
    clip = await rec.stop("cam_g711", -90.0, holder="audio", cut=True)

    assert started is True
    assert clip is not None
    pts = await _video_pts(clip.file_path)
    largest_gap = max(b - a for a, b in zip(pts, pts[1:], strict=False))
    assert largest_gap <= _MAX_FRAME_GAP_SECONDS
    assert 5.0 <= pts[-1] - pts[0] <= 9.0
    audio_info = await _run(
        "ffprobe", "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=codec_name,sample_rate,channels",
        "-of", "csv=p=0", str(clip.file_path),
    )  # fmt: skip
    assert audio_info.decode().strip() == "aac,16000,1"


def test_prune_segments_enforces_max_bytes_while_keeping_two_completed(tmp_path: Path) -> None:
    buffer_dir = tmp_path / "buf"
    buffer_dir.mkdir(parents=True)
    for idx in range(5):
        (buffer_dir / f"seg_{idx:08d}.mkv").write_bytes(b"x" * 100)

    prune_segments(buffer_dir, keep_completed=10, max_bytes=150)

    # Always keeps at least 2 completed segments (2, 3) plus in-progress (4).
    assert sorted(p.name for p in buffer_dir.iterdir()) == [
        "seg_00000002.mkv",
        "seg_00000003.mkv",
        "seg_00000004.mkv",
    ]


def test_harvest_spills_shm_parts_to_disk_when_max_bytes_exceeded(tmp_path: Path) -> None:
    buffer_dir = tmp_path / "shm" / "cam1"
    shm_parts = tmp_path / "shm" / ".parts_clip1"
    disk_parts = tmp_path / "recordings" / "cam1" / ".clip1_parts"
    buffer_dir.mkdir(parents=True)
    shm_parts.mkdir(parents=True)
    for idx in range(3):
        (buffer_dir / f"seg_{idx:08d}.mkv").write_bytes(b"x" * 60)

    recording = BufferedRecording(
        clip_id="clip1",
        started_at=datetime(2026, 12, 30, 0, 0, 0, tzinfo=UTC),
        trigger_reason="audio",
        final_path=tmp_path / "recordings" / "cam1" / "clip1.mp4",
        parts_dir=shm_parts,
        disk_parts_dir=disk_parts,
        next_index=0,
        max_shm_bytes=100,
        max_shm_seconds=60.0,
    )

    harvest_segments(buffer_dir, recording, include_newest=False, elapsed_seconds=4.0)

    assert recording.spilled_to_disk is True
    assert recording.parts_dir == disk_parts
    assert len(recording.parts) == 2
    assert all(p.parent == disk_parts and p.is_file() for p in recording.parts)
    assert not shm_parts.exists()


def _strip_mkv_audio_keyframes(path: Path) -> int:
    raw = bytearray(path.read_bytes())
    patched = 0
    idx = 0
    limit = len(raw) - 6
    while idx < limit:
        if raw[idx] == 0xA3:
            first = raw[idx + 1]
            vlen = 1
            mask = 0x80
            while vlen <= 8 and not (first & mask):
                mask >>= 1
                vlen += 1
            pos = idx + 1 + vlen
            if pos + 4 < len(raw) and raw[pos] == 0x82 and (raw[pos + 3] & 0x80):
                raw[pos + 3] &= ~0x80
                patched += 1
        idx += 1
    path.write_bytes(raw)
    return patched


async def test_concat_parts_preserves_non_keyframe_aac_audio_when_copying(
    tmp_path: Path,
) -> None:
    src = tmp_path / "nokf.mkv"
    out = tmp_path / "out.mp4"
    await _run(
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "testsrc=duration=1:size=160x120:rate=10",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=1:sample_rate=16000",
        "-c:v", "libx264", "-c:a", "aac",
        str(src),
    )  # fmt: skip
    patched = _strip_mkv_audio_keyframes(src)
    assert patched >= 10

    ok = await concat_parts([src], out, audio_args=("-c:a", "copy"))
    assert ok is True

    probe = await _run(
        "ffprobe", "-v", "error", "-count_packets",
        "-show_entries", "stream=codec_type,codec_name,nb_read_packets",
        "-of", "compact", str(out),
    )  # fmt: skip
    audio_packets = 0
    for line in probe.decode(errors="replace").splitlines():
        if "codec_type=audio" in line and "codec_name=aac" in line:
            for field in line.split("|"):
                if field.startswith("nb_read_packets="):
                    val = field.split("=", 1)[1].strip()
                    audio_packets = int(val) if val.isdigit() else 0
    assert audio_packets >= 10


async def test_bursty_backwards_g711_audio_in_preroll_produces_gap_free_aac_clip(
    tmp_path: Path,
) -> None:
    from ipcamera.domain.models import RecordingAudioSettings
    from ipcamera.infrastructure.ffmpeg_recorder import AUDIO_RESAMPLE_FILTER, build_audio_args

    src = tmp_path / "src.mkv"
    parts_dir = tmp_path / "bursty_parts"
    await asyncio.to_thread(parts_dir.mkdir)
    await _run(
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=15",
        "-f", "lavfi", "-i", "sine=f=440:r=8000",
        "-t", "6",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "30", "-keyint_min", "30",
        "-sc_threshold", "0", "-bf", "0",
        "-c:a", "pcm_mulaw", "-ar", "8000", "-ac", "1",
        str(src),
    )  # fmt: skip

    # Simulate Foscam C1 bursty 4-packet groups with duplicate and -7ms backwards PTS.
    c1_sim = (
        "asetnsamples=480,"
        "asetpts='(floor(N/1920)*0.24-eq(mod(floor(N/480)\\,4)\\,3)*0.007)/TB'"
    )
    await _run(
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(src),
        "-map", "0:v:0", "-map", "0:a:0",
        "-c:v", "copy",
        "-af", f"{c1_sim},{AUDIO_RESAMPLE_FILTER}",
        "-c:a", "aac", "-ar", "16000", "-ac", "1", "-b:a", "64k",
        "-avoid_negative_ts", "make_zero",
        "-f", "segment", "-segment_time", "2", "-reset_timestamps", "1",
        "-segment_format", "matroska",
        str(parts_dir / "seg_%08d.mkv"),
    )  # fmt: skip

    parts = sorted(await asyncio.to_thread(lambda: list(parts_dir.glob("seg_*.mkv"))))
    final = tmp_path / "c1_clean.mp4"
    ok = await concat_parts(
        parts,
        final,
        audio_args=("-c:a", "copy"),
        fallback_audio_args=build_audio_args(RecordingAudioSettings()),
    )
    assert ok is True

    probe = await _run(
        "ffprobe", "-v", "error",
        "-show_entries", "stream=codec_type,codec_name,sample_rate,channels,duration",
        "-of", "compact", str(final),
    )  # fmt: skip
    lines = probe.decode(errors="replace").splitlines()
    video_dur = 0.0
    audio_dur = 0.0
    audio_ok = False
    for line in lines:
        fields = dict(part.split("=", 1) for part in line.split("|") if "=" in part)
        if fields.get("codec_type") == "video":
            video_dur = float(fields.get("duration", "0"))
        elif fields.get("codec_type") == "audio":
            audio_dur = float(fields.get("duration", "0"))
            audio_ok = (
                fields.get("codec_name") == "aac"
                and fields.get("sample_rate") == "16000"
                and fields.get("channels") == "1"
            )
    assert audio_ok is True
    assert 4.5 <= video_dur <= 7.5
    assert 4.5 <= audio_dur <= 7.5

    sil_proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-hide_banner", "-i", str(final),
        "-af", "silencedetect=n=-40dB:d=0.10",
        "-f", "null", "-",
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )  # fmt: skip
    _, sil_stderr = await sil_proc.communicate()
    assert "silence_duration" not in sil_stderr.decode(errors="replace")
