"""Tests for ClipTranscoder cancellation, pre-warm limits, streaming, and on-demand HLS."""

import asyncio
import subprocess
from pathlib import Path

from ipcamera.infrastructure.clip_transcoder import (
    MAX_PREWARM_DURATION_SECONDS,
    ClipTranscoder,
)


def _make_hevc_clip(path: Path, *, duration_seconds: int = 2) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x120:rate=10",
            "-t",
            str(duration_seconds),
            "-c:v",
            "libx265",
            "-x265-params",
            "log-level=error",
            "-tag:v",
            "hvc1",
            str(path),
        ],
        check=True,
    )
    return path


async def test_schedule_warm_skips_long_clips(tmp_path: Path) -> None:
    src = _make_hevc_clip(tmp_path / "long_manual.mp4", duration_seconds=2)
    transcoder = ClipTranscoder(cache_dir=tmp_path / "cache")

    transcoder.schedule_warm(
        src,
        "long_manual",
        duration_seconds=MAX_PREWARM_DURATION_SECONDS + 60.0,
    )

    assert "long_manual" not in transcoder._warm_tasks
    await transcoder.close()


async def test_ensure_h264_cancels_underlying_job_when_sole_waiter_cancels(tmp_path: Path) -> None:
    src = _make_hevc_clip(tmp_path / "clip.mp4", duration_seconds=2)
    transcoder = ClipTranscoder(cache_dir=tmp_path / "cache")
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def slow_transcode(source: Path, target: Path, *, threads: str | None = None) -> None:
        started.set()
        try:
            await asyncio.sleep(30.0)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    transcoder._transcode = slow_transcode  # type: ignore[method-assign]

    waiter = asyncio.create_task(transcoder.ensure_h264(src, "clip"))
    await asyncio.wait_for(started.wait(), timeout=2.0)

    waiter.cancel()
    await asyncio.gather(waiter, return_exceptions=True)
    await asyncio.wait_for(cancelled.wait(), timeout=2.0)
    assert "clip" not in transcoder._active_jobs
    await transcoder.close()


async def test_stream_h264_yields_fragmented_h264_mp4(tmp_path: Path) -> None:
    src = _make_hevc_clip(tmp_path / "stream_hevc.mp4", duration_seconds=2)
    transcoder = ClipTranscoder(cache_dir=tmp_path / "cache")

    chunks = [chunk async for chunk in transcoder.stream_h264(src)]
    data = b"".join(chunks)

    assert len(data) > 1000
    assert b"ftyp" in data[:64]
    assert b"moof" in data
    await transcoder.close()


async def test_hls_session_generates_playlist_and_segments_safely(tmp_path: Path) -> None:
    src = _make_hevc_clip(tmp_path / "hls_hevc.mp4", duration_seconds=2)
    transcoder = ClipTranscoder(cache_dir=tmp_path / "cache")

    playlist = await transcoder.ensure_hls_playlist(src, "hls_hevc")
    text = playlist.read_text(encoding="utf-8")

    assert "#EXTM3U" in text
    assert "seg_00000.ts" in text
    seg = transcoder.get_hls_segment("hls_hevc", "seg_00000.ts")
    assert seg is not None and seg.is_file() and seg.stat().st_size > 0
    assert transcoder.get_hls_segment("hls_hevc", "../escape.ts") is None
    await transcoder.close()
