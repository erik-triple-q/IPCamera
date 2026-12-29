"""Application configuration loaded from environment variables and .env."""

import secrets
import tempfile
from pathlib import Path

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from ipcamera.domain.models import (
    RecordingAudioBitrate,
    RecordingAudioMode,
    RecordingAudioSampleRate,
    RecordingAudioSettings,
    StorageSettings,
)


def _default_preroll_dir() -> Path:
    shm = Path("/dev/shm")
    if shm.is_dir():
        return shm / "ipcamera_preroll"
    return Path(tempfile.gettempdir()) / "ipcamera_preroll"


class AppSettings(BaseSettings):
    """Runtime settings for the IPCamera service."""

    model_config = SettingsConfigDict(
        env_prefix="IPCAM_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    host: str = "0.0.0.0"
    port: int = 7000
    cameras_file: Path = Path("cameras.yaml")
    recordings_dir: Path = Path("recordings")
    data_dir: Path = Path("data")
    models_dir: Path = Path("models")
    preroll_dir: Path = Field(default_factory=_default_preroll_dir)
    go2rtc_url: str = "http://127.0.0.1:1984"
    go2rtc_rtsp_port: int = 8554
    go2rtc_config_file: Path = Path("go2rtc.yaml")
    retention_days: int = Field(default=14, ge=0)
    max_recordings_gb: float = Field(default=20.0, ge=0.0)
    min_free_disk_pct: float = Field(default=15.0, ge=0.0, le=80.0)
    free_disk_buffer_pct: float = Field(default=10.0, ge=0.0, le=50.0)
    manual_chunk_minutes: int = Field(default=30, ge=0)
    recording_audio_mode: RecordingAudioMode = "aac"
    recording_audio_sample_rate: RecordingAudioSampleRate = 16000
    recording_audio_bitrate: RecordingAudioBitrate = "64k"
    auth_enabled: bool = True
    auth_username: str = "admin"
    auth_password: str = "ipcamera"
    auth_secret: str = ""

    def default_recording_audio_settings(self) -> RecordingAudioSettings:
        """Build default recording audio settings from environment/config values."""
        return RecordingAudioSettings(
            mode=self.recording_audio_mode,
            sample_rate=self.recording_audio_sample_rate,
            bitrate=self.recording_audio_bitrate,
        )

    def default_storage_settings(self) -> StorageSettings:
        """Build default storage retention and low-disk settings from environment/config values."""
        return StorageSettings(
            retention_days=self.retention_days,
            max_recordings_gb=self.max_recordings_gb,
            min_free_disk_pct=self.min_free_disk_pct,
            free_disk_buffer_pct=self.free_disk_buffer_pct,
        )

    @model_validator(mode="after")
    def _ensure_persisted_auth_secret(self) -> AppSettings:
        if self.auth_secret:
            return self
        secret_file = self.data_dir / ".auth_secret"
        if secret_file.is_file():
            stored = secret_file.read_text(encoding="utf-8").strip()
            if stored:
                self.auth_secret = stored
                return self
        generated = secrets.token_hex(32)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        secret_file.write_text(generated, encoding="utf-8")
        secret_file.chmod(0o600)
        self.auth_secret = generated
        return self
