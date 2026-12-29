"""Detection of a usable hardware H.264 encoder for go2rtc's browser transcode fallback."""

import asyncio
import contextlib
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


def find_usable_hw_encoder(
    encoders_output: str,
    platform: str,
    device_exists: Callable[[str], bool],
) -> str | None:
    """Return the first listed hardware H.264 encoder whose platform and device exist.

    ffmpeg builds often include encoder wrappers without the hardware behind them
    (e.g. v4l2m2m on a Raspberry Pi 5, or vaapi in a container without /dev/dri).
    """
    listed = {parts[1] for line in encoders_output.splitlines() if len(parts := line.split()) >= 2}
    for encoder, (required_platform, device) in _HW_ENCODERS.items():
        if encoder not in listed or not platform.startswith(required_platform):
            continue
        if device is None or device_exists(device):
            return encoder
    return None


def has_usable_hw_encoder(
    encoders_output: str,
    platform: str,
    device_exists: Callable[[str], bool],
) -> bool:
    """Return True when ffmpeg lists a hardware H.264 encoder whose device is present."""
    return find_usable_hw_encoder(encoders_output, platform, device_exists) is not None


def _build_probe_encode_cmd(encoder: str) -> list[str]:
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error"]
    if encoder == "h264_vaapi":
        cmd.extend(["-vaapi_device", "/dev/dri/renderD128"])
    cmd.extend(["-f", "lavfi", "-i", "color=c=black:s=160x120:d=0.1"])
    if encoder == "h264_vaapi":
        cmd.extend(["-vf", "format=nv12,hwupload"])
    cmd.extend(["-frames:v", "1", "-c:v", encoder, "-f", "null", "-"])
    return cmd


async def detect_hardware_encoding() -> bool:
    """Probe the local ffmpeg build and devices with a 1-frame hardware encode."""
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
    encoder = find_usable_hw_encoder(
        stdout.decode(errors="replace"),
        sys.platform,
        lambda device: Path(device).exists(),
    )
    if encoder is None:
        logger.info("Hardware H.264 encoder for browser fallback: no")
        return False
    try:
        probe = await asyncio.create_subprocess_exec(
            *_build_probe_encode_cmd(encoder),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            await asyncio.wait_for(probe.communicate(), timeout=5.0)
        except TimeoutError:
            probe.kill()
            with contextlib.suppress(ProcessLookupError):
                await probe.wait()
            logger.warning("Hardware encoder probe timed out for %s; using software", encoder)
            return False
    except OSError:
        logger.warning("Hardware encoder probe failed to start for %s; using software", encoder)
        return False
    usable = probe.returncode == 0
    logger.info(
        "Hardware H.264 encoder for browser fallback: %s",
        encoder if usable else f"no ({encoder} probe failed)",
    )
    return usable
