"""Domain entities and value objects."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ipcamera.domain.audio_classes import AudioClassGroup
from ipcamera.domain.onvif_events import OnvifConfig
from ipcamera.domain.vision_classes import VisionClass


class TriggerMode(StrEnum):
    """Mutually exclusive automatic recording trigger mode."""

    OFF = "off"
    VOLUME = "volume"
    AI = "ai"
    AI_OR_VOLUME = "ai_or_volume"


AudioMode = Literal["auto", "copy", "resample", "off"]
RecordingAudioMode = Literal["aac", "copy", "off"]
RecordingAudioSampleRate = Literal[8000, 16000, 24000, 48000]
RecordingAudioBitrate = Literal["32k", "64k", "96k", "128k"]


class RecordingAudioSettings(BaseModel):
    """Global audio encoding profile for recorded MP4 clips."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    mode: RecordingAudioMode = "aac"
    sample_rate: RecordingAudioSampleRate = 16000
    bitrate: RecordingAudioBitrate = "64k"


class StorageSettings(BaseModel):
    """Global clip retention and automatic low-disk cleanup configuration."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    retention_days: int = Field(default=14, ge=0, le=3650)
    max_recordings_gb: float = Field(default=20.0, ge=0.0, le=100000.0)
    min_free_disk_pct: float = Field(default=15.0, ge=0.0, le=80.0)
    free_disk_buffer_pct: float = Field(default=10.0, ge=0.0, le=50.0)
    notify_on_cleanup: bool = True
    protect_manual_recordings: bool = False
    auto_warm_proxies: bool = True

    @model_validator(mode="after")
    def _validate_target_free_pct(self) -> StorageSettings:
        if self.min_free_disk_pct > 0.0 and (
            self.min_free_disk_pct + self.free_disk_buffer_pct > 90.0
        ):
            msg = "min_free_disk_pct + free_disk_buffer_pct must be <= 90.0"
            raise ValueError(msg)
        return self


@dataclass(frozen=True, slots=True)
class DiskUsage:
    """Filesystem capacity snapshot in bytes for the recordings volume."""

    total_bytes: int
    free_bytes: int

    @property
    def free_pct(self) -> float:
        """Return the percentage of free space on the volume."""
        if self.total_bytes <= 0:
            return 100.0
        return (self.free_bytes / self.total_bytes) * 100.0


class AudioTriggerConfig(BaseModel):
    """Configurable audio-level trigger parameters for a camera."""

    model_config = ConfigDict(strict=True, frozen=True)

    mode: TriggerMode = TriggerMode.VOLUME
    enabled: bool = True
    auto_threshold: bool = False
    sensitivity_pct: int = Field(default=60, ge=0, le=100)
    threshold_dbfs: float = Field(default=-35.0, ge=-90.0, le=0.0)
    min_duration_seconds: float = Field(default=0.5, ge=0.0, le=30.0)
    record_duration_seconds: float = Field(default=30.0, gt=0.0, le=3600.0)
    extend_tail_seconds: float = Field(default=15.0, ge=0.0, le=600.0)
    max_duration_seconds: float = Field(default=120.0, gt=0.0, le=7200.0)
    pre_roll_seconds: float = Field(default=5.0, ge=0.0, le=60.0)
    cooldown_seconds: float = Field(default=10.0, ge=0.0, le=300.0)
    extend_on_retrigger: bool = True
    ai_enabled: bool = False
    ai_noise_floor_dbfs: float = Field(default=-60.0, ge=-90.0, le=-10.0)
    ai_classes: list[AudioClassGroup] = Field(default_factory=list)
    ai_min_confidence: float = Field(default=0.40, ge=0.05, le=1.0)
    speech_bandpass: bool = False
    vad_enabled: bool = False
    vad_threshold: float = Field(default=0.50, ge=0.1, le=0.95)

    @model_validator(mode="before")
    @classmethod
    def _migrate_legacy_flags(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        raw = dict(data)
        if "mode" not in raw:
            if raw.get("enabled") is False:
                raw["mode"] = TriggerMode.OFF
            elif raw.get("ai_enabled") is True:
                raw["mode"] = TriggerMode.AI
            else:
                raw["mode"] = TriggerMode.VOLUME
        mode_val = TriggerMode(raw["mode"])
        raw["enabled"] = mode_val != TriggerMode.OFF
        raw["ai_enabled"] = mode_val in (TriggerMode.AI, TriggerMode.AI_OR_VOLUME)
        return raw

    @model_validator(mode="after")
    def _validate_max_duration(self) -> AudioTriggerConfig:
        if self.max_duration_seconds < self.record_duration_seconds:
            msg = "max_duration_seconds must be >= record_duration_seconds"
            raise ValueError(msg)
        return self


class VisionConfig(BaseModel):
    """Configurable local YOLO vision detection parameters for a camera."""

    model_config = ConfigDict(strict=True, frozen=True)

    enabled: bool = False
    classes: list[VisionClass] = Field(default_factory=list)
    min_confidence: float = Field(default=0.60, ge=0.1, le=1.0)
    poll_interval_seconds: float = Field(default=1.0, ge=0.5, le=10.0)
    motion_threshold: float = Field(default=0.008, ge=0.0, le=0.5)
    min_consecutive_frames: int = Field(default=2, ge=1, le=10)
    record_on_detect: bool = True
    record_duration_seconds: float = Field(default=30.0, gt=0.0, le=3600.0)
    extend_tail_seconds: float = Field(default=15.0, ge=0.0, le=600.0)
    max_duration_seconds: float = Field(default=120.0, gt=0.0, le=7200.0)
    extend_on_retrigger: bool = True

    @model_validator(mode="before")
    @classmethod
    def _migrate_legacy_max_duration(cls, data: Any) -> Any:
        if not isinstance(data, dict) or "max_duration_seconds" in data:
            return data
        rec = data.get("record_duration_seconds")
        if isinstance(rec, (int, float)) and rec > 120.0:
            raw = dict(data)
            raw["max_duration_seconds"] = float(rec)
            return raw
        return data

    @model_validator(mode="after")
    def _validate_max_duration(self) -> VisionConfig:
        if self.max_duration_seconds < self.record_duration_seconds:
            msg = "max_duration_seconds must be >= record_duration_seconds"
            raise ValueError(msg)
        return self


class Camera(BaseModel):
    """IP camera configuration and trigger rule."""

    model_config = ConfigDict(strict=True, frozen=True)

    id: str = Field(min_length=1, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
    name: str = Field(min_length=1)
    title: str = ""
    vendor: str = Field(min_length=1)
    model: str = Field(min_length=1)
    rtsp_url: str = Field(min_length=1)
    sub_rtsp_url: str | None = None
    enabled: bool = True
    # Deprecated: ignored. go2rtc now picks native or transcoded video per viewer.
    transcode_h264: bool = False
    audio_mode: AudioMode = "auto"
    sort_order: int = 0
    notifications_enabled: bool = True
    triggers_enabled: bool = True
    audio_trigger: AudioTriggerConfig = Field(default_factory=AudioTriggerConfig)
    vision: VisionConfig = Field(default_factory=VisionConfig)
    onvif: OnvifConfig = Field(default_factory=OnvifConfig)

    @field_validator("rtsp_url", "sub_rtsp_url")
    @classmethod
    def _validate_rtsp_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if any(ch.isspace() or ord(ch) < 32 or 0x7F <= ord(ch) <= 0x9F for ch in value):
            msg = "RTSP URL must not contain whitespace or control characters"
            raise ValueError(msg)
        if not value.lower().startswith(("rtsp://", "rtsps://")):
            msg = "RTSP URL must use rtsp:// or rtsps:// scheme"
            raise ValueError(msg)
        try:
            parsed = urlsplit(value)
            port = parsed.port
        except ValueError as exc:
            msg = "Invalid RTSP URL"
            raise ValueError(msg) from exc
        if "\\" in parsed.netloc:
            msg = "RTSP URL must not contain backslashes in host"
            raise ValueError(msg)
        if not parsed.hostname:
            msg = "RTSP URL must include a hostname"
            raise ValueError(msg)
        if port is not None and not (1 <= port <= 65535):
            msg = "RTSP URL port must be between 1 and 65535"
            raise ValueError(msg)
        return value


class NotificationSettings(BaseModel):
    """Global notification delivery configuration across push, email, and webhooks."""

    model_config = ConfigDict(frozen=True)

    enabled: bool = False
    public_base_url: str = ""
    cooldown_seconds: float = Field(default=60.0, ge=0.0, le=3600.0)
    include_snapshot: bool = True
    notify_on_camera_offline: bool = True
    camera_offline_grace_seconds: int = Field(default=90, ge=30, le=600)
    ntfy_enabled: bool = False
    ntfy_url: str = "https://ntfy.sh"
    ntfy_topic: str = ""
    ntfy_token: str = ""
    telegram_enabled: bool = False
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    email_enabled: bool = False
    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_to: str = ""
    smtp_use_tls: bool = True
    webhook_enabled: bool = False
    webhook_url: str = ""
    webhook_secret: str = ""


@dataclass(frozen=True, slots=True)
class NotificationEvent:
    """Trigger or system notification payload dispatched to configured channels."""

    camera_id: str
    camera_name: str
    reason: str
    timestamp: datetime
    snapshot_jpeg: bytes | None = None
    include_snapshot: bool = True
    link_path: str | None = None
    cooldown_key: str | None = None


@dataclass(frozen=True, slots=True)
class AudioLevelSample:
    """Single audio measurement frame in dBFS."""

    camera_id: str
    timestamp: datetime
    rms_dbfs: float
    peak_dbfs: float


@dataclass(frozen=True, slots=True)
class RecordingClip:
    """Metadata for a recorded audio-triggered video clip."""

    id: str
    camera_id: str
    started_at: datetime
    duration_seconds: float
    peak_dbfs: float
    file_path: Path
    trigger_reason: str = "audio"
    file_size_bytes: int = 0
    video_codec: str | None = None
