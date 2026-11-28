"""Detection of a usable hardware H.264 encoder for go2rtc's browser transcode fallback."""

import asyncio
import logging
import sys
from collections.abc import Callable
from pathlib import Path

logger = logging.getLogger(__name__)

# encoder name -> (required platform prefix, device node that must exist or None)
_HW_ENCODERS: dict[str, tuple[str, str | None]] = {
    "h264_videotoolbox": ("darwin", None),
    "h264_vaapi": ("linux", "/dev/dri/renderD128"),
    "h264_v4l2m2m": ("linux", "/dev/video11"),
    "h264_nvenc": ("linux", "/dev/nvidia0"),
}


def has_usable_hw_encoder(
    encoders_output: str,
    platform: str,
    device_exists: Callable[[str], bool],
) -> bool:
    """Return True when ffmpeg lists a hardware H.264 encoder whose device is present.

    ffmpeg builds often include encoder wrappers without the hardware behind them
    (e.g. v4l2m2m on a Raspberry Pi 5, or vaapi in a container without /dev/dri).
    """
    listed = {parts[1] for line in encoders_output.splitlines() if len(parts := line.split()) >= 2}
    for encoder, (required_platform, device) in _HW_ENCODERS.items():
        if encoder not in listed or not platform.startswith(required_platform):
            continue
        if device is None or device_exists(device):
            return True
    return False


async def detect_hardware_encoding() -> bool:
    """Probe the local ffmpeg build and devices for a usable hardware H.264 encoder."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-hide_banner",
            "-encoders",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=10.0)
    except OSError, TimeoutError:
        logger.warning("Could not query ffmpeg encoders; using software transcode")
        return False
    usable = has_usable_hw_encoder(
        stdout.decode(errors="replace"),
        sys.platform,
        lambda device: Path(device).exists(),
    )
    logger.info("Hardware H.264 encoder for browser fallback: %s", "yes" if usable else "no")
    return usable
