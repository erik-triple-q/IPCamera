"""go2rtc configuration generator and HTTP/WebRTC proxy client."""

import logging
from pathlib import Path
from typing import Any

import httpx
import yaml

from ipcamera.domain.models import Camera

logger = logging.getLogger(__name__)


def build_go2rtc_config_yaml(cameras: list[Camera], rtsp_port: int = 8554) -> str:
    """Render go2rtc YAML configuration for all enabled camera streams."""
    streams: dict[str, str] = {}
    for cam in cameras:
        if not cam.enabled:
            continue
        streams[cam.id] = cam.rtsp_url
        if cam.transcode_h264:
            streams[f"{cam.id}_h264"] = f"ffmpeg:{cam.id}#video=h264#audio=aac"
        if cam.sub_rtsp_url:
            streams[f"{cam.id}_sub"] = cam.sub_rtsp_url

    payload: dict[str, Any] = {
        "api": {"listen": ":1984"},
        "rtsp": {"listen": f":{rtsp_port}"},
        "webrtc": {"listen": ":8555"},
        "streams": streams,
    }
    return yaml.safe_dump(payload, sort_keys=False)


def write_go2rtc_config(
    cameras: list[Camera],
    config_path: Path,
    rtsp_port: int = 8554,
) -> bool:
    """Write go2rtc.yaml if changed; return True when the file was updated."""
    rendered = build_go2rtc_config_yaml(cameras, rtsp_port)
    existing = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
    if rendered == existing:
        return False
    config_path.write_text(rendered, encoding="utf-8")
    return True


class Go2RtcClient:
    """Async client for go2rtc stream registration and WebRTC signaling."""

    def __init__(self, base_url: str, config_path: Path, rtsp_port: int = 8554) -> None:
        self._base_url = base_url.rstrip("/")
        self._config_path = config_path
        self._rtsp_port = rtsp_port

    async def sync_streams(self, cameras: list[Camera]) -> None:
        """Write go2rtc.yaml and restart go2rtc if streams changed."""
        changed = write_go2rtc_config(cameras, self._config_path, self._rtsp_port)
        if not changed:
            return
        async with httpx.AsyncClient(base_url=self._base_url, timeout=5.0) as client:
            try:
                resp = await client.post("/api/restart")
                resp.raise_for_status()
            except httpx.HTTPError as exc:
                logger.warning(
                    "Could not reload go2rtc after config update: %s", type(exc).__name__
                )

    async def webrtc_offer(self, camera_id: str, sdp_offer: str) -> str:
        """Forward a browser SDP offer to go2rtc and return the SDP answer."""
        async with httpx.AsyncClient(base_url=self._base_url, timeout=10.0) as client:
            resp = await client.post(
                "/api/webrtc",
                params={"src": camera_id},
                content=sdp_offer,
                headers={"Content-Type": "application/sdp"},
            )
            resp.raise_for_status()
            return resp.text

    def mp4_stream_url(self, camera_id: str) -> str:
        """Return go2rtc fMP4 stream URL for browser fallback playback."""
        return f"{self._base_url}/api/stream.mp4?src={camera_id}"

    async def fetch_snapshot(self, stream_name: str) -> bytes | None:
        """Fetch a single JPEG frame from go2rtc for vision object detection."""
        async with httpx.AsyncClient(base_url=self._base_url, timeout=3.0) as client:
            try:
                resp = await client.get("/api/frame.jpeg", params={"src": stream_name})
                resp.raise_for_status()
                return resp.content
            except httpx.HTTPError:
                return None
