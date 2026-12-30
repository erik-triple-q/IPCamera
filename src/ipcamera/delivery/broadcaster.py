"""WebSocket broadcaster for live audio telemetry."""

import asyncio
import contextlib
import json
import time
from collections.abc import Callable

from fastapi import WebSocket

from ipcamera.application.health_monitor import CameraHealthEvent
from ipcamera.application.monitor import AudioStatusEvent
from ipcamera.application.onvif_monitor import OnvifStatusEvent
from ipcamera.application.vision_monitor import VisionStatusEvent


class AudioStatusBroadcaster:
    """Fans out AudioStatusEvent messages to connected WebSocket clients."""

    def __init__(
        self,
        max_clients: int = 32,
        *,
        min_audio_interval_seconds: float = 0.2,
        send_timeout_seconds: float = 2.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._clients: set[WebSocket] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._max_clients = max_clients
        self._pending = 0
        self._min_audio_interval_seconds = min_audio_interval_seconds
        self._send_timeout_seconds = send_timeout_seconds
        self._clock = clock
        self._tasks: set[asyncio.Task[None]] = set()
        self._last_audio_sent: dict[str, tuple[float, tuple[object, ...]]] = {}

    async def connect(self, websocket: WebSocket) -> bool:
        """Accept and register a WebSocket client if below the connection cap."""
        if len(self._clients) + self._pending >= self._max_clients:
            await websocket.close(code=1013)
            return False
        self._pending += 1
        try:
            await websocket.accept()
        finally:
            self._pending -= 1
        self._loop = asyncio.get_running_loop()
        self._clients.add(websocket)
        return True

    def disconnect(self, websocket: WebSocket) -> None:
        """Unregister a WebSocket client."""
        self._clients.discard(websocket)

    def _spawn(self, payload: str) -> None:
        if self._loop is None or self._loop.is_closed():
            return
        task = self._loop.create_task(self._broadcast(payload))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def publish(self, event: AudioStatusEvent) -> None:
        """Schedule non-blocking broadcast of an audio status event."""
        if not self._clients or self._loop is None:
            return
        signature: tuple[object, ...] = (
            event.state,
            event.trigger_enabled,
            event.trigger_mode,
            event.manual_recording,
            event.trigger_reason,
            event.ai_label,
        )
        now = self._clock()
        prev = self._last_audio_sent.get(event.camera_id)
        if (
            prev is not None
            and prev[1] == signature
            and now - prev[0] < self._min_audio_interval_seconds
        ):
            return
        self._last_audio_sent[event.camera_id] = (now, signature)
        payload = json.dumps(
            {
                "type": "audio",
                "camera_id": event.camera_id,
                "timestamp": event.timestamp.isoformat(),
                "rms_dbfs": event.rms_dbfs,
                "peak_dbfs": event.peak_dbfs,
                "state": event.state.value,
                "threshold_dbfs": event.threshold_dbfs,
                "trigger_enabled": event.trigger_enabled,
                "trigger_mode": event.trigger_mode,
                "manual_recording": event.manual_recording,
                "manual_elapsed_seconds": event.manual_elapsed_seconds,
                "remaining_seconds": event.remaining_seconds,
                "max_remaining_seconds": event.max_remaining_seconds,
                "ai_label": event.ai_label,
                "ai_confidence": event.ai_confidence,
                "trigger_reason": event.trigger_reason,
                "ambient_dbfs": event.ambient_dbfs,
                "auto_threshold": event.auto_threshold,
            }
        )
        self._spawn(payload)

    def publish_vision(self, event: VisionStatusEvent) -> None:
        """Schedule non-blocking broadcast of a vision detection event."""
        if not self._clients or self._loop is None:
            return
        payload = json.dumps(
            {
                "type": "vision",
                "camera_id": event.camera_id,
                "timestamp": event.timestamp.isoformat(),
                "label": event.label,
                "confidence": event.confidence,
                "count": event.count,
                "recording": event.recording,
                "remaining_seconds": event.remaining_seconds,
                "max_remaining_seconds": event.max_remaining_seconds,
                "trigger_reason": event.trigger_reason,
            }
        )
        self._spawn(payload)

    def publish_onvif(self, event: OnvifStatusEvent) -> None:
        """Schedule non-blocking broadcast of an ONVIF camera event."""
        if not self._clients or self._loop is None:
            return
        payload = json.dumps(
            {
                "type": "onvif",
                "camera_id": event.camera_id,
                "timestamp": event.timestamp.isoformat(),
                "event_type": event.event_type,
                "recording": event.recording,
                "remaining_seconds": event.remaining_seconds,
                "max_remaining_seconds": event.max_remaining_seconds,
                "trigger_reason": event.trigger_reason,
            }
        )
        self._spawn(payload)

    def publish_camera_health(self, event: CameraHealthEvent) -> None:
        """Schedule non-blocking broadcast of a camera reachability change."""
        if not self._clients or self._loop is None:
            return
        payload = json.dumps(
            {
                "type": "camera_health",
                "camera_id": event.camera_id,
                "status": event.status.value,
                "offline_since": event.offline_since.isoformat() if event.offline_since else None,
                "last_seen_at": event.last_seen_at.isoformat() if event.last_seen_at else None,
                "checked_at": event.checked_at.isoformat() if event.checked_at else None,
            }
        )
        self._spawn(payload)

    def publish_clips_changed(self, camera_id: str | None = None) -> None:
        """Thread-safely notify connected clients that persisted clips changed."""
        if not self._clients or self._loop is None or self._loop.is_closed():
            return
        payload = json.dumps({"type": "clips_changed", "camera_id": camera_id})
        self._loop.call_soon_threadsafe(self._spawn, payload)

    async def _broadcast(self, payload: str) -> None:
        clients = list(self._clients)
        if not clients:
            return
        results = await asyncio.gather(
            *(
                asyncio.wait_for(ws.send_text(payload), timeout=self._send_timeout_seconds)
                for ws in clients
            ),
            return_exceptions=True,
        )
        for ws, result in zip(clients, results, strict=True):
            if isinstance(result, BaseException):
                with contextlib.suppress(Exception):
                    self._clients.discard(ws)
