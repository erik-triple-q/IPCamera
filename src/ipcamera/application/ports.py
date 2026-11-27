"""Application layer ports (narrow Protocol interfaces)."""

from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime
from typing import Protocol

from ipcamera.domain.audio_classes import AudioClassification
from ipcamera.domain.models import Camera, NotificationEvent, RecordingClip
from ipcamera.domain.vision_classes import VisionDetection


class Clock(Protocol):
    """Provides the current UTC timestamp."""

    def now(self) -> datetime:
        """Return the current timezone-aware UTC datetime."""
        ...


class CameraRepository(Protocol):
    """Persistence contract for camera configurations."""

    def list_all(self) -> list[Camera]:
        """Return all configured cameras."""
        ...

    def get(self, camera_id: str) -> Camera | None:
        """Return a camera by ID, or None if not found."""
        ...

    def upsert(self, camera: Camera) -> None:
        """Insert or update a camera configuration."""
        ...


class ClipRepository(Protocol):
    """Persistence contract for recorded clips."""

    def save(self, clip: RecordingClip) -> None:
        """Persist a completed recording clip."""
        ...

    def list_recent(
        self,
        camera_id: str | None = None,
        limit: int | None = 50,
    ) -> list[RecordingClip]:
        """Return recent clips ordered newest first."""
        ...

    def get(self, clip_id: str) -> RecordingClip | None:
        """Return a clip by ID, or None if not found."""
        ...


class AudioStreamSource(Protocol):
    """Yields raw 16-bit signed little-endian mono PCM chunks for a camera."""

    def stream_pcm(
        self,
        camera_id: str,
        *,
        speech_bandpass: bool = False,
    ) -> AsyncIterator[bytes]:
        """Yield consecutive PCM16 audio chunks."""
        ...


class ClipRecorder(Protocol):
    """Controls video+audio clip recording for a camera."""

    async def start_buffer(self, camera_id: str, pre_roll_seconds: float) -> None:
        """Start a rolling pre-roll segment buffer for the given camera."""
        ...

    async def stop_buffer(self, camera_id: str) -> None:
        """Stop the pre-roll segment buffer and clean up temporary segments."""
        ...

    async def start(
        self,
        camera_id: str,
        started_at: datetime,
        trigger_reason: str = "audio",
        stream_name: str | None = None,
        segment_seconds: float | None = None,
        on_chunk_ready: Callable[[RecordingClip], Awaitable[None]] | None = None,
        *,
        holder: str,
    ) -> bool:
        """Start a clip for ``holder`` or join the running one; False if already holding."""
        ...

    async def stop(
        self,
        camera_id: str,
        peak_dbfs: float,
        *,
        holder: str,
        cut: bool = False,
    ) -> RecordingClip | None:
        """Release ``holder``; return the finalized clip when it was the last holder.

        With ``cut`` the clip so far is finalized for ``holder`` even if other holders remain;
        their recording continues seamlessly in a new clip.
        """
        ...


class AudioClassifier(Protocol):
    """Classifies a window of 16 kHz mono PCM16 audio into sound categories."""

    def classify_pcm16(self, pcm_bytes: bytes) -> AudioClassification | None:
        """Return the top classification for the PCM16 window, or None if unavailable."""
        ...


class SnapshotSource(Protocol):
    """Fetches a single JPEG snapshot for a live camera stream."""

    async def fetch_snapshot(self, stream_name: str) -> bytes | None:
        """Return raw JPEG bytes for the stream, or None if unavailable."""
        ...


class VisionDetector(Protocol):
    """Detects target objects (person, cat, dog) in a JPEG camera snapshot."""

    def is_ready(self) -> bool:
        """Return True if the vision ONNX model is loaded or available."""
        ...

    def detect_jpeg(
        self,
        jpeg_bytes: bytes,
        min_confidence: float = 0.45,
    ) -> list[VisionDetection]:
        """Return filtered detections for the JPEG frame."""
        ...


class Notifier(Protocol):
    """Dispatches trigger alerts to configured notification channels."""

    async def notify(self, event: NotificationEvent) -> None:
        """Send a trigger notification for a camera event."""
        ...


class MediaRelay(Protocol):
    """Syncs camera streams with the media relay (go2rtc) and proxies WebRTC."""

    async def sync_streams(self, cameras: list[Camera]) -> None:
        """Ensure all enabled cameras are registered in the media relay."""
        ...

    async def webrtc_offer(self, camera_id: str, sdp_offer: str) -> str:
        """Exchange a WebRTC SDP offer for an SDP answer."""
        ...
