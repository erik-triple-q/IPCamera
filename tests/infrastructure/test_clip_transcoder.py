"""Tests for ClipTranscoder cancellation, pre-warm limits, streaming, and on-demand HLS."""

import asyncio
import subprocess
from pathlib import Path

from ipcamera.infrastructure.clip_transcoder import (
    LONG_PROXY_CRF,
    LONG_PROXY_DURATION_SECONDS,
    LONG_PROXY_MAX_WIDTH,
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

    async def slow_transcode(
        source: Path,
        target: Path,
        *,
        threads: str | None = None,
        **_kwargs: object,
    ) -> None:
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


async def test_schedule_warm_builds_low_priority_proxy_for_long_clip(tmp_path: Path) -> None:
    src = _make_hevc_clip(tmp_path / "manual_30m.mp4", duration_seconds=2)
    transcoder = ClipTranscoder(cache_dir=tmp_path / "cache")
    captured: dict[str, object] = {}

    async def fake_ensure_h264(
        source: Path,
        clip_id: str,
        *,
        threads: str | None = None,
        max_width: int = 1280,
        crf: int = 26,
        low_priority: bool = False,
    ) -> Path:
        captured.update(
            {
                "clip_id": clip_id,
                "threads": threads,
                "max_width": max_width,
                "crf": crf,
                "low_priority": low_priority,
            }
        )
        return tmp_path / "cache" / f"{clip_id}.mp4"

    transcoder.ensure_h264 = fake_ensure_h264  # type: ignore[method-assign]

    transcoder.schedule_warm(
        src,
        "manual_30m",
        duration_seconds=LONG_PROXY_DURATION_SECONDS + 1620.0,
    )
    assert "manual_30m" in transcoder._warm_tasks
    await transcoder._warm_tasks["manual_30m"]

    assert captured == {
        "clip_id": "manual_30m",
        "threads": "1",
        "max_width": LONG_PROXY_MAX_WIDTH,
        "crf": LONG_PROXY_CRF,
        "low_priority": True,
    }
    await transcoder.close()


async def test_transcode_low_priority_proxy_produces_seekable_h264_mp4(tmp_path: Path) -> None:
    src = _make_hevc_clip(tmp_path / "proxy_src.mp4", duration_seconds=2)
    transcoder = ClipTranscoder(cache_dir=tmp_path / "cache")

    proxy = await transcoder.ensure_h264(
        src,
        "proxy_src",
        threads="1",
        max_width=LONG_PROXY_MAX_WIDTH,
        crf=LONG_PROXY_CRF,
        low_priority=True,
    )

    assert proxy.is_file() and proxy.stat().st_size > 0
    assert transcoder.cached_path_if_fresh(src, "proxy_src") == proxy
    await transcoder.close()


async def test_clip_transcoder_defaults_to_single_concurrent_slot(tmp_path: Path) -> None:
    transcoder = ClipTranscoder(cache_dir=tmp_path / "cache")
    assert transcoder._slots._value == 1
    await transcoder.close()


async def test_prune_idle_hls_evicts_expired_sessions_and_keeps_recent(tmp_path: Path) -> None:
    from ipcamera.infrastructure.clip_transcoder import _HLS_IDLE_TTL_SECONDS, _HlsSession

    transcoder = ClipTranscoder(cache_dir=tmp_path / "cache")
    old_dir = tmp_path / "cache" / "hls" / "old_clip"
    fresh_dir = tmp_path / "cache" / "hls" / "fresh_clip"
    old_dir.mkdir(parents=True)
    fresh_dir.mkdir(parents=True)

    async def _done_proc() -> asyncio.subprocess.Process:
        proc = await asyncio.create_subprocess_exec("true")
        await proc.wait()
        return proc

    class _NoopStderr:
        async def close(self) -> None:
            return None

    transcoder._hls_sessions["old_clip"] = _HlsSession(
        clip_id="old_clip",
        work_dir=old_dir,
        playlist_path=old_dir / "index.m3u8",
        process=await _done_proc(),
        stderr=_NoopStderr(),  # type: ignore[arg-type]
        last_access=100.0,
    )
    transcoder._hls_sessions["fresh_clip"] = _HlsSession(
        clip_id="fresh_clip",
        work_dir=fresh_dir,
        playlist_path=fresh_dir / "index.m3u8",
        process=await _done_proc(),
        stderr=_NoopStderr(),  # type: ignore[arg-type]
        last_access=100.0 + _HLS_IDLE_TTL_SECONDS - 10.0,
    )

    evicted = await transcoder.prune_idle_hls(now=100.0 + _HLS_IDLE_TTL_SECONDS + 1.0)

    assert evicted == 1
    assert "old_clip" not in transcoder._hls_sessions
    assert not old_dir.exists()
    assert "fresh_clip" in transcoder._hls_sessions
    assert fresh_dir.exists()
    await transcoder.close()


async def test_low_priority_prefix_uses_nice_and_ionice_when_available(
    monkeypatch: object,
) -> None:
    import pytest

    from ipcamera.infrastructure.clip_transcoder import _low_priority_prefix

    assert isinstance(monkeypatch, pytest.MonkeyPatch)
    monkeypatch.setattr(
        "ipcamera.infrastructure.clip_transcoder.shutil.which",
        lambda cmd: f"/usr/bin/{cmd}" if cmd in {"nice", "ionice"} else None,
    )
    assert _low_priority_prefix(True) == ["ionice", "-c", "3", "nice", "-n", "10", "ffmpeg"]
    assert _low_priority_prefix(False) == ["ffmpeg"]


async def test_audio_transcode_args_copies_aac_and_encodes_others(
    tmp_path: Path,
    monkeypatch: object,
) -> None:
    import pytest

    assert isinstance(monkeypatch, pytest.MonkeyPatch)

    async def _aac(_path: Path) -> tuple[str | None, str | None]:
        return ("hevc", "aac")

    async def _mulaw(_path: Path) -> tuple[str | None, str | None]:
        return ("hevc", "pcm_mulaw")

    monkeypatch.setattr("ipcamera.infrastructure.clip_transcoder.probe_media_codecs", _aac)
    assert await ClipTranscoder._audio_transcode_args(tmp_path / "a.mp4") == ["-c:a", "copy"]

    monkeypatch.setattr("ipcamera.infrastructure.clip_transcoder.probe_media_codecs", _mulaw)
    assert await ClipTranscoder._audio_transcode_args(tmp_path / "b.mp4") == [
        "-c:a",
        "aac",
        "-b:a",
        "96k",
    ]


async def test_prune_cache_keeps_newest_source_recordings_after_late_backfill(
    tmp_path: Path,
) -> None:
    import os

    cache_dir = tmp_path / "cache"
    newer_src = _make_hevc_clip(tmp_path / "newer.mp4", duration_seconds=2)
    older_src = _make_hevc_clip(tmp_path / "older.mp4", duration_seconds=2)

    os.utime(older_src, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    os.utime(newer_src, ns=(1_700_001_000_000_000_000, 1_700_001_000_000_000_000))

    transcoder = ClipTranscoder(cache_dir=cache_dir, max_cached_clips=1)
    # Transcode newer first, then backfill older later.
    newer_proxy = await transcoder.ensure_h264(newer_src, "newer")
    assert newer_proxy.is_file()
    assert transcoder.cached_path_if_fresh(newer_src, "newer") is not None

    await transcoder.ensure_h264(older_src, "older")

    assert (cache_dir / "newer.mp4").is_file()
    assert transcoder.cached_path_if_fresh(newer_src, "newer") is not None
    assert not (cache_dir / "older.mp4").exists()
    await transcoder.close()
