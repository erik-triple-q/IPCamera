"""Tests for throttled, parallel, leak-free WebSocket broadcasting."""

import asyncio
import json
from datetime import UTC, datetime

from ipcamera.application.monitor import AudioStatusEvent
from ipcamera.delivery.broadcaster import AudioStatusBroadcaster
from ipcamera.domain.trigger import TriggerState


class _FakeWebSocket:
    def __init__(self, *, hang: bool = False) -> None:
        self.messages: list[str] = []
        self.accepted = False
        self._hang = hang

    async def accept(self) -> None:
        self.accepted = True

    async def close(self, code: int = 1000) -> None:
        return None

    async def send_text(self, payload: str) -> None:
        if self._hang:
            await asyncio.sleep(10.0)
        self.messages.append(payload)


def _event(
    ts_sec: int,
    *,
    rms: float = -40.0,
    state: TriggerState = TriggerState.IDLE,
    ai_label: str | None = None,
) -> AudioStatusEvent:
    return AudioStatusEvent(
        camera_id="cam1",
        timestamp=datetime(2026, 12, 30, 0, 0, ts_sec, tzinfo=UTC),
        rms_dbfs=rms,
        peak_dbfs=rms + 2.0,
        state=state,
        threshold_dbfs=-35.0,
        ai_label=ai_label,
    )


async def test_broadcaster_throttles_routine_audio_to_5hz_but_sends_state_changes() -> None:
    now = [10.0]
    broadcaster = AudioStatusBroadcaster(
        min_audio_interval_seconds=0.2,
        clock=lambda: now[0],
    )
    ws = _FakeWebSocket()
    await broadcaster.connect(ws)  # type: ignore[arg-type]

    broadcaster.publish(_event(0, rms=-42.0))
    now[0] = 10.05
    broadcaster.publish(_event(1, rms=-41.0))  # throttled
    now[0] = 10.10
    broadcaster.publish(_event(2, state=TriggerState.RECORDING))  # state change -> immediate
    now[0] = 10.15
    broadcaster.publish(_event(3, state=TriggerState.RECORDING, ai_label="Dog"))  # label change
    now[0] = 10.36
    broadcaster.publish(_event(4, state=TriggerState.RECORDING, ai_label="Dog"))  # >= 0.2s -> sent

    await asyncio.gather(*list(broadcaster._tasks))
    decoded = [json.loads(m) for m in ws.messages]
    assert len(decoded) == 4
    assert [d["rms_dbfs"] for d in decoded] == [-42.0, -40.0, -40.0, -40.0]
    assert decoded[2]["ai_label"] == "Dog"


async def test_broadcaster_drops_stalled_client_without_blocking_healthy_client() -> None:
    broadcaster = AudioStatusBroadcaster(send_timeout_seconds=0.05)
    slow = _FakeWebSocket(hang=True)
    fast = _FakeWebSocket(hang=False)
    await broadcaster.connect(slow)  # type: ignore[arg-type]
    await broadcaster.connect(fast)  # type: ignore[arg-type]

    broadcaster.publish(_event(0))
    await asyncio.wait_for(asyncio.gather(*list(broadcaster._tasks)), timeout=1.0)

    assert len(fast.messages) == 1
    assert slow not in broadcaster._clients  # type: ignore[comparison-overlap]
    assert fast in broadcaster._clients  # type: ignore[comparison-overlap]


async def test_broadcaster_publishes_camera_health_event() -> None:
    from ipcamera.application.health_monitor import CameraHealthEvent
    from ipcamera.domain.health import CameraHealthStatus

    broadcaster = AudioStatusBroadcaster()
    ws = _FakeWebSocket()
    await broadcaster.connect(ws)  # type: ignore[arg-type]

    ts = datetime(2026, 12, 30, 10, 5, 0, tzinfo=UTC)
    broadcaster.publish_camera_health(
        CameraHealthEvent(
            camera_id="cam1",
            status=CameraHealthStatus.OFFLINE,
            offline_since=ts,
            last_seen_at=None,
            checked_at=ts,
        )
    )
    await asyncio.gather(*list(broadcaster._tasks))
    decoded = json.loads(ws.messages[0])
    assert decoded == {
        "type": "camera_health",
        "camera_id": "cam1",
        "status": "offline",
        "offline_since": ts.isoformat(),
        "last_seen_at": None,
        "checked_at": ts.isoformat(),
    }
