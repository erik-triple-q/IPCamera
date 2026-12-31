"""Delivery-layer Pydantic DTOs (never exposing raw RTSP credentials)."""

import ipaddress
from datetime import datetime
from typing import Literal
from urllib.parse import quote, unquote, urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ipcamera.domain.audio_classes import AudioClassGroup
from ipcamera.domain.models import (
    AudioMode,
    AudioTriggerConfig,
    Camera,
    NotificationSettings,
    RecordingAudioBitrate,
    RecordingAudioMode,
    RecordingAudioSampleRate,
    RecordingAudioSettings,
    RecordingClip,
    StorageSettings,
    TriggerMode,
    VisionConfig,
)
from ipcamera.domain.onvif_events import OnvifConfig, OnvifEventType
from ipcamera.domain.vision_classes import VisionClass

_INVALID_HOST_CHARS: frozenset[str] = frozenset("@/\\?#%")


def _has_whitespace_or_control(value: str) -> bool:
    return any(ch.isspace() or ord(ch) < 32 or 0x7F <= ord(ch) <= 0x9F for ch in value)


def _is_ipv6_literal(value: str) -> bool:
    try:
        ipaddress.IPv6Address(value)
    except ValueError:
        return False
    return True


def _validate_host(value: str) -> str:
    if not value.strip():
        msg = "Host must not be empty"
        raise ValueError(msg)
    if _has_whitespace_or_control(value) or any(ch in _INVALID_HOST_CHARS for ch in value):
        msg = "Host contains invalid characters"
        raise ValueError(msg)
    if value.startswith("[") or value.endswith("]"):
        if not (value.startswith("[") and value.endswith("]")):
            msg = "Host has unbalanced brackets"
            raise ValueError(msg)
        inner = value[1:-1]
        if not inner or "[" in inner or "]" in inner or not _is_ipv6_literal(inner):
            msg = "Bracketed host must be a valid IPv6 literal"
            raise ValueError(msg)
        return value
    if "[" in value or "]" in value:
        msg = "Host contains invalid brackets"
        raise ValueError(msg)
    if ":" in value and not _is_ipv6_literal(value):
        msg = "Host must not include a port"
        raise ValueError(msg)
    return value


def _validate_rtsp_path(value: str | None) -> str | None:
    if value is None:
        return None
    if _has_whitespace_or_control(value):
        msg = "Path must not contain whitespace or control characters"
        raise ValueError(msg)
    return value


def _validate_optional_http_url(value: str) -> str:
    stripped = value.strip()
    if not stripped:
        return ""
    if _has_whitespace_or_control(stripped):
        msg = "URL must not contain whitespace or control characters"
        raise ValueError(msg)
    try:
        parsed = urlsplit(stripped)
        port = parsed.port
    except ValueError as exc:
        msg = "Invalid URL"
        raise ValueError(msg) from exc
    if (
        "\\" in parsed.netloc
        or "@" in parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
    ):
        msg = "URL must not contain userinfo or backslashes"
        raise ValueError(msg)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        msg = "URL must use http:// or https:// and include a hostname"
        raise ValueError(msg)
    if port is not None and not (1 <= port <= 65535):
        msg = "URL port must be between 1 and 65535"
        raise ValueError(msg)
    return stripped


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
    clean_host = _validate_host(host.strip())
    if not (1 <= port <= 65535):
        msg = "Port must be between 1 and 65535"
        raise ValueError(msg)
    validated_path = _validate_rtsp_path(path)
    if not validated_path:
        msg = "Path must not be empty"
        raise ValueError(msg)
    host_part = (
        f"[{clean_host}]"
        if ":" in clean_host and not clean_host.startswith("[")
        else clean_host
    )
    clean_path = validated_path if validated_path.startswith("/") else f"/{validated_path}"
    auth = f"{quote(username, safe='')}:{quote(password, safe='')}@" if username or password else ""
    return f"rtsp://{auth}{host_part}:{port}{clean_path}"


class CameraOut(BaseModel):
    """Public camera representation for the web UI."""

    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    title: str = ""
    vendor: str
    model: str
    enabled: bool
    triggers_enabled: bool
    audio_trigger: AudioTriggerConfig
    vision: VisionConfig
    onvif: OnvifConfig = Field(default_factory=OnvifConfig)
    has_sub_stream: bool = False
    health_status: str = "checking"
    offline_since: datetime | None = None

    @classmethod
    def from_domain(
        cls,
        camera: Camera,
        *,
        health_status: str = "checking",
        offline_since: datetime | None = None,
    ) -> CameraOut:
        """Convert a domain Camera entity to a safe public DTO."""
        return cls(
            id=camera.id,
            name=camera.name,
            title=camera.title,
            vendor=camera.vendor,
            model=camera.model,
            enabled=camera.enabled,
            triggers_enabled=camera.triggers_enabled,
            audio_trigger=camera.audio_trigger,
            vision=camera.vision,
            onvif=camera.onvif,
            has_sub_stream=bool(camera.sub_rtsp_url),
            health_status=health_status,
            offline_since=offline_since,
        )


class TriggersToggleIn(BaseModel):
    """Request payload to pause or resume all recording triggers for a camera."""

    triggers_enabled: bool


class SetupCameraOut(BaseModel):
    """Safe camera configuration view for the Setup page (no plaintext password)."""

    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    title: str = ""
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
    audio_mode: AudioMode = "auto"
    sort_order: int
    notifications_enabled: bool
    audio_trigger: AudioTriggerConfig
    vision: VisionConfig
    onvif: OnvifConfig = Field(default_factory=OnvifConfig)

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
            title=camera.title,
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
            audio_mode=camera.audio_mode,
            sort_order=camera.sort_order,
            notifications_enabled=camera.notifications_enabled,
            audio_trigger=camera.audio_trigger,
            vision=camera.vision,
            onvif=camera.onvif,
        )


class SetupCameraUpdateIn(BaseModel):
    """Request payload to update a camera's connection and enable state."""

    name: str = Field(min_length=1, max_length=128)
    title: str = Field(default="", max_length=128)
    vendor: str = Field(min_length=1, max_length=128)
    model: str = Field(min_length=1, max_length=128)
    enabled: bool
    transcode_h264: bool = False
    audio_mode: AudioMode = "auto"
    sort_order: int = 0
    notifications_enabled: bool = True
    host: str = Field(min_length=1, max_length=253)
    port: int = Field(default=554, ge=1, le=65535)
    path: str = Field(min_length=1, max_length=512)
    sub_path: str | None = Field(default=None, max_length=512)
    username: str = Field(default="", max_length=256)
    password: str | None = Field(default=None, max_length=256)

    @field_validator("host")
    @classmethod
    def _check_host(cls, value: str) -> str:
        return _validate_host(value)

    @field_validator("path", "sub_path")
    @classmethod
    def _check_path(cls, value: str | None) -> str | None:
        return _validate_rtsp_path(value)


class SetupCameraQuickPatchIn(BaseModel):
    """Lightweight partial update for non-stream camera metadata and toggles."""

    name: str | None = Field(default=None, min_length=1)
    title: str | None = None
    enabled: bool | None = None
    notifications_enabled: bool | None = None
    audio_mode: AudioMode | None = None


class SetupCameraCreateIn(SetupCameraUpdateIn):
    """Request payload to register a new IP camera."""

    id: str = Field(min_length=1, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")


class SetupOrderIn(BaseModel):
    """Ordered list of camera IDs from drag-and-drop reordering."""

    camera_ids: list[str] = Field(min_length=1)


class SetupTestIn(BaseModel):
    """Request payload to test an RTSP connection from Setup."""

    host: str = Field(min_length=1, max_length=253)
    port: int = Field(default=554, ge=1, le=65535)
    path: str = Field(min_length=1, max_length=512)
    username: str = Field(default="", max_length=256)
    password: str | None = Field(default=None, max_length=256)

    @field_validator("host")
    @classmethod
    def _check_host(cls, value: str) -> str:
        return _validate_host(value)

    @field_validator("path")
    @classmethod
    def _check_path(cls, value: str) -> str:
        checked = _validate_rtsp_path(value)
        if checked is None:
            msg = "Path must not be empty"
            raise ValueError(msg)
        return checked


class SetupTestOut(BaseModel):
    """Connection test result."""

    model_config = ConfigDict(frozen=True)

    ok: bool
    detail: str
    is_hevc: bool = False
    audio_codec: str | None = None
    audio_sample_rate: int | None = None
    audio_warning: str | None = None
    recommended_audio_mode: str | None = None
    video_codec: str | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    keyframe_interval_seconds: float | None = None
    keyframe_warning: str | None = None


class TriggerUpdateIn(BaseModel):
    """Request payload to update a camera's audio trigger configuration."""

    mode: TriggerMode | None = None
    enabled: bool | None = None
    auto_threshold: bool | None = None
    sensitivity_pct: int | None = Field(default=None, ge=0, le=100)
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
    speech_bandpass: bool | None = None
    vad_enabled: bool | None = None
    vad_threshold: float | None = Field(default=None, ge=0.1, le=0.95)


class VisionUpdateIn(BaseModel):
    """Partial update payload for a camera's vision detection configuration."""

    enabled: bool | None = None
    classes: list[VisionClass] | None = None
    min_confidence: float | None = Field(default=None, ge=0.1, le=1.0)
    poll_interval_seconds: float | None = Field(default=None, ge=0.5, le=10.0)
    motion_threshold: float | None = Field(default=None, ge=0.0, le=0.5)
    record_on_detect: bool | None = None
    record_duration_seconds: float | None = Field(default=None, gt=0.0, le=3600.0)
    extend_tail_seconds: float | None = Field(default=None, ge=0.0, le=600.0)
    max_duration_seconds: float | None = Field(default=None, gt=0.0, le=7200.0)
    extend_on_retrigger: bool | None = None


class OnvifUpdateIn(BaseModel):
    """Partial update payload for a camera's ONVIF PullPoint event configuration."""

    enabled: bool | None = None
    port: int | None = Field(default=None, ge=1, le=65535)
    events: list[OnvifEventType] | None = None
    record_duration_seconds: float | None = Field(default=None, gt=0.0, le=3600.0)
    extend_tail_seconds: float | None = Field(default=None, ge=0.0, le=600.0)
    max_duration_seconds: float | None = Field(default=None, gt=0.0, le=7200.0)
    cooldown_seconds: float | None = Field(default=None, ge=0.0, le=300.0)
    extend_on_retrigger: bool | None = None


class OnvifTestIn(BaseModel):
    """Request payload to probe a camera's ONVIF PullPoint event service."""

    port: int | None = Field(default=None, ge=1, le=65535)


class OnvifTestOut(BaseModel):
    """ONVIF PullPoint probe result."""

    model_config = ConfigDict(frozen=True)

    ok: bool
    detail: str
    events_url: str | None = None
    topics: list[str] = Field(default_factory=list)
    supported_types: list[OnvifEventType] = Field(default_factory=list)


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
    proxy_status: Literal["none", "building", "ready"] = "none"
    proxy_size_bytes: int | None = None
    file_size_bytes: int = 0

    @classmethod
    def from_domain(
        cls,
        clip: RecordingClip,
        *,
        proxy_status: Literal["none", "building", "ready"] = "none",
        proxy_size_bytes: int | None = None,
    ) -> ClipOut:
        """Convert a domain RecordingClip to a public DTO."""
        return cls(
            id=clip.id,
            camera_id=clip.camera_id,
            started_at=clip.started_at,
            duration_seconds=clip.duration_seconds,
            peak_dbfs=clip.peak_dbfs,
            trigger_reason=clip.trigger_reason,
            video_url=f"/api/clips/{clip.id}/video",
            proxy_status=proxy_status,
            proxy_size_bytes=proxy_size_bytes,
            file_size_bytes=clip.file_size_bytes,
        )


class StorageSummaryOut(BaseModel):
    """Disk capacity and per-camera recording counts for the dashboard."""

    model_config = ConfigDict(frozen=True)

    recordings_gb: float
    max_recordings_gb: float
    min_free_disk_pct: float = 15.0
    disk_free_gb: float
    disk_total_gb: float
    disk_used_pct: float
    total_clips: int
    clips_per_camera: dict[str, int]


class NotificationSettingsOut(BaseModel):
    """Safe notification settings view without exposing stored secrets."""

    model_config = ConfigDict(frozen=True)

    enabled: bool
    public_base_url: str
    cooldown_seconds: float
    include_snapshot: bool
    notify_on_camera_offline: bool
    camera_offline_grace_seconds: int
    ntfy_enabled: bool
    ntfy_url: str
    ntfy_topic: str
    has_ntfy_token: bool
    telegram_enabled: bool
    has_telegram_bot_token: bool
    telegram_chat_id: str
    email_enabled: bool
    smtp_host: str
    smtp_port: int
    smtp_username: str
    has_smtp_password: bool
    smtp_from: str
    smtp_to: str
    smtp_use_tls: bool
    webhook_enabled: bool
    webhook_url: str
    has_webhook_secret: bool

    @classmethod
    def from_domain(cls, s: NotificationSettings) -> NotificationSettingsOut:
        """Convert domain NotificationSettings to a masked DTO."""
        return cls(
            enabled=s.enabled,
            public_base_url=s.public_base_url,
            cooldown_seconds=s.cooldown_seconds,
            include_snapshot=s.include_snapshot,
            notify_on_camera_offline=s.notify_on_camera_offline,
            camera_offline_grace_seconds=s.camera_offline_grace_seconds,
            ntfy_enabled=s.ntfy_enabled,
            ntfy_url=s.ntfy_url,
            ntfy_topic=s.ntfy_topic,
            has_ntfy_token=bool(s.ntfy_token),
            telegram_enabled=s.telegram_enabled,
            has_telegram_bot_token=bool(s.telegram_bot_token),
            telegram_chat_id=s.telegram_chat_id,
            email_enabled=s.email_enabled,
            smtp_host=s.smtp_host,
            smtp_port=s.smtp_port,
            smtp_username=s.smtp_username,
            has_smtp_password=bool(s.smtp_password),
            smtp_from=s.smtp_from,
            smtp_to=s.smtp_to,
            smtp_use_tls=s.smtp_use_tls,
            webhook_enabled=s.webhook_enabled,
            webhook_url=s.webhook_url,
            has_webhook_secret=bool(s.webhook_secret),
        )


class NotificationSettingsUpdateIn(BaseModel):
    """Update payload for global notification settings (empty secret = keep existing)."""

    enabled: bool = False
    public_base_url: str = Field(default="", max_length=512)
    cooldown_seconds: float = Field(default=60.0, ge=0.0, le=3600.0)
    include_snapshot: bool = True
    notify_on_camera_offline: bool = True
    camera_offline_grace_seconds: int = Field(default=90, ge=30, le=600)
    ntfy_enabled: bool = False
    ntfy_url: str = Field(default="https://ntfy.sh", max_length=512)
    ntfy_topic: str = Field(default="", max_length=256)
    ntfy_token: str | None = Field(default=None, max_length=512)
    telegram_enabled: bool = False
    telegram_bot_token: str | None = Field(default=None, max_length=512)
    telegram_chat_id: str = Field(default="", max_length=256)
    email_enabled: bool = False
    smtp_host: str = Field(default="", max_length=256)
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str = Field(default="", max_length=256)
    smtp_password: str | None = Field(default=None, max_length=512)
    smtp_from: str = Field(default="", max_length=256)
    smtp_to: str = Field(default="", max_length=256)
    smtp_use_tls: bool = True
    webhook_enabled: bool = False
    webhook_url: str = Field(default="", max_length=512)
    webhook_secret: str | None = Field(default=None, max_length=512)

    @field_validator("public_base_url", "ntfy_url", "webhook_url")
    @classmethod
    def _check_http_url(cls, value: str) -> str:
        return _validate_optional_http_url(value)

    @field_validator("ntfy_url")
    @classmethod
    def _check_ntfy_url_no_query_or_fragment(cls, value: str) -> str:
        if not value:
            return value
        parsed = urlsplit(value)
        if parsed.query or parsed.fragment:
            raise ValueError("ntfy URL must not contain query or fragment")
        return value

    @field_validator("ntfy_topic")
    @classmethod
    def _check_ntfy_topic(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            return ""
        if (
            stripped in {".", ".."}
            or ".." in stripped
            or any(ch in stripped for ch in "/\\?#")
            or _has_whitespace_or_control(stripped)
        ):
            raise ValueError("Invalid ntfy topic")
        return stripped

    @field_validator("smtp_host")
    @classmethod
    def _check_smtp_host(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            return ""
        return _validate_host(stripped)


class RecordingAudioSettingsOut(BaseModel):
    """Global recording audio profile returned by the settings API."""

    model_config = ConfigDict(frozen=True)

    mode: RecordingAudioMode
    sample_rate: RecordingAudioSampleRate
    bitrate: RecordingAudioBitrate

    @classmethod
    def from_domain(cls, s: RecordingAudioSettings) -> RecordingAudioSettingsOut:
        """Convert domain RecordingAudioSettings to an API DTO."""
        return cls(
            mode=s.mode,
            sample_rate=s.sample_rate,
            bitrate=s.bitrate,
        )


class RecordingAudioSettingsUpdateIn(BaseModel):
    """Update payload for global recording audio settings."""

    model_config = ConfigDict(extra="ignore")

    mode: RecordingAudioMode = "aac"
    sample_rate: RecordingAudioSampleRate = 16000
    bitrate: RecordingAudioBitrate = "64k"


class StorageSettingsOut(BaseModel):
    """Global clip retention and low-disk cleanup settings returned by the API."""

    model_config = ConfigDict(frozen=True)

    retention_days: int
    max_recordings_gb: float
    min_free_disk_pct: float
    free_disk_buffer_pct: float
    notify_on_cleanup: bool = True
    protect_manual_recordings: bool = False
    auto_warm_proxies: bool = True

    @classmethod
    def from_domain(cls, s: StorageSettings) -> StorageSettingsOut:
        """Convert domain StorageSettings to an API DTO."""
        return cls(
            retention_days=s.retention_days,
            max_recordings_gb=s.max_recordings_gb,
            min_free_disk_pct=s.min_free_disk_pct,
            free_disk_buffer_pct=s.free_disk_buffer_pct,
            notify_on_cleanup=s.notify_on_cleanup,
            protect_manual_recordings=s.protect_manual_recordings,
            auto_warm_proxies=s.auto_warm_proxies,
        )


class StorageSettingsUpdateIn(BaseModel):
    """Update payload for global storage retention and low-disk cleanup settings."""

    model_config = ConfigDict(extra="ignore")

    retention_days: int = Field(default=14, ge=0, le=3650)
    max_recordings_gb: float = Field(default=20.0, ge=0.0, le=100000.0)
    min_free_disk_pct: float = Field(default=15.0, ge=0.0, le=80.0)
    free_disk_buffer_pct: float = Field(default=10.0, ge=0.0, le=50.0)
    notify_on_cleanup: bool = True
    protect_manual_recordings: bool = False
    auto_warm_proxies: bool = True


class StorageCleanupOut(BaseModel):
    """Result summary for a manual storage cleanup run."""

    model_config = ConfigDict(frozen=True)

    expired_removed: int
    disk_space_removed: int
    compat_cache_removed: int
    missing_removed: int
    temp_files_removed: int
    disk_free_gb: float
    disk_total_gb: float
    disk_used_pct: float
    recordings_gb: float
    total_clips: int
