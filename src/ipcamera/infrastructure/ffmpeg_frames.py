"""FFmpeg-based persistent low-FPS JPEG frame reader tapping go2rtc RTSP relay."""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator

from ipcamera.infrastructure.ffmpeg_process import StderrTail, rtsp_input_args

logger = logging.getLogger(__name__)

MAX_FRAME_BYTES = 4 * 1024 * 1024
_MAX_HEADER_LINES = 32
_MAX_WIDTH = 640
_MIN_POLL_INTERVAL_SECONDS = 0.2
_JPEG_SOI = b"\xff\xd8"
_TERMINATE_TIMEOUT_SECONDS = 3.0


def build_frame_ffmpeg_command(
    rtsp_url: str,
    *,
    poll_interval_seconds: float = 1.0,
    max_width: int = _MAX_WIDTH,
) -> list[str]:
    """Build ffmpeg arguments to emit scaled JPEG frames as an mpjpeg stream."""
    interval = max(_MIN_POLL_INTERVAL_SECONDS, poll_interval_seconds)
    fps = 1.0 / interval
    input_args = rtsp_input_args(rtsp_url)
    input_idx = input_args.index("-i")
    return [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        *input_args[:input_idx],
        "-threads",
        "1",
        "-allowed_media_types",
        "video",
        *input_args[input_idx:],
        "-an",
        "-vf",
        f"fps={fps:.6g},scale='min({max_width},iw)':-2,format=yuv420p",
        "-strict",
        "-1",
        "-q:v",
        "5",
        "-threads",
        "1",
        "-f",
        "mpjpeg",
        "pipe:1",
    ]


async def read_mpjpeg_frame(
    reader: asyncio.StreamReader,
    *,
    max_bytes: int = MAX_FRAME_BYTES,
) -> bytes | None:
    """Read one JPEG frame from an ffmpeg ``mpjpeg`` multipart stream.

    Returns ``None`` cleanly on EOF before a frame body. Raises ``ValueError`` on
    malformed headers, missing or oversized ``Content-Length``, or non-JPEG payloads.
    """
    content_length: int | None = None
    header_count = 0
    saw_headers = False

    while True:
        raw_line = await reader.readline()
        if not raw_line:
            return None
        line = raw_line.strip()
        if not line:
            if saw_headers:
                break
            continue
        if not saw_headers and line.startswith(b"--"):
            continue
        saw_headers = True
        header_count += 1
        if header_count > _MAX_HEADER_LINES:
            msg = "Too many mpjpeg header lines"
            raise ValueError(msg)
        if b":" not in line:
            continue
        name, _, value = line.partition(b":")
        if name.strip().lower() == b"content-length":
            try:
                content_length = int(value.strip())
            except ValueError as exc:
                msg = f"Invalid Content-Length header: {value!r}"
                raise ValueError(msg) from exc

    if content_length is None or content_length <= 0:
        msg = "Missing or non-positive Content-Length in mpjpeg frame"
        raise ValueError(msg)
    if content_length > max_bytes:
        msg = f"mpjpeg frame size {content_length} exceeds limit {max_bytes}"
        raise ValueError(msg)

    try:
        frame = await reader.readexactly(content_length)
    except asyncio.IncompleteReadError:
        return None
    if not frame.startswith(_JPEG_SOI):
        msg = "mpjpeg frame payload is not a valid JPEG"
        raise ValueError(msg)
    return frame


class FfmpegFrameSource:
    """Reads periodic scaled JPEG frames from go2rtc's local RTSP relay."""

    def __init__(
        self,
        rtsp_host: str = "127.0.0.1",
        rtsp_port: int = 8554,
        *,
        max_width: int = _MAX_WIDTH,
    ) -> None:
        self._rtsp_host = rtsp_host
        self._rtsp_port = rtsp_port
        self._max_width = max_width

    async def stream_frames(
        self,
        stream_name: str,
        *,
        poll_interval_seconds: float = 1.0,
    ) -> AsyncIterator[bytes]:
        """Spawn ffmpeg and yield JPEG frames until the stream ends or is cancelled."""
        rtsp_url = f"rtsp://{self._rtsp_host}:{self._rtsp_port}/{stream_name}"
        cmd = build_frame_ffmpeg_command(
            rtsp_url,
            poll_interval_seconds=poll_interval_seconds,
            max_width=self._max_width,
        )
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        assert proc.stdout is not None
        stderr = StderrTail(proc, f"vision-{stream_name}")
        try:
            while (frame := await read_mpjpeg_frame(proc.stdout)) is not None:
                yield frame
            await proc.wait()
            await stderr.close()
            logger.warning("ffmpeg vision exited for %s: %s", stream_name, stderr.summary())
        finally:
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=_TERMINATE_TIMEOUT_SECONDS)
                except TimeoutError:
                    with contextlib.suppress(ProcessLookupError):
                        proc.kill()
                    with contextlib.suppress(ProcessLookupError):
                        await proc.wait()
            await stderr.close()
