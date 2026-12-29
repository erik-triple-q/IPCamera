"""FFmpeg-based PCM16 audio stream reader tapping from go2rtc RTSP relay."""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator

from ipcamera.infrastructure.ffmpeg_process import StderrTail, rtsp_input_args

logger = logging.getLogger(__name__)

_CHUNK_BYTES = 3200  # 100 ms of 16 kHz mono 16-bit PCM
_SPEECH_BANDPASS_FILTER = "highpass=f=300,lowpass=f=3400"


def build_pcm_ffmpeg_command(rtsp_url: str, *, speech_bandpass: bool = False) -> list[str]:
    """Build ffmpeg arguments to decode an RTSP audio stream to 16 kHz mono PCM16."""
    input_args = rtsp_input_args(rtsp_url)
    input_idx = input_args.index("-i")
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        *input_args[:input_idx],
        "-allowed_media_types",
        "audio",
        *input_args[input_idx:],
        "-vn",
    ]
    if speech_bandpass:
        cmd.extend(["-af", _SPEECH_BANDPASS_FILTER])
    cmd.extend(["-ac", "1", "-ar", "16000", "-f", "s16le", "pipe:1"])
    return cmd


class FfmpegAudioSource:
    """Reads raw PCM16 mono 16kHz audio from a camera via go2rtc's local RTSP relay."""

    def __init__(self, rtsp_host: str = "127.0.0.1", rtsp_port: int = 8554) -> None:
        self._rtsp_host = rtsp_host
        self._rtsp_port = rtsp_port

    async def stream_pcm(
        self,
        camera_id: str,
        *,
        speech_bandpass: bool = False,
    ) -> AsyncIterator[bytes]:
        """Spawn ffmpeg and yield 100ms PCM16 chunks until the stream ends."""
        rtsp_url = f"rtsp://{self._rtsp_host}:{self._rtsp_port}/{camera_id}"
        cmd = build_pcm_ffmpeg_command(rtsp_url, speech_bandpass=speech_bandpass)
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        assert proc.stdout is not None
        stderr = StderrTail(proc, f"audio-{camera_id}")
        try:
            while True:
                chunk = await proc.stdout.readexactly(_CHUNK_BYTES)
                yield chunk
        except asyncio.IncompleteReadError:
            await proc.wait()
            await stderr.close()
            logger.warning("ffmpeg audio exited for %s: %s", camera_id, stderr.summary())
        finally:
            if proc.returncode is None:
                proc.terminate()
                with contextlib.suppress(ProcessLookupError):
                    await proc.wait()
            await stderr.close()
