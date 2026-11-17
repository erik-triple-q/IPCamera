"""FFmpeg-based PCM16 audio stream reader tapping from go2rtc RTSP relay."""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator

logger = logging.getLogger(__name__)

_CHUNK_BYTES = 3200  # 100 ms of 16 kHz mono 16-bit PCM


class FfmpegAudioSource:
    """Reads raw PCM16 mono 16kHz audio from a camera via go2rtc's local RTSP relay."""

    def __init__(self, rtsp_host: str = "127.0.0.1", rtsp_port: int = 8554) -> None:
        self._rtsp_host = rtsp_host
        self._rtsp_port = rtsp_port

    async def stream_pcm(self, camera_id: str) -> AsyncIterator[bytes]:
        """Spawn ffmpeg and yield 100ms PCM16 chunks until the stream ends."""
        rtsp_url = f"rtsp://{self._rtsp_host}:{self._rtsp_port}/{camera_id}"
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-rtsp_transport",
            "tcp",
            "-i",
            rtsp_url,
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "s16le",
            "pipe:1",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        assert proc.stdout is not None
        try:
            while True:
                chunk = await proc.stdout.readexactly(_CHUNK_BYTES)
                yield chunk
        except asyncio.IncompleteReadError:
            stderr = b""
            if proc.stderr is not None:
                stderr = await proc.stderr.read()
            if stderr:
                logger.warning("ffmpeg audio exited for %s: %s", camera_id, stderr.decode().strip())
        finally:
            if proc.returncode is None:
                proc.terminate()
                with contextlib.suppress(ProcessLookupError):
                    await proc.wait()
