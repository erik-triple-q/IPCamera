"""Tests for summarizing ffprobe output of a camera stream."""

from typing import Any

from ipcamera.infrastructure.rtsp_probe import summarize_probe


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
