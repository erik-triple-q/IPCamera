"""Lightweight RTSP stream probe using ffprobe."""

import asyncio
import contextlib
import itertools
import json
import re
import statistics
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit

from ipcamera.infrastructure.network_guard import OutboundTargetError, validate_outbound_host

_RTSP_CRED_RE = re.compile(r"rtsps?://[^\s/]+@", re.IGNORECASE)
_LOCAL_STREAM_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]*\Z")


def redact_rtsp_credentials(text: str) -> str:
    """Replace embedded rtsp:// or rtsps:// userinfo with '***'."""
    return _RTSP_CRED_RE.sub("rtsp://***@", text)


_PROBE_SECONDS = 7  # long enough to see two keyframes at a 3 s camera GOP
_MAX_KEYFRAME_INTERVAL_SECONDS = 4.0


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
    video_codec: str | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    keyframe_interval_seconds: float | None = None
    keyframe_warning: str | None = None


async def _run_ffprobe(rtsp_url: str, timeout_seconds: float) -> ProbeResult:
    proc = await asyncio.create_subprocess_exec(
        "ffprobe",
        "-v",
        "error",
        "-rtsp_transport",
        "tcp",
        "-read_intervals",
        f"%+{_PROBE_SECONDS}",
        "-show_entries",
        "stream=index,codec_type,codec_name,width,height,sample_rate,avg_frame_rate"
        ":packet=stream_index,pts_time,flags",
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
        return ProbeResult(ok=False, detail=redact_rtsp_credentials(raw_summary))

    return summarize_probe(json.loads(stdout.decode(errors="replace") or "{}"))


async def probe_rtsp_stream(
    rtsp_url: str,
    timeout_seconds: float = 12.0,
    *,
    allowed_loopback_ports: frozenset[int] = frozenset(),
) -> ProbeResult:
    """Validate target against SSRF policy and run ffprobe against an RTSP(S) URL."""
    try:
        parsed = urlsplit(rtsp_url)
        port = parsed.port
    except ValueError:
        return ProbeResult(ok=False, detail="Invalid RTSP URL")
    scheme = parsed.scheme.lower()
    if scheme not in {"rtsp", "rtsps"}:
        return ProbeResult(ok=False, detail="Unsupported RTSP URL scheme")
    host = parsed.hostname
    if not host:
        return ProbeResult(ok=False, detail="RTSP URL must include a hostname")
    effective_port = port if port is not None else (322 if scheme == "rtsps" else 554)
    try:
        await validate_outbound_host(
            host,
            effective_port,
            allowed_loopback_ports=allowed_loopback_ports,
        )
    except OutboundTargetError as exc:
        return ProbeResult(ok=False, detail=str(exc))

    return await _run_ffprobe(rtsp_url, timeout_seconds)


async def probe_local_rtsp_stream(
    rtsp_port: int,
    stream_name: str,
    timeout_seconds: float = 12.0,
) -> ProbeResult:
    """Run ffprobe against the trusted local go2rtc RTSP loopback endpoint."""
    if (
        not (1 <= rtsp_port <= 65535)
        or _LOCAL_STREAM_NAME_RE.fullmatch(stream_name) is None
    ):
        return ProbeResult(ok=False, detail="Invalid local RTSP target")
    return await _run_ffprobe(f"rtsp://127.0.0.1:{rtsp_port}/{stream_name}", timeout_seconds)


def summarize_probe(data: dict[str, Any]) -> ProbeResult:
    """Summarize ffprobe JSON (streams + packets) into codec, cadence and advice."""
    streams: list[dict[str, Any]] = data.get("streams", [])
    parts: list[str] = []
    video: dict[str, Any] | None = None
    audio_codec: str | None = None
    audio_sample_rate: int | None = None
    audio_warning: str | None = None
    for stream in streams:
        kind = stream.get("codec_type", "stream")
        codec = str(stream.get("codec_name", "?"))
        if kind == "video" and video is None:
            video = stream
            if stream.get("width") and stream.get("height"):
                parts.append(f"video: {codec} {stream['width']}x{stream['height']}")
        elif kind == "audio":
            audio_codec = codec
            audio_sample_rate = _int_or_none(stream.get("sample_rate"))
            rate_label = f" {audio_sample_rate}Hz" if audio_sample_rate else ""
            parts.append(f"audio: {codec}{rate_label}")
            if codec.lower().startswith("pcm_") or (
                audio_sample_rate is not None and audio_sample_rate < 16000
            ):
                audio_warning = (
                    "Lage audiokwaliteit (8 kHz/telefonie) — zet audio in de camera zelf "
                    "bij voorkeur op AAC; opname wordt automatisch naar AAC omgezet."
                )
        else:
            parts.append(f"{kind}: {codec}")

    video_codec = str(video["codec_name"]).lower() if video and video.get("codec_name") else None
    keyframe_interval = (
        _keyframe_interval(data.get("packets", []), int(video.get("index", 0)))
        if video is not None
        else None
    )
    keyframe_warning = (
        f"Keyframe-interval is {keyframe_interval:.1f}s — zet het I-frame-interval in de "
        "camera op ±2 s (bijv. 2× fps) voor een nauwkeurige pre-roll en snelle live-start."
        if keyframe_interval is not None and keyframe_interval > _MAX_KEYFRAME_INTERVAL_SECONDS
        else None
    )
    if keyframe_interval is not None:
        parts.append(f"keyframe elke {keyframe_interval:.1f}s")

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
        is_hevc=video_codec in {"hevc", "h265"},
        audio_codec=audio_codec,
        audio_sample_rate=audio_sample_rate,
        audio_warning=audio_warning,
        recommended_audio_mode=recommended_audio_mode,
        video_codec=video_codec,
        width=_int_or_none(video.get("width")) if video else None,
        height=_int_or_none(video.get("height")) if video else None,
        fps=_fps(video.get("avg_frame_rate")) if video else None,
        keyframe_interval_seconds=keyframe_interval,
        keyframe_warning=keyframe_warning,
    )


def _keyframe_interval(packets: list[dict[str, Any]], video_index: int) -> float | None:
    times = sorted(
        float(p["pts_time"])
        for p in packets
        if _int_or_none(p.get("stream_index")) == video_index
        and str(p.get("flags", "")).startswith("K")
        and p.get("pts_time") not in (None, "N/A")
    )
    gaps = [b - a for a, b in itertools.pairwise(times) if b > a]
    if not gaps:
        return None
    return round(statistics.median(gaps), 2)


def _fps(raw: object) -> float | None:
    if not isinstance(raw, str) or "/" not in raw:
        return None
    num, _, den = raw.partition("/")
    try:
        value = float(num) / float(den)
    except ValueError, ZeroDivisionError:
        return None
    return round(value, 2) if value > 0 else None


def _int_or_none(raw: object) -> int | None:
    try:
        return int(str(raw))
    except TypeError, ValueError:
        return None
