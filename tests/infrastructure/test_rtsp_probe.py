"""Tests for summarizing ffprobe output of a camera stream."""

import asyncio
from typing import Any

from pytest import MonkeyPatch

from ipcamera.infrastructure import rtsp_probe as probe_module
from ipcamera.infrastructure.rtsp_probe import (
    probe_rtsp_stream,
    redact_rtsp_credentials,
    summarize_probe,
)


def _probe(gop_seconds: float, *, codec: str = "hevc", audio: str = "aac") -> dict[str, Any]:
    packets: list[dict[str, str]] = []
    t = 0.0
    while t < 7.0:
        flags = "K__" if abs((t / gop_seconds) - round(t / gop_seconds)) < 1e-6 else "___"
        packets.append({"stream_index": "0", "pts_time": f"{t:.3f}", "flags": flags})
        packets.append({"stream_index": "1", "pts_time": f"{t:.3f}", "flags": "K__"})
        t = round(t + 0.25, 3)
    return {
        "streams": [
            {
                "index": 0,
                "codec_type": "video",
                "codec_name": codec,
                "width": 2560,
                "height": 1440,
                "avg_frame_rate": "15/1",
            },
            {"index": 1, "codec_type": "audio", "codec_name": audio, "sample_rate": "16000"},
        ],
        "packets": packets,
    }


def test_summarize_probe_reports_video_codec_resolution_fps_and_keyframe_interval() -> None:
    result = summarize_probe(_probe(gop_seconds=2.0))

    assert result.ok
    assert result.video_codec == "hevc"
    assert result.is_hevc
    assert (result.width, result.height) == (2560, 1440)
    assert result.fps == 15.0
    assert result.keyframe_interval_seconds == 2.0
    assert result.keyframe_warning is None
    assert result.recommended_audio_mode == "copy"


def test_summarize_probe_warns_about_long_keyframe_interval() -> None:
    result = summarize_probe(_probe(gop_seconds=5.0, codec="h264"))

    assert result.keyframe_interval_seconds == 5.0
    assert result.keyframe_warning is not None
    assert not result.is_hevc


def test_summarize_probe_without_enough_keyframes_leaves_interval_unknown() -> None:
    data = _probe(gop_seconds=2.0)
    data["packets"] = data["packets"][:3]

    assert summarize_probe(data).keyframe_interval_seconds is None


def test_summarize_probe_recommends_resample_for_g711_audio() -> None:
    result = summarize_probe(_probe(gop_seconds=2.0, audio="pcm_alaw"))

    assert result.recommended_audio_mode == "resample"
    assert result.audio_warning is not None
    assert "48 kHz" not in result.audio_warning


def test_credential_redaction_covers_rtsps_uppercase_and_at_in_password() -> None:
    assert (
        redact_rtsp_credentials("RTSPS://admin:p@ss@192.0.2.10:322/s1")
        == "rtsp://***@192.0.2.10:322/s1"
    )
    assert (
        redact_rtsp_credentials("rtsp://user:secret@192.0.2.10:554/s1")
        == "rtsp://***@192.0.2.10:554/s1"
    )
    assert (
        redact_rtsp_credentials("rtsp://192.0.2.10:554/a@b")
        == "rtsp://192.0.2.10:554/a@b"
    )


async def test_probe_rtsp_stream_blocks_loopback_without_spawning_ffprobe(
    monkeypatch: MonkeyPatch,
) -> None:
    async def fail_spawn(*args: object, **kwargs: object) -> object:
        raise AssertionError("ffprobe must not be spawned for blocked targets")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fail_spawn)

    res = await probe_rtsp_stream("rtsp://127.0.0.1:8554/cam")
    assert res.ok is False
    assert "not allowed" in res.detail.lower()

    bad = await probe_rtsp_stream("http://192.0.2.10:80/cam")
    assert bad.ok is False


async def test_probe_local_rtsp_stream_probes_loopback_go2rtc(
    monkeypatch: MonkeyPatch,
) -> None:
    seen: list[object] = []

    class FakeProc:
        returncode = 0

        async def communicate(self) -> tuple[bytes, bytes]:
            return (b'{"streams": []}', b"")

    async def fake_spawn(*args: object, **kwargs: object) -> FakeProc:
        seen.append(args)
        return FakeProc()

    monkeypatch.setattr(probe_module.asyncio, "create_subprocess_exec", fake_spawn)
    res = await probe_module.probe_local_rtsp_stream(8554, "cam_front")
    assert res.ok is True
    assert len(seen) == 1
    assert "rtsp://127.0.0.1:8554/cam_front" in seen[0]

    bad = await probe_module.probe_local_rtsp_stream(8554, "../evil")
    assert bad.ok is False
    assert len(seen) == 1
