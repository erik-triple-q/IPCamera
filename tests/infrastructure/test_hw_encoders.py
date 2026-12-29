"""Tests for hardware H.264 encoder detection."""

from ipcamera.infrastructure.hw_encoders import has_usable_hw_encoder

_ENCODERS = """
 V....D libx264              libx264 H.264 / AVC / MPEG-4 AVC (codec h264)
 V....D h264_v4l2m2m         V4L2 mem2mem H.264 encoder wrapper (codec h264)
 V....D h264_vaapi           H.264/AVC (VAAPI) (codec h264)
 V....D h264_videotoolbox    VideoToolbox H.264 Encoder (codec h264)
"""


def test_videotoolbox_is_usable_on_macos() -> None:
    assert has_usable_hw_encoder(_ENCODERS, platform="darwin", device_exists=lambda _: False)


def test_vaapi_requires_render_node() -> None:
    linux = "\n".join(line for line in _ENCODERS.splitlines() if "videotoolbox" not in line)

    assert has_usable_hw_encoder(
        linux, platform="linux", device_exists=lambda p: p == "/dev/dri/renderD128"
    )
    assert not has_usable_hw_encoder(linux, platform="linux", device_exists=lambda _: False)


def test_v4l2m2m_requires_encoder_device() -> None:
    pi = " V....D h264_v4l2m2m         V4L2 mem2mem H.264 encoder wrapper (codec h264)"

    assert has_usable_hw_encoder(pi, platform="linux", device_exists=lambda p: p == "/dev/video11")
    # Raspberry Pi 5 ships the wrapper but has no H.264 encoder block.
    assert not has_usable_hw_encoder(pi, platform="linux", device_exists=lambda _: False)


def test_software_only_build_has_no_hw_encoder() -> None:
    sw = " V....D libx264              libx264 H.264 / AVC / MPEG-4 AVC (codec h264)"

    assert not has_usable_hw_encoder(sw, platform="linux", device_exists=lambda _: True)


def test_find_usable_hw_encoder_returns_encoder_name() -> None:
    from ipcamera.infrastructure.hw_encoders import find_usable_hw_encoder

    assert (
        find_usable_hw_encoder(_ENCODERS, platform="darwin", device_exists=lambda _: False)
        == "h264_videotoolbox"
    )
    linux = "\n".join(line for line in _ENCODERS.splitlines() if "videotoolbox" not in line)
    assert (
        find_usable_hw_encoder(
            linux, platform="linux", device_exists=lambda p: p == "/dev/dri/renderD128"
        )
        == "h264_vaapi"
    )
    assert find_usable_hw_encoder(linux, platform="linux", device_exists=lambda _: False) is None


async def test_detect_hardware_encoding_rejects_encoder_when_null_encode_fails(
    monkeypatch: object,
) -> None:
    import pytest

    from ipcamera.infrastructure.hw_encoders import (
        _build_probe_encode_cmd,
        detect_hardware_encoding,
    )

    assert isinstance(monkeypatch, pytest.MonkeyPatch)
    vaapi_cmd = _build_probe_encode_cmd("h264_vaapi")
    assert "-vaapi_device" in vaapi_cmd
    assert "/dev/dri/renderD128" in vaapi_cmd
    assert "format=nv12,hwupload" in vaapi_cmd

    calls: list[tuple[str, ...]] = []

    class _FakeProc:
        def __init__(self, rc: int, out: bytes = b"") -> None:
            self.returncode = rc
            self._out = out

        async def communicate(self) -> tuple[bytes, bytes]:
            return self._out, b""

        def kill(self) -> None:
            return None

    async def _fake_exec(*cmd: str, **_kwargs: object) -> _FakeProc:
        calls.append(cmd)
        if "-encoders" in cmd:
            return _FakeProc(0, _ENCODERS.encode())
        return _FakeProc(1, b"")

    monkeypatch.setattr(
        "ipcamera.infrastructure.hw_encoders.asyncio.create_subprocess_exec", _fake_exec
    )
    monkeypatch.setattr("ipcamera.infrastructure.hw_encoders.sys.platform", "darwin")

    assert await detect_hardware_encoding() is False
    assert any("-frames:v" in c for c in calls)
