"""Unit tests for pre-roll buffer, chunked buffered clips, and audio encoding args."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ipcamera.domain.models import RecordingAudioSettings, RecordingClip
from ipcamera.infrastructure.clock import SystemClock
from ipcamera.infrastructure.ffmpeg_recorder import (
    AUDIO_RESAMPLE_FILTER,
    FfmpegClipRecorder,
    _ActiveRecording,
    _PreRollBuffer,
    build_audio_args,
)
from ipcamera.infrastructure.segment_clips import BufferedRecording


async def _dummy_proc() -> asyncio.subprocess.Process:
    return await asyncio.create_subprocess_exec("true")


async def test_assemble_clip_moves_main_to_final(tmp_path: Path) -> None:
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


def test_audio_args_respects_global_settings_and_camera_overrides(tmp_path: Path) -> None:
    modes = {"cam_front": "copy", "cam_garden": "resample"}
    cfg = [RecordingAudioSettings(mode="aac", sample_rate=16000, bitrate="64k")]
    rec = FfmpegClipRecorder(
        recordings_dir=tmp_path / "recordings",
        clock=SystemClock(),
        preroll_dir=tmp_path / "preroll",
        audio_mode_for=lambda cid: modes.get(cid, "auto"),
        recording_audio_for=lambda: cfg[0],
    )

    assert rec._audio_args("cam_front") == ("-c:a", "copy")
    expected_default_aac = (
        "-af",
        AUDIO_RESAMPLE_FILTER,
        "-c:a",
        "aac",
        "-ar",
        "16000",
        "-ac",
        "1",
        "-b:a",
        "64k",
    )
    assert rec._audio_args("cam_garden") == expected_default_aac
    assert rec._audio_args("unknown") == expected_default_aac
    assert rec.effective_audio_mode("unknown") == "aac"

    # Copy falls back to AAC when the camera was probed as non-AAC / low-rate
    rec.set_auto_audio_mode("cam_front", "resample")
    assert rec.effective_audio_mode("cam_front") == "aac"
    assert rec._audio_args("cam_front") == expected_default_aac

    # Legacy SQLite JSON containing obsolete async_sync=false still parses cleanly
    legacy = RecordingAudioSettings.model_validate_json(
        '{"mode":"aac","sample_rate":16000,"bitrate":"64k","async_sync":false}'
    )
    assert build_audio_args(legacy) == expected_default_aac

    cfg[0] = RecordingAudioSettings(mode="aac", sample_rate=24000, bitrate="96k")
    assert rec._audio_args("unknown") == (
        "-af",
        AUDIO_RESAMPLE_FILTER,
        "-c:a",
        "aac",
        "-ar",
        "24000",
        "-ac",
        "1",
        "-b:a",
        "96k",
    )

    cfg[0] = RecordingAudioSettings(mode="off")
    assert rec.effective_audio_mode("unknown") == "off"
    assert rec._audio_args("unknown") == ("-an",)
    assert build_audio_args(RecordingAudioSettings(mode="copy")) == ("-c:a", "copy")
    assert build_audio_args(RecordingAudioSettings()) == expected_default_aac

    # Smart auto: probed clean AAC camera uses lossless copy; G.711 camera resamples to AAC
    cfg[0] = RecordingAudioSettings(mode="aac", sample_rate=16000, bitrate="64k")
    rec.set_auto_audio_mode("cam_reolink", "copy")
    rec.set_auto_audio_mode("cam_foscam", "resample")
    assert rec.effective_audio_mode("cam_reolink") == "copy"
    assert rec._audio_args("cam_reolink") == ("-c:a", "copy")
    assert rec.effective_audio_mode("cam_foscam") == "aac"
    assert rec._audio_args("cam_foscam") == expected_default_aac

    # Per-camera 'off' mutes recording audio regardless of global AAC setting
    modes["cam_muted"] = "off"
    assert rec.effective_audio_mode("cam_muted") == "off"
    assert rec._audio_args("cam_muted") == ("-an",)


async def test_buffered_manual_recording_flushes_chunk_through_buffer(tmp_path: Path) -> None:
    class FixedClock:
        def __init__(self, now: datetime) -> None:
            self.current = now

        def now(self) -> datetime:
            return self.current

    t0 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)
    clock = FixedClock(t0)
    rec = FfmpegClipRecorder(
        recordings_dir=tmp_path / "recordings",
        clock=clock,
        preroll_dir=tmp_path / "preroll",
    )
    cam_buf = tmp_path / "preroll" / "cam1"
    cam_buf.mkdir(parents=True)
    parts_dir = tmp_path / "recordings" / "cam1" / ".chunk_parts"
    parts_dir.mkdir(parents=True)

    # Write a real 1s MKV segment as part_000000.mkv
    part0 = parts_dir / "part_000000.mkv"
    p = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=160x120:rate=10",
        "-t",
        "1",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        str(part0),
    )
    await p.wait()

    proc = await _dummy_proc()
    await proc.wait()
    emitted: list[RecordingClip] = []

    async def on_chunk(clip: RecordingClip) -> None:
        emitted.append(clip)

    recording = BufferedRecording(
        clip_id="chunk_0",
        started_at=t0,
        trigger_reason="manual",
        final_path=tmp_path / "recordings" / "cam1" / "chunk_0.mp4",
        parts_dir=parts_dir,
        next_index=1,
        parts=[part0],
        segment_seconds=1800.0,
        on_chunk_ready=on_chunk,
    )
    buf = _PreRollBuffer(
        camera_id="cam1",
        pre_roll_seconds=5.0,
        buffer_dir=cam_buf,
        process=proc,
        recording=recording,
    )

    clock.current = t0 + timedelta(seconds=1801)
    await rec._maybe_flush_buffered_chunk(buf)

    assert len(emitted) == 1
    assert emitted[0].id == "chunk_0"
    assert emitted[0].trigger_reason == "manual"
    assert emitted[0].file_path.exists()
    assert not part0.exists()
    assert recording.parts == []
    assert recording.clip_id != "chunk_0"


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


async def test_is_buffer_fresh_checks_process_and_segment_age(tmp_path: Path) -> None:
    import os

    class _FixedClock:
        def __init__(self, ts: datetime) -> None:
            self._ts = ts

        def now(self) -> datetime:
            return self._ts

    base = datetime(2026, 12, 30, 10, 0, 0, tzinfo=UTC)
    clock = _FixedClock(base)
    rec = FfmpegClipRecorder(
        recordings_dir=tmp_path / "recordings",
        clock=clock,
        preroll_dir=tmp_path / "preroll",
    )
    assert rec.is_buffer_fresh("cam1", max_age_seconds=30.0) is False

    buf_dir = tmp_path / "preroll" / "cam1"
    buf_dir.mkdir(parents=True)
    seg = buf_dir / "seg_00000001.mkv"
    seg.write_bytes(b"data")
    os.utime(seg, (base.timestamp() - 5.0, base.timestamp() - 5.0))

    live_proc = await asyncio.create_subprocess_exec("sleep", "5")
    try:
        rec._buffers["cam1"] = _PreRollBuffer(
            camera_id="cam1",
            pre_roll_seconds=5.0,
            buffer_dir=buf_dir,
            process=live_proc,
        )
        assert rec.is_buffer_fresh("cam1", max_age_seconds=30.0) is True

        os.utime(seg, (base.timestamp() - 45.0, base.timestamp() - 45.0))
        assert rec.is_buffer_fresh("cam1", max_age_seconds=30.0) is False

        seg.write_bytes(b"")
        os.utime(seg, (base.timestamp() - 2.0, base.timestamp() - 2.0))
        assert rec.is_buffer_fresh("cam1", max_age_seconds=30.0) is False
    finally:
        live_proc.terminate()
        await live_proc.wait()

    assert rec.is_buffer_fresh("cam1", max_age_seconds=30.0) is False


async def test_spawn_buffer_process_passes_copyinkf_for_audio_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: list[str] = []
    orig_exec = asyncio.create_subprocess_exec

    async def _fake_exec(*args: object, **_kwargs: object) -> asyncio.subprocess.Process:
        captured.extend(str(a) for a in args)
        return await orig_exec("true")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)
    rec = FfmpegClipRecorder(
        recordings_dir=tmp_path / "recordings",
        clock=SystemClock(),
        preroll_dir=tmp_path / "preroll",
    )
    rec.set_auto_audio_mode("cam1", "copy")
    proc = await rec._spawn_buffer_process("cam1", tmp_path, 0)
    await proc.wait()

    assert "-c:v" in captured
    assert "-c:a" in captured
    assert "-copyinkf:a" in captured
    assert "-copyinkf" not in captured


async def test_spawn_buffer_process_encodes_non_aac_and_mutes_off_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []
    orig_exec = asyncio.create_subprocess_exec

    async def _fake_exec(*args: object, **_kwargs: object) -> asyncio.subprocess.Process:
        calls.append([str(a) for a in args])
        return await orig_exec("true")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)
    modes = {"cam_g711": "auto", "cam_off": "off"}
    rec = FfmpegClipRecorder(
        recordings_dir=tmp_path / "recordings",
        clock=SystemClock(),
        preroll_dir=tmp_path / "preroll",
        audio_mode_for=lambda cid: modes.get(cid, "auto"),
    )
    rec.set_auto_audio_mode("cam_g711", "resample")

    p1 = await rec._spawn_buffer_process("cam_g711", tmp_path, 0)
    await p1.wait()
    p2 = await rec._spawn_buffer_process("cam_off", tmp_path, 0)
    await p2.wait()

    assert AUDIO_RESAMPLE_FILTER in calls[0]
    assert "-c:a" in calls[0] and calls[0][calls[0].index("-c:a") + 1] == "aac"
    assert "-copyinkf:a" not in calls[0]
    assert "-an" in calls[1]
    assert "-c:a" not in calls[1]
    assert "-copyinkf:a" not in calls[1]


async def test_apply_auto_audio_mode_and_refresh_buffers_restart_only_idle_changed_buffers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    restarted: list[tuple[str, float]] = []
    cfg = [RecordingAudioSettings(mode="aac", sample_rate=16000, bitrate="64k")]
    rec = FfmpegClipRecorder(
        recordings_dir=tmp_path / "recordings",
        clock=SystemClock(),
        preroll_dir=tmp_path / "preroll",
        recording_audio_for=lambda: cfg[0],
    )

    async def _fake_start(camera_id: str, pre_roll_seconds: float) -> None:
        restarted.append((camera_id, pre_roll_seconds))
        proc = await _dummy_proc()
        await proc.wait()
        rec._buffers[camera_id] = _PreRollBuffer(
            camera_id=camera_id,
            pre_roll_seconds=pre_roll_seconds,
            buffer_dir=tmp_path / camera_id,
            process=proc,
            audio_mode=rec.effective_audio_mode(camera_id),
            audio_args=rec._buffer_audio_args(camera_id),
        )

    monkeypatch.setattr(rec, "start_buffer", _fake_start)

    rec.set_auto_audio_mode("idle_cam", "resample")
    rec.set_auto_audio_mode("busy_cam", "resample")
    p_idle = await _dummy_proc()
    await p_idle.wait()
    p_busy = await _dummy_proc()
    await p_busy.wait()

    rec._buffers["idle_cam"] = _PreRollBuffer(
        camera_id="idle_cam",
        pre_roll_seconds=5.0,
        buffer_dir=tmp_path / "idle_cam",
        process=p_idle,
        audio_mode=rec.effective_audio_mode("idle_cam"),
        audio_args=rec._buffer_audio_args("idle_cam"),
    )
    rec._buffers["busy_cam"] = _PreRollBuffer(
        camera_id="busy_cam",
        pre_roll_seconds=5.0,
        buffer_dir=tmp_path / "busy_cam",
        process=p_busy,
        audio_mode=rec.effective_audio_mode("busy_cam"),
        audio_args=rec._buffer_audio_args("busy_cam"),
        recording=BufferedRecording(
            clip_id="clip1",
            started_at=datetime.now(UTC),
            trigger_reason="manual",
            final_path=tmp_path / "clip1.mp4",
            parts_dir=tmp_path / "parts",
            next_index=0,
        ),
    )

    # Unchanged mode does not restart idle buffer.
    await rec.apply_auto_audio_mode("idle_cam", "resample")
    assert restarted == []

    # Active buffer must not be restarted even when mode changes.
    await rec.apply_auto_audio_mode("busy_cam", "copy")
    assert restarted == []

    # Changing global bitrate restarts only the idle AAC buffer.
    cfg[0] = RecordingAudioSettings(mode="aac", sample_rate=16000, bitrate="96k")
    await rec.refresh_buffers()
    assert restarted == [("idle_cam", 5.0)]

    # Switching idle camera from AAC to native copy restarts it.
    await rec.apply_auto_audio_mode("idle_cam", "copy")
    assert restarted == [("idle_cam", 5.0), ("idle_cam", 5.0)]
