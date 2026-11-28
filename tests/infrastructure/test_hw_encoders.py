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
