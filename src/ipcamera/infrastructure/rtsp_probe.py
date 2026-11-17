"""Lightweight RTSP stream probe using ffprobe."""

import asyncio
import contextlib
import json
import re
from dataclasses import dataclass

_RTSP_CRED_RE = re.compile(r"rtsp://[^@\s]+@")


@dataclass(frozen=True, slots=True)
class ProbeResult:
    """Outcome of testing an RTSP camera connection."""

    ok: bool
    detail: str
    is_hevc: bool = False


async def probe_rtsp_stream(rtsp_url: str, timeout_seconds: float = 5.0) -> ProbeResult:
    """Run ffprobe against an RTSP URL and summarize detected streams."""
    proc = await asyncio.create_subprocess_exec(
        "ffprobe",
        "-v",
        "error",
        "-rtsp_transport",
        "tcp",
        "-show_entries",
        "stream=codec_type,codec_name,width,height",
        "-of",
        "json",
        rtsp_url,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_seconds)
    except TimeoutError:
        proc.kill()
        with contextlib.suppress(ProcessLookupError):
            await proc.wait()
        return ProbeResult(ok=False, detail=f"Timeout na {timeout_seconds:.0f}s")

    if proc.returncode != 0:
        err_msg = stderr.decode(errors="replace").strip().splitlines()
        raw_summary = err_msg[-1] if err_msg else f"ffprobe exit {proc.returncode}"
        summary = _RTSP_CRED_RE.sub("rtsp://***@", raw_summary)
        return ProbeResult(ok=False, detail=summary)

    data = json.loads(stdout.decode(errors="replace") or "{}")
    streams = data.get("streams", [])
    parts: list[str] = []
    is_hevc = False
    for stream in streams:
        kind = stream.get("codec_type", "stream")
        codec = str(stream.get("codec_name", "?"))
        if kind == "video" and codec.lower() in {"hevc", "h265"}:
            is_hevc = True
        if kind == "video" and stream.get("width") and stream.get("height"):
            parts.append(f"video: {codec} {stream['width']}x{stream['height']}")
        else:
            parts.append(f"{kind}: {codec}")

    detail = f"Verbonden ({', '.join(parts)})" if parts else "Verbonden (geen streams)"
    return ProbeResult(ok=True, detail=detail, is_hevc=is_hevc)
