"""Lightweight RTSP stream probe using ffprobe."""

import asyncio
import contextlib
import json
import re
from dataclasses import dataclass
from typing import Literal

_RTSP_CRED_RE = re.compile(r"rtsp://[^@\s]+@")


@dataclass(frozen=True, slots=True)
class ProbeResult:
    """Outcome of testing an RTSP camera connection."""

    ok: bool
    detail: str
    is_hevc: bool = False
    audio_codec: str | None = None
    audio_sample_rate: int | None = None
    audio_warning: str | None = None
    recommended_audio_mode: Literal["copy", "resample"] = "resample"


async def probe_rtsp_stream(rtsp_url: str, timeout_seconds: float = 5.0) -> ProbeResult:
    """Run ffprobe against an RTSP URL and summarize detected streams."""
    proc = await asyncio.create_subprocess_exec(
        "ffprobe",
        "-v",
        "error",
        "-rtsp_transport",
        "tcp",
        "-show_entries",
        "stream=codec_type,codec_name,width,height,sample_rate",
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
    audio_codec: str | None = None
    audio_sample_rate: int | None = None
    audio_warning: str | None = None
    for stream in streams:
        kind = stream.get("codec_type", "stream")
        codec = str(stream.get("codec_name", "?"))
        if kind == "video" and codec.lower() in {"hevc", "h265"}:
            is_hevc = True
        if kind == "video" and stream.get("width") and stream.get("height"):
            parts.append(f"video: {codec} {stream['width']}x{stream['height']}")
        elif kind == "audio":
            audio_codec = codec
            raw_rate = stream.get("sample_rate")
            if raw_rate is not None:
                try:
                    audio_sample_rate = int(raw_rate)
                except (TypeError, ValueError):
                    audio_sample_rate = None
            rate_label = f" {audio_sample_rate}Hz" if audio_sample_rate else ""
            parts.append(f"audio: {codec}{rate_label}")
            if codec.lower().startswith("pcm_") or (
                audio_sample_rate is not None and audio_sample_rate < 16000
            ):
                audio_warning = (
                    "Lage audiokwaliteit (8 kHz/telefonie) — zet audio in de camera zelf "
                    "bij voorkeur op AAC; opname wordt nu opgeschaald naar 48 kHz AAC."
                )
        else:
            parts.append(f"{kind}: {codec}")

    recommended_audio_mode: Literal["copy", "resample"] = (
        "copy"
        if audio_codec is not None
        and audio_codec.lower() == "aac"
        and (audio_sample_rate is None or audio_sample_rate >= 16000)
        else "resample"
    )
    detail = f"Verbonden ({', '.join(parts)})" if parts else "Verbonden (geen streams)"
    return ProbeResult(
        ok=True,
        detail=detail,
        is_hevc=is_hevc,
        audio_codec=audio_codec,
        audio_sample_rate=audio_sample_rate,
        audio_warning=audio_warning,
        recommended_audio_mode=recommended_audio_mode,
    )
