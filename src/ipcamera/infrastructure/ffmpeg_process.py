"""Helpers shared by long-running ffmpeg subprocesses."""

import asyncio
import contextlib
import logging
from collections import deque
from pathlib import Path

logger = logging.getLogger(__name__)

_TAIL_LINES = 20
# Socket I/O timeout (µs): a stalled RTSP relay ends ffmpeg instead of hanging it forever.
_RTSP_TIMEOUT_US = "10000000"
_RTSP_INPUT_FLAGS = ("-fflags", "+genpts+discardcorrupt")


def rtsp_input_args(rtsp_url: str) -> list[str]:
    """Return ffmpeg input arguments for reading the local go2rtc RTSP relay robustly."""
    return [
        *_RTSP_INPUT_FLAGS,
        "-rtsp_transport",
        "tcp",
        "-timeout",
        _RTSP_TIMEOUT_US,
        "-i",
        rtsp_url,
    ]


async def hevc_tag_args(path: Path) -> list[str]:
    """Return ``-tag:v hvc1`` when ``path`` holds HEVC video.

    ffmpeg tags stream-copied HEVC as 'hev1', which Safari/iOS refuse to play.
    """
    return ["-tag:v", "hvc1"] if await probe_video_codec(path) == "hevc" else []


async def probe_video_codec(path: Path) -> str | None:
    """Return the codec name of the first video stream in ``path``, or None."""
    video_codec, _ = await probe_media_codecs(path)
    return video_codec


async def probe_media_codecs(path: Path) -> tuple[str | None, str | None]:
    """Return ``(video_codec, audio_codec)`` for the first video and audio stream in ``path``."""
    proc = await asyncio.create_subprocess_exec(
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "stream=codec_type,codec_name",
        "-of",
        "csv=p=0",
        str(path),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=10.0)
    except TimeoutError:
        proc.kill()
        return None, None
    video_codec: str | None = None
    audio_codec: str | None = None
    for line in stdout.decode(errors="replace").splitlines():
        parts = [p.strip().lower() for p in line.split(",")]
        if len(parts) < 2:
            continue
        codec, kind = parts[0], parts[1]
        if kind == "video" and video_codec is None and codec:
            video_codec = codec
        elif kind == "audio" and audio_codec is None and codec:
            audio_codec = codec
    return video_codec, audio_codec


class StderrTail:
    """Continuously drains a process' stderr and keeps the last lines for diagnostics.

    An undrained stderr pipe fills up (~64 KB) on noisy RTSP streams, after which ffmpeg
    blocks on its next log write and silently stops producing output.
    """

    def __init__(self, proc: asyncio.subprocess.Process, label: str) -> None:
        self._lines: deque[str] = deque(maxlen=_TAIL_LINES)
        self._label = label
        self._task = asyncio.create_task(self._drain(proc), name=f"stderr-{label}")

    def lines(self) -> list[str]:
        """Return the most recent stderr lines."""
        return list(self._lines)

    def summary(self) -> str:
        """Return the last stderr lines joined for a log message."""
        return " | ".join(self._lines) or "(no output)"

    async def close(self) -> None:
        """Wait for the drain to finish after the process exited (cancel if it lingers)."""
        try:
            await asyncio.wait_for(asyncio.shield(self._task), timeout=2.0)
        except TimeoutError:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _drain(self, proc: asyncio.subprocess.Process) -> None:
        if proc.stderr is None:
            return
        while line := await proc.stderr.readline():
            text = line.decode(errors="replace").strip()
            if text:
                self._lines.append(text)
