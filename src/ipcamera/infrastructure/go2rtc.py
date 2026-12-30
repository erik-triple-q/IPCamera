"""go2rtc configuration generator and HTTP/WebRTC proxy client."""

import contextlib
import logging
import os
import secrets
import stat
from pathlib import Path
from typing import Any, Literal

import httpx
import yaml

from ipcamera.domain.models import Camera

logger = logging.getLogger(__name__)

# Plain alias (not PEP 695 `type`): FastAPI must unwrap it to validate query parameters.
StreamQuality = Literal["main", "sub"]

_H264_SUFFIX = "_h264"
SNAPSHOT_TIMEOUT_SECONDS = 10.0


def browser_stream_name(cam: Camera, quality: StreamQuality = "main") -> str:
    """Return the go2rtc stream a browser viewer should consume.

    Cameras flagged ``transcode_h264`` always get the software H.264 transcode, because their
    native stream (e.g. some HEVC) fails in hardware decoders such as Apple VideoToolbox.
    """
    base = f"{cam.id}_sub" if quality == "sub" and cam.sub_rtsp_url else cam.id
    return f"{base}{_H264_SUFFIX}" if cam.transcode_h264 else base


def _forced_h264_streams(cam: Camera) -> dict[str, list[str]]:
    """Software-only H.264 browser streams; #hardware would also hardware-decode the source."""
    bases = [cam.id] + ([f"{cam.id}_sub"] if cam.sub_rtsp_url else [])
    return {
        f"{base}{_H264_SUFFIX}": [f"ffmpeg:{base}#video=h264", f"ffmpeg:{base}#audio=aac"]
        for base in bases
    }


def _camera_streams(
    cam: Camera,
    hardware_encoding: bool,
    rtsp_port: int = 8554,
) -> dict[str, list[str]]:
    """Return go2rtc sources per stream name for one camera.

    go2rtc gives every consumer the first source whose codecs it accepts: RTSP consumers
    (recorder, audio) always get the native main stream, a HEVC-capable browser gets HEVC,
    and only a browser without HEVC falls through to the sub stream or, as a last resort,
    an on-demand H.264 transcode (preferably of the small sub stream).

    go2rtc keeps probing sources until every browser track is matched, starting a transcode
    just to inspect it. The audio-only AAC source therefore precedes the video transcode:
    otherwise every connect to a G.711 camera launches the (slow) video transcode first.
    """
    h264 = "#video=h264#hardware" if hardware_encoding else "#video=h264"
    sub_name = f"{cam.id}_sub"
    streams: dict[str, list[str]] = {}
    if cam.sub_rtsp_url:
        main_sources = [
            cam.rtsp_url,
            f"rtsp://127.0.0.1:{rtsp_port}/{sub_name}",
            f"ffmpeg:{cam.id}#audio=aac",
            f"ffmpeg:{sub_name}{h264}",
        ]
        streams[sub_name] = [
            cam.sub_rtsp_url,
            f"ffmpeg:{sub_name}#audio=aac",
            f"ffmpeg:{sub_name}{h264}",
        ]
    else:
        main_sources = [cam.rtsp_url, f"ffmpeg:{cam.id}#audio=aac", f"ffmpeg:{cam.id}{h264}"]
    if cam.transcode_h264:
        streams.update(_forced_h264_streams(cam))
    return {cam.id: main_sources, **streams}


def build_go2rtc_config_yaml(
    cameras: list[Camera],
    rtsp_port: int = 8554,
    hardware_encoding: bool = False,
) -> str:
    """Render go2rtc YAML configuration for all enabled camera streams."""
    streams: dict[str, list[str]] = {}
    for cam in cameras:
        if cam.enabled:
            streams.update(_camera_streams(cam, hardware_encoding, rtsp_port))

    # go2rtc's API and RTSP relay have no authentication and expose camera credentials;
    # only the app (via its authenticated proxy) and local FFmpeg consumers may reach them.
    # WebRTC stays on all interfaces because browsers connect to it directly for media.
    payload: dict[str, Any] = {
        "api": {"listen": "127.0.0.1:1984"},
        "rtsp": {"listen": f"127.0.0.1:{rtsp_port}"},
        "webrtc": {"listen": ":8555"},
        "ffmpeg": {
            "h264": "-codec:v libx264 -g:v 30 -preset:v ultrafast -tune:v zerolatency -threads 2"
        },
        "streams": streams,
    }
    return yaml.safe_dump(payload, sort_keys=False)


def _tighten_config_mode(config_path: Path) -> None:
    o_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(config_path, o_flags)
    except OSError:
        return
    try:
        if stat.S_ISREG(os.fstat(fd).st_mode):
            with contextlib.suppress(OSError):
                os.fchmod(fd, 0o600)
    finally:
        os.close(fd)


def write_go2rtc_config(
    cameras: list[Camera],
    config_path: Path,
    rtsp_port: int = 8554,
    hardware_encoding: bool = False,
) -> bool:
    """Write go2rtc.yaml atomically (0o600) if changed; return True when updated."""
    rendered = build_go2rtc_config_yaml(cameras, rtsp_port, hardware_encoding)
    existing = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
    if rendered == existing:
        if config_path.exists():
            _tighten_config_mode(config_path)
        return False
    config_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = f".{config_path.name}.{os.getpid()}.{secrets.token_hex(6)}.tmp"
    tmp_path = config_path.with_name(tmp_name)
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(rendered.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, config_path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise
    return True


class Go2RtcClient:
    """Async client for go2rtc stream registration and WebRTC signaling."""

    def __init__(
        self,
        base_url: str,
        config_path: Path,
        rtsp_port: int = 8554,
        hardware_encoding: bool = False,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._config_path = config_path
        self._rtsp_port = rtsp_port
        self._hardware_encoding = hardware_encoding
        self._client: httpx.AsyncClient | None = None

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                limits=httpx.Limits(max_keepalive_connections=16, max_connections=32),
            )
        return self._client

    async def close(self) -> None:
        """Close the reusable HTTP client pool."""
        if self._client is not None:
            client, self._client = self._client, None
            if not client.is_closed:
                await client.aclose()

    def set_hardware_encoding(self, enabled: bool) -> None:
        """Use a hardware H.264 encoder for browser transcode fallbacks."""
        self._hardware_encoding = enabled

    async def sync_streams(self, cameras: list[Camera]) -> None:
        """Write go2rtc.yaml and restart go2rtc if streams changed."""
        changed = write_go2rtc_config(
            cameras, self._config_path, self._rtsp_port, self._hardware_encoding
        )
        if not changed:
            return
        try:
            resp = await self._get_client().post("/api/restart", timeout=5.0)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning(
                "Could not reload go2rtc after config update: %s", type(exc).__name__
            )

    async def webrtc_offer(self, camera_id: str, sdp_offer: str) -> str:
        """Forward a browser SDP offer to go2rtc and return the SDP answer."""
        resp = await self._get_client().post(
            "/api/webrtc",
            params={"src": camera_id},
            content=sdp_offer,
            headers={"Content-Type": "application/sdp"},
            timeout=10.0,
        )
        resp.raise_for_status()
        return resp.text

    def mp4_stream_url(self, camera_id: str) -> str:
        """Return go2rtc fMP4 stream URL for browser fallback playback."""
        return f"{self._base_url}/api/stream.mp4?src={camera_id}"

    async def fetch_snapshot(self, stream_name: str) -> bytes | None:
        """Fetch a single JPEG frame from go2rtc for vision object detection."""
        try:
            resp = await self._get_client().get(
                "/api/frame.jpeg",
                params={"src": stream_name},
                timeout=SNAPSHOT_TIMEOUT_SECONDS,
            )
            resp.raise_for_status()
            return resp.content
        except httpx.HTTPError as exc:
            logger.warning("go2rtc snapshot failed for %s: %s", stream_name, type(exc).__name__)
            return None

    async def hls_master(self, stream_name: str) -> httpx.Response:
        """Fetch the HLS master playlist for a stream via the pooled client."""
        resp = await self._get_client().get(
            "/api/stream.m3u8",
            params={"src": stream_name},
            timeout=35.0,
        )
        resp.raise_for_status()
        return resp

    async def hls_segment(self, subpath: str, params: dict[str, str]) -> httpx.Response:
        """Fetch an HLS playlist or segment via the pooled client."""
        resp = await self._get_client().get(
            f"/api/hls/{subpath}",
            params=params,
            timeout=35.0,
        )
        resp.raise_for_status()
        return resp
