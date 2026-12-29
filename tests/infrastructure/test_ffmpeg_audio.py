"""Unit tests for FFmpeg PCM audio command construction."""

from ipcamera.infrastructure.ffmpeg_audio import build_pcm_ffmpeg_command


def test_build_pcm_command_without_bandpass_has_no_audio_filter() -> None:
    cmd = build_pcm_ffmpeg_command("rtsp://127.0.0.1:8554/cam1", speech_bandpass=False)
    assert "-af" not in cmd
    assert cmd[-2:] == ["s16le", "pipe:1"]


def test_build_pcm_command_with_speech_bandpass_adds_highpass_and_lowpass() -> None:
    cmd = build_pcm_ffmpeg_command("rtsp://127.0.0.1:8554/cam1", speech_bandpass=True)
    af_idx = cmd.index("-af")
    assert cmd[af_idx + 1] == "highpass=f=300,lowpass=f=3400"
    assert "-ar" in cmd
    assert "16000" in cmd


def test_build_pcm_command_requests_only_audio_media_before_input() -> None:
    cmd = build_pcm_ffmpeg_command("rtsp://127.0.0.1:8554/cam1", speech_bandpass=False)
    media_idx = cmd.index("-allowed_media_types")
    input_idx = cmd.index("-i")
    assert cmd[media_idx + 1] == "audio"
    assert media_idx < input_idx
