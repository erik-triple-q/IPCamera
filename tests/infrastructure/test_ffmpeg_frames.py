"""Unit tests for persistent low-FPS ffmpeg mpjpeg frame reader."""

import asyncio
import io
import shutil

import pytest
from PIL import Image

from ipcamera.infrastructure.ffmpeg_frames import (
    build_frame_ffmpeg_command,
    read_mpjpeg_frame,
)


def _make_jpeg(color: tuple[int, int, int], size: tuple[int, int] = (32, 24)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color=color).save(buf, format="JPEG")
    return buf.getvalue()


def _mpjpeg_part(jpeg: bytes, *, header_name: str = "Content-length") -> bytes:
    return (
        b"--ffmpeg\r\n"
        b"Content-type: image/jpeg\r\n"
        + f"{header_name}: {len(jpeg)}\r\n\r\n".encode("ascii")
        + jpeg
    )


def test_build_frame_ffmpeg_command_sets_fps_scale_threads_and_mpjpeg() -> None:
    cmd = build_frame_ffmpeg_command(
        "rtsp://127.0.0.1:8554/cam1_sub",
        poll_interval_seconds=2.0,
    )
    assert cmd[0] == "ffmpeg"
    assert "-rtsp_transport" in cmd
    assert cmd[cmd.index("-rtsp_transport") + 1] == "tcp"
    assert "-allowed_media_types" in cmd
    assert cmd[cmd.index("-allowed_media_types") + 1] == "video"
    assert "-an" in cmd
    assert cmd[cmd.index("-vf") + 1] == "fps=0.5,scale='min(640,iw)':-2,format=yuv420p"
    assert "-strict" in cmd
    assert cmd[cmd.index("-strict") + 1] == "-1"
    assert "-q:v" in cmd
    assert cmd[cmd.index("-q:v") + 1] == "5"
    assert "-f" in cmd
    assert cmd[cmd.index("-f") + 1] == "mpjpeg"
    assert cmd[-1] == "pipe:1"
    thread_values = [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "-threads"]
    assert thread_values == ["1", "1"]


async def test_read_mpjpeg_frame_parses_multiple_frames_and_eof_boundary() -> None:
    frame_a = _make_jpeg((10, 20, 30))
    frame_b = _make_jpeg((200, 100, 50))
    payload = (
        _mpjpeg_part(frame_a)
        + _mpjpeg_part(frame_b, header_name="content-length")
        + b"--ffmpeg\r\n"
    )
    reader = asyncio.StreamReader()
    for i in range(0, len(payload), 17):
        reader.feed_data(payload[i : i + 17])
    reader.feed_eof()

    assert await read_mpjpeg_frame(reader) == frame_a
    assert await read_mpjpeg_frame(reader) == frame_b
    assert await read_mpjpeg_frame(reader) is None


async def test_read_mpjpeg_frame_rejects_oversized_and_invalid_frames() -> None:
    oversized = asyncio.StreamReader()
    oversized.feed_data(
        b"--ffmpeg\r\nContent-type: image/jpeg\r\nContent-length: 999\r\n\r\n" + b"\xff\xd8"
    )
    oversized.feed_eof()
    with pytest.raises(ValueError, match="exceeds"):
        await read_mpjpeg_frame(oversized, max_bytes=128)

    missing_len = asyncio.StreamReader()
    missing_len.feed_data(b"--ffmpeg\r\nContent-type: image/jpeg\r\n\r\n\xff\xd8")
    missing_len.feed_eof()
    with pytest.raises(ValueError, match="Content-Length"):
        await read_mpjpeg_frame(missing_len)

    bad_magic = asyncio.StreamReader()
    bad_magic.feed_data(b"--ffmpeg\r\nContent-type: image/jpeg\r\nContent-length: 4\r\n\r\nNOPE")
    bad_magic.feed_eof()
    with pytest.raises(ValueError, match="JPEG"):
        await read_mpjpeg_frame(bad_magic)


async def test_read_mpjpeg_frame_with_real_ffmpeg_lavfi() -> None:
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not available")
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=s=1280x720:r=5:d=2",
        "-an",
        "-vf",
        "fps=1,scale='min(640,iw)':-2,format=yuv420p",
        "-strict",
        "-1",
        "-q:v",
        "5",
        "-threads",
        "1",
        "-f",
        "mpjpeg",
        "pipe:1",
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    assert proc.stdout is not None
    frames: list[bytes] = []
    try:
        while (frame := await read_mpjpeg_frame(proc.stdout)) is not None:
            frames.append(frame)
    finally:
        await proc.wait()

    assert len(frames) >= 1
    with Image.open(io.BytesIO(frames[0])) as img:
        assert img.width == 640
