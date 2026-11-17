"""Delivery-layer Pydantic DTOs (never exposing raw RTSP credentials)."""

from datetime import datetime
from urllib.parse import quote, unquote, urlsplit

from pydantic import BaseModel, ConfigDict, Field

from ipcamera.domain.audio_classes import AudioClassGroup
from ipcamera.domain.models import (
    AudioTriggerConfig,
    Camera,
    RecordingClip,
    TriggerMode,
    VisionConfig,
)
from ipcamera.domain.vision_classes import VisionClass


def parse_rtsp_url(rtsp_url: str) -> tuple[str, int, str, str, str]:
    """Extract (host, port, path, username, password) from an RTSP URL."""
    parsed = urlsplit(rtsp_url)
    host = parsed.hostname or ""
    port = parsed.port or 554
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    username = unquote(parsed.username or "")
    password = unquote(parsed.password or "")
    return host, port, path, username, password


def build_rtsp_url(host: str, port: int, path: str, username: str, password: str) -> str:
    """Build an RTSP URL with properly percent-encoded credentials."""
    clean_path = path if path.startswith("/") else f"/{path}"
    auth = f"{quote(username, safe='')}:{quote(password, safe='')}@" if username or password else ""
    return f"rtsp://{auth}{host}:{port}{clean_path}"


class CameraOut(BaseModel):
    """Public camera representation for the web UI."""

    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    vendor: str
    model: str
    enabled: bool
    audio_trigger: AudioTriggerConfig
    vision: VisionConfig

    @classmethod
    def from_domain(cls, camera: Camera) -> CameraOut:
        """Convert a domain Camera entity to a safe public DTO."""
        return cls(
            id=camera.id,
            name=camera.name,
            vendor=camera.vendor,
            model=camera.model,
            enabled=camera.enabled,
            audio_trigger=camera.audio_trigger,
            vision=camera.vision,
        )


class SetupCameraOut(BaseModel):
    """Safe camera configuration view for the Setup page (no plaintext password)."""

    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    vendor: str
    model: str
    enabled: bool
    host: str
    port: int
    path: str
    sub_path: str | None
    username: str
    has_password: bool
    transcode_h264: bool
    sort_order: int
    audio_trigger: AudioTriggerConfig
    vision: VisionConfig

    @classmethod
    def from_domain(cls, camera: Camera) -> SetupCameraOut:
        """Convert a domain Camera entity to a setup DTO without leaking credentials."""
        host, port, path, username, password = parse_rtsp_url(camera.rtsp_url)
        sub_path: str | None = None
        if camera.sub_rtsp_url:
            _, _, sub_path, _, _ = parse_rtsp_url(camera.sub_rtsp_url)
        return cls(
            id=camera.id,
            name=camera.name,
            vendor=camera.vendor,
            model=camera.model,
            enabled=camera.enabled,
            host=host,
            port=port,
            path=path,
            sub_path=sub_path,
            username=username,
            has_password=bool(password),
            transcode_h264=camera.transcode_h264,
            sort_order=camera.sort_order,
            audio_trigger=camera.audio_trigger,
            vision=camera.vision,
        )


class SetupCameraUpdateIn(BaseModel):
    """Request payload to update a camera's connection and enable state."""

    name: str = Field(min_length=1)
    vendor: str = Field(min_length=1)
    model: str = Field(min_length=1)
    enabled: bool
    transcode_h264: bool = False
    sort_order: int = 0
    host: str = Field(min_length=1)
    port: int = Field(default=554, ge=1, le=65535)
    path: str = Field(min_length=1)
    sub_path: str | None = None
    username: str = ""
    password: str | None = None


class SetupCameraCreateIn(SetupCameraUpdateIn):
    """Request payload to register a new IP camera."""

    id: str = Field(min_length=1, pattern=r"^[a-zA-Z0-9_-]+$")


class SetupOrderIn(BaseModel):
    """Ordered list of camera IDs from drag-and-drop reordering."""

    camera_ids: list[str] = Field(min_length=1)


class SetupTestIn(BaseModel):
    """Request payload to test an RTSP connection from Setup."""

    host: str = Field(min_length=1)
    port: int = Field(default=554, ge=1, le=65535)
    path: str = Field(min_length=1)
    username: str = ""
    password: str | None = None


class SetupTestOut(BaseModel):
    """Connection test result."""

    model_config = ConfigDict(frozen=True)

    ok: bool
    detail: str
    is_hevc: bool = False


class TriggerUpdateIn(BaseModel):
    """Request payload to update a camera's audio trigger configuration."""

    mode: TriggerMode | None = None
    enabled: bool | None = None
    threshold_dbfs: float | None = Field(default=None, ge=-90.0, le=0.0)
    min_duration_seconds: float | None = Field(default=None, ge=0.0, le=30.0)
    record_duration_seconds: float | None = Field(default=None, gt=0.0, le=3600.0)
    extend_tail_seconds: float | None = Field(default=None, ge=0.0, le=600.0)
    max_duration_seconds: float | None = Field(default=None, gt=0.0, le=7200.0)
    pre_roll_seconds: float | None = Field(default=None, ge=0.0, le=60.0)
    cooldown_seconds: float | None = Field(default=None, ge=0.0, le=300.0)
    extend_on_retrigger: bool | None = None
    ai_enabled: bool | None = None
    ai_noise_floor_dbfs: float | None = Field(default=None, ge=-90.0, le=-10.0)
    ai_classes: list[AudioClassGroup] | None = None
    ai_min_confidence: float | None = Field(default=None, ge=0.05, le=1.0)


class VisionUpdateIn(BaseModel):
    """Partial update payload for a camera's vision detection configuration."""

    enabled: bool | None = None
    classes: list[VisionClass] | None = None
    min_confidence: float | None = Field(default=None, ge=0.1, le=1.0)
    poll_interval_seconds: float | None = Field(default=None, ge=0.5, le=10.0)
    motion_threshold: float | None = Field(default=None, ge=0.0, le=0.5)
    record_on_detect: bool | None = None
    record_duration_seconds: float | None = Field(default=None, gt=0.0, le=3600.0)


class ClipOut(BaseModel):
    """Public recording clip metadata."""

    model_config = ConfigDict(frozen=True)

    id: str
    camera_id: str
    started_at: datetime
    duration_seconds: float
    peak_dbfs: float
    trigger_reason: str
    video_url: str

    @classmethod
    def from_domain(cls, clip: RecordingClip) -> ClipOut:
        """Convert a domain RecordingClip to a public DTO."""
        return cls(
            id=clip.id,
            camera_id=clip.camera_id,
            started_at=clip.started_at,
            duration_seconds=clip.duration_seconds,
            peak_dbfs=clip.peak_dbfs,
            trigger_reason=clip.trigger_reason,
            video_url=f"/api/clips/{clip.id}/video",
        )
