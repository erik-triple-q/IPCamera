"""Unit tests for PCM16 dBFS conversion."""

import struct

from ipcamera.application.audio_math import pcm16_to_dbfs


def test_silence_returns_floor_dbfs() -> None:
    pcm = struct.pack("<4h", 0, 0, 0, 0)
    rms, peak = pcm16_to_dbfs(pcm)
    assert rms == -90.0
    assert peak == -90.0


def test_empty_bytes_returns_floor_dbfs() -> None:
    rms, peak = pcm16_to_dbfs(b"")
    assert rms == -90.0
    assert peak == -90.0


def test_full_scale_square_wave_is_near_zero_dbfs() -> None:
    pcm = struct.pack("<4h", 32767, -32767, 32767, -32767)
    rms, peak = pcm16_to_dbfs(pcm)
    assert -0.1 < rms <= 0.0
    assert -0.1 < peak <= 0.0


def test_odd_length_and_negative_full_scale_pcm16() -> None:
    pcm = struct.pack("<2h", -32768, 0) + b"\x7f"
    rms, peak = pcm16_to_dbfs(pcm)
    assert peak == 0.0
    assert -3.1 < rms < -2.9
