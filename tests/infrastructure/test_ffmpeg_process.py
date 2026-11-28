"""Tests for long-running ffmpeg subprocess helpers."""

import asyncio
import sys

from ipcamera.infrastructure.ffmpeg_process import StderrTail, rtsp_input_args

_NOISY_CHILD = (
    "import sys\n"
    "for i in range(4000):\n"
    "    sys.stderr.write(f'line {i} ' + 'x' * 60 + '\\n')\n"
    "sys.stderr.flush()\n"
)


async def test_stderr_tail_drains_pipe_so_noisy_process_cannot_block() -> None:
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        _NOISY_CHILD,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    tail = StderrTail(proc, label="noisy")

    returncode = await asyncio.wait_for(proc.wait(), timeout=10.0)
    await tail.close()

    assert returncode == 0
    assert tail.lines()[-1].startswith("line 3999")
    assert len(tail.lines()) <= 20


def test_rtsp_input_args_sets_tcp_and_socket_timeout() -> None:
    args = rtsp_input_args("rtsp://127.0.0.1:8554/cam1")

    assert args[-2:] == ["-i", "rtsp://127.0.0.1:8554/cam1"]
    assert args[args.index("-rtsp_transport") + 1] == "tcp"
    assert args[args.index("-timeout") + 1] == "10000000"
