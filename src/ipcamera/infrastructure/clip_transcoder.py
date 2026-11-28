"""On-demand H.264 transcode of HEVC clips for browsers that cannot decode HEVC."""

import asyncio
import contextlib
from collections.abc import AsyncIterator
from pathlib import Path

from ipcamera.infrastructure.ffmpeg_process import StderrTail

_CHUNK_BYTES = 65536


class ClipTranscoder:
    """Streams a fragmented H.264/AAC MP4 of a clip; limits concurrent CPU-heavy encodes."""

    def __init__(self, max_concurrent: int = 1) -> None:
        self._slots = asyncio.Semaphore(max_concurrent)

    async def stream_h264(self, source: Path) -> AsyncIterator[bytes]:
        """Yield the transcoded clip; the encoder is killed when the client disconnects."""
        async with self._slots:
            proc = await asyncio.create_subprocess_exec(
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(source),
                "-map",
                "0:v:0",
                "-map",
                "0:a?",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "26",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "96k",
                # Fragmented output can be streamed before the encode finishes.
                "-movflags",
                "frag_keyframe+empty_moov+default_base_moof",
                "-f",
                "mp4",
                "pipe:1",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stderr = StderrTail(proc, f"compat-{source.stem}")
            assert proc.stdout is not None
            try:
                while chunk := await proc.stdout.read(_CHUNK_BYTES):
                    yield chunk
            finally:
                if proc.returncode is None:
                    proc.kill()
                    with contextlib.suppress(ProcessLookupError):
                        await proc.wait()
                await stderr.close()
