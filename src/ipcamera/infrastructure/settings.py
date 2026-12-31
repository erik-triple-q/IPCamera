"""Application configuration loaded from environment variables and .env."""

import contextlib
import logging
import os
import secrets
import stat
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

logger = logging.getLogger(__name__)
_FORBIDDEN_LOOPBACK_PORTS = frozenset({1984, 8554})
_WEAK_DEFAULT_PASSWORDS = frozenset({"ipcamera", "changeme"})


def _default_preroll_dir() -> Path:
    shm = Path("/dev/shm")
    if shm.is_dir():
        return shm / "ipcamera_preroll"
    return Path(tempfile.gettempdir()) / "ipcamera_preroll"


def _read_auth_secret(secret_file: Path) -> str | None:
    """Safely read .auth_secret (no symlinks, regular file) and tighten mode to 0o600."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(secret_file, flags)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ValueError(f"Refusing to read unsafe auth secret file: {secret_file}") from exc
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"Auth secret path is not a regular file: {secret_file}")
        with contextlib.suppress(OSError):
            os.fchmod(fd, 0o600)
    except BaseException:
        os.close(fd)
        raise
    with os.fdopen(fd, "r", encoding="utf-8") as fh:
        return fh.read().strip()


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
    compat_cache_dir: Path | None = None
    auto_warm_proxies: bool = True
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
    allowed_loopback_ports: str = ""

    def parsed_allowed_loopback_ports(self) -> frozenset[int]:
        """Parse comma-separated loopback ports (1..65535), excluding go2rtc ports."""
        ports: set[int] = set()
        for raw in self.allowed_loopback_ports.split(","):
            token = raw.strip()
            if not token:
                continue
            try:
                port = int(token)
            except ValueError:
                continue
            if 1 <= port <= 65535 and port not in _FORBIDDEN_LOOPBACK_PORTS:
                ports.add(port)
        return frozenset(ports)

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
            auto_warm_proxies=self.auto_warm_proxies,
        )

    @model_validator(mode="after")
    def _validate_auth_and_secret(self) -> AppSettings:
        if self.auth_enabled:
            if not self.auth_password.strip():
                raise ValueError("IPCAM_AUTH_PASSWORD must not be empty when auth is enabled")
            if self.auth_password in _WEAK_DEFAULT_PASSWORDS:
                logger.warning(
                    "Using default IPCAM_AUTH_PASSWORD; change it immediately in .env."
                )
        if self.auth_secret != "":
            stripped = self.auth_secret.strip()
            if self.auth_enabled and len(stripped) < 32:
                raise ValueError(
                    "IPCAM_AUTH_SECRET must be at least 32 characters when auth is enabled"
                )
            if stripped:
                self.auth_secret = stripped
                return self
        secret_file = self.data_dir / ".auth_secret"
        stored = _read_auth_secret(secret_file)
        if stored:
            self.auth_secret = stored
            return self
        if stored == "":
            raise ValueError(f"Persisted auth secret file is empty: {secret_file}")
        generated = secrets.token_hex(32)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        tmp_file = self.data_dir / f".auth_secret.{os.getpid()}.{secrets.token_hex(6)}.tmp"
        fd = os.open(tmp_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(generated.encode("utf-8"))
                fh.flush()
                os.fsync(fh.fileno())
            try:
                os.link(tmp_file, secret_file)
            except FileExistsError:
                winner = _read_auth_secret(secret_file)
                if not winner:
                    raise ValueError(
                        f"Persisted auth secret file is empty: {secret_file}"
                    ) from None
                self.auth_secret = winner
                return self
        finally:
            with contextlib.suppress(OSError):
                tmp_file.unlink(missing_ok=True)
        self.auth_secret = generated
        return self
