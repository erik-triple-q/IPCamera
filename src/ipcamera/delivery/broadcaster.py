"""WebSocket broadcaster for live audio telemetry."""

import asyncio
import contextlib
import json

from fastapi import WebSocket

from ipcamera.application.monitor import AudioStatusEvent
from ipcamera.application.vision_monitor import VisionStatusEvent


class AudioStatusBroadcaster:
    """Fans out AudioStatusEvent messages to connected WebSocket clients."""

    def __init__(self, max_clients: int = 32) -> None:
        self._clients: set[WebSocket] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._max_clients = max_clients
        self._pending = 0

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

    def publish(self, event: AudioStatusEvent) -> None:
        """Schedule non-blocking broadcast of an audio status event."""
        if not self._clients or self._loop is None:
            return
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
        self._loop.create_task(self._broadcast(payload))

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
        self._loop.create_task(self._broadcast(payload))

    def publish_clips_changed(self, camera_id: str | None = None) -> None:
        """Thread-safely notify connected clients that persisted clips changed."""
        if not self._clients or self._loop is None or self._loop.is_closed():
            return
        payload = json.dumps({"type": "clips_changed", "camera_id": camera_id})
        self._loop.call_soon_threadsafe(self._loop.create_task, self._broadcast(payload))

    async def _broadcast(self, payload: str) -> None:
        dead: list[WebSocket] = []
        for ws in list(self._clients):
            try:
                await ws.send_text(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            with contextlib.suppress(Exception):
                self._clients.discard(ws)
