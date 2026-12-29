"""Tests for NotificationDispatcher cooldowns, URL links, and channel payloads."""

import json
from datetime import UTC, datetime, timedelta

import httpx

from ipcamera.domain.models import NotificationEvent, NotificationSettings
from ipcamera.infrastructure.notifier import NotificationDispatcher, build_camera_link


def test_build_camera_link_handles_trailing_slash() -> None:
    assert build_camera_link("https://cam.example.ts.net/", "cam_front") == (
        "https://cam.example.ts.net/#camera=cam_front"
    )
    assert build_camera_link("", "cam_front") == "/#camera=cam_front"


async def test_notifier_dispatches_channels_and_respects_cooldown() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True})

    settings = NotificationSettings(
        enabled=True,
        public_base_url="https://ipcam.example.ts.net",
        cooldown_seconds=60.0,
        include_snapshot=False,
        ntfy_enabled=True,
        ntfy_url="https://ntfy.sh",
        ntfy_topic="ipcam-alerts",
        telegram_enabled=True,
        telegram_bot_token="bot123",
        telegram_chat_id="999",
        webhook_enabled=True,
        webhook_url="https://hooks.example.com/cam",
        webhook_secret="sec",
    )
    dispatcher = NotificationDispatcher(
        load_settings=lambda: settings,
        http_transport=httpx.MockTransport(handler),
    )

    t0 = datetime(2026, 11, 17, 5, 0, 0, tzinfo=UTC)
    ev1 = NotificationEvent(
        camera_id="cam_front",
        camera_name="Voordeur",
        reason="person",
        timestamp=t0,
    )
    await dispatcher.notify(ev1)
    assert len(requests) == 3

    urls = [str(r.url) for r in requests]
    assert "https://ntfy.sh/ipcam-alerts" in urls
    assert "https://api.telegram.org/botbot123/sendMessage" in urls
    assert "https://hooks.example.com/cam" in urls

    ntfy_req = next(r for r in requests if "ntfy.sh" in str(r.url))
    assert ntfy_req.headers["X-Click"] == "https://ipcam.example.ts.net/#camera=cam_front"

    hook_req = next(r for r in requests if "hooks.example.com" in str(r.url))
    hook_body = json.loads(hook_req.content)
    assert hook_body["camera_url"] == "https://ipcam.example.ts.net/#camera=cam_front"
    assert hook_body["reason"] == "person"
    assert hook_req.headers["X-Webhook-Secret"] == "sec"

    # Second event within 60s cooldown is suppressed
    await dispatcher.notify(
        NotificationEvent(
            camera_id="cam_front",
            camera_name="Voordeur",
            reason="person",
            timestamp=t0 + timedelta(seconds=20),
        )
    )
    assert len(requests) == 3

    # After cooldown expires, it sends again
    await dispatcher.notify(
        NotificationEvent(
            camera_id="cam_front",
            camera_name="Voordeur",
            reason="speech",
            timestamp=t0 + timedelta(seconds=61),
        )
    )
    assert len(requests) == 6


async def test_notifier_skips_snapshot_and_uses_custom_link_path_for_system_events() -> None:
    requests: list[httpx.Request] = []
    snapshot_calls: list[str] = []

    class FakeSnapshotSource:
        async def fetch_snapshot(self, stream_name: str) -> bytes | None:
            snapshot_calls.append(stream_name)
            return b"jpeg"

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True})

    settings = NotificationSettings(
        enabled=True,
        public_base_url="https://ipcam.example.ts.net",
        cooldown_seconds=60.0,
        include_snapshot=True,
        ntfy_enabled=True,
        ntfy_url="https://ntfy.sh",
        ntfy_topic="ipcam-alerts",
    )
    dispatcher = NotificationDispatcher(
        load_settings=lambda: settings,
        snapshot_source=FakeSnapshotSource(),
        http_transport=httpx.MockTransport(handler),
    )

    await dispatcher.notify(
        NotificationEvent(
            camera_id="system_storage",
            camera_name="Opslag",
            reason="3 oudste opnames automatisch verwijderd (25.0% vrij)",
            timestamp=datetime(2026, 12, 29, 18, 0, 0, tzinfo=UTC),
            include_snapshot=False,
            link_path="/settings?tab=storage",
        )
    )

    assert snapshot_calls == []
    assert len(requests) == 1
    assert requests[0].headers["X-Click"] == "https://ipcam.example.ts.net/settings?tab=storage"
    assert requests[0].headers["X-Title"] == "IPCamera: Opslag"
    assert b"3 oudste opnames automatisch verwijderd" in requests[0].content
