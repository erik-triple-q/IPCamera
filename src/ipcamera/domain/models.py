"""Domain entities and value objects."""

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator

_FOLDER_UNSAFE_RE = re.compile(r"[^a-zA-Z0-9._-]+")


def safe_camera_folder_name(name: str, fallback_id: str) -> str:
    """Convert a camera display name into a safe directory name."""
    cleaned = _FOLDER_UNSAFE_RE.sub("_", name.strip()).strip("._")
    return cleaned or fallback_id


class AudioTriggerConfig(BaseModel):
    """Configurable audio-level trigger parameters for a camera."""

    model_config = ConfigDict(strict=True, frozen=True)

    enabled: bool = True
    threshold_dbfs: float = Field(default=-35.0, ge=-90.0, le=0.0)
    min_duration_seconds: float = Field(default=0.5, ge=0.0, le=30.0)
    record_duration_seconds: float = Field(default=30.0, gt=0.0, le=3600.0)
    extend_tail_seconds: float = Field(default=15.0, ge=0.0, le=600.0)
    max_duration_seconds: float = Field(default=120.0, gt=0.0, le=7200.0)
    pre_roll_seconds: float = Field(default=5.0, ge=0.0, le=60.0)
    cooldown_seconds: float = Field(default=10.0, ge=0.0, le=300.0)
    extend_on_retrigger: bool = True

    @model_validator(mode="after")
    def _validate_max_duration(self) -> AudioTriggerConfig:
        if self.max_duration_seconds < self.record_duration_seconds:
            msg = "max_duration_seconds must be >= record_duration_seconds"
            raise ValueError(msg)
        return self


class Camera(BaseModel):
    """IP camera configuration and trigger rule."""

    model_config = ConfigDict(strict=True, frozen=True)

    id: str = Field(min_length=1, pattern=r"^[a-zA-Z0-9_-]+$")
    name: str = Field(min_length=1)
    vendor: str = Field(min_length=1)
    model: str = Field(min_length=1)
    rtsp_url: str = Field(min_length=1)
    sub_rtsp_url: str | None = None
    enabled: bool = True
    transcode_h264: bool = False
    sort_order: int = 0
    audio_trigger: AudioTriggerConfig = Field(default_factory=AudioTriggerConfig)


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
