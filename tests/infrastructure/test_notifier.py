"""Tests for NotificationDispatcher cooldowns, URL links, and channel payloads."""

import json
import smtplib
import socket
import ssl
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from pytest import LogCaptureFixture, MonkeyPatch

from ipcamera.domain.models import NotificationEvent, NotificationSettings
from ipcamera.infrastructure.notifier import NotificationDispatcher, build_camera_link


def _stub_resolver(host: str, port: int) -> list[tuple[Any, ...]]:
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.50", port))]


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
        resolver=_stub_resolver,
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
        resolver=_stub_resolver,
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


async def test_notifier_uses_verified_tls_context_for_smtp_starttls(
    monkeypatch: MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    class FakeSmtp:
        def __init__(self, host: str, port: int, timeout: int = 10) -> None:
            captured["host"] = host
            captured["port"] = port

        def __enter__(self) -> FakeSmtp:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def starttls(self, *, context: ssl.SSLContext | None = None) -> None:
            captured["context"] = context

        def login(self, user: str, password: str) -> None:
            captured["login"] = (user, password)

        def send_message(self, msg: object) -> None:
            captured["sent"] = True

    monkeypatch.setattr(smtplib, "SMTP", FakeSmtp)

    settings = NotificationSettings(
        enabled=True,
        email_enabled=True,
        smtp_host="mail.example.com",
        smtp_port=587,
        smtp_username="u",
        smtp_password="pw",
        smtp_to="to@example.com",
        smtp_use_tls=True,
    )
    dispatcher = NotificationDispatcher(
        load_settings=lambda: settings,
        resolver=_stub_resolver,
    )
    results = await dispatcher.send_test(settings, "cam_front")

    assert results == ["E-mail: verzonden"]
    assert captured["sent"] is True
    assert isinstance(captured["context"], ssl.SSLContext)
    assert captured["context"].verify_mode == ssl.CERT_REQUIRED


async def test_notifier_telegram_transport_error_does_not_leak_bot_token(
    caplog: LogCaptureFixture,
) -> None:
    secret_token = "TOP_SECRET_BOT_TOKEN"

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"boom for {request.url}")

    settings = NotificationSettings(
        enabled=True,
        cooldown_seconds=0.0,
        telegram_enabled=True,
        telegram_bot_token=secret_token,
        telegram_chat_id="999",
    )
    dispatcher = NotificationDispatcher(
        load_settings=lambda: settings,
        http_transport=httpx.MockTransport(handler),
        resolver=_stub_resolver,
    )

    results = await dispatcher.send_test(settings, "cam_front")
    assert len(results) == 1
    assert "Telegram: fout" in results[0]
    assert secret_token not in results[0]
    assert "ConnectError" in results[0]

    caplog.clear()
    with caplog.at_level("WARNING", logger="ipcamera.infrastructure.notifier"):
        await dispatcher.notify(
            NotificationEvent(
                camera_id="cam_front",
                camera_name="Voordeur",
                reason="person",
                timestamp=datetime(2026, 12, 29, 18, 0, 0, tzinfo=UTC),
            )
        )
    assert all(secret_token not in rec.getMessage() for rec in caplog.records)


async def test_notifier_blocks_loopback_before_sending_and_disables_redirects(
    monkeypatch: MonkeyPatch,
) -> None:
    http_calls: list[httpx.Request] = []
    smtp_calls: list[tuple[str, int]] = []
    follow_redirects_values: list[bool] = []
    real_async_client = httpx.AsyncClient

    class SpyClient(real_async_client):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            follow_redirects_values.append(bool(kwargs.get("follow_redirects", True)))
            super().__init__(*args, **kwargs)

    class SpySmtp:
        def __init__(self, host: str, port: int, timeout: int = 10) -> None:
            smtp_calls.append((host, port))
            raise AssertionError("SMTP must not connect to blocked loopback host")

    def handler(request: httpx.Request) -> httpx.Response:
        http_calls.append(request)
        return httpx.Response(200)

    monkeypatch.setattr(httpx, "AsyncClient", SpyClient)
    monkeypatch.setattr(smtplib, "SMTP", SpySmtp)

    settings = NotificationSettings(
        enabled=True,
        ntfy_enabled=True,
        ntfy_url="http://127.0.0.1:1984",
        ntfy_topic="alerts",
        webhook_enabled=True,
        webhook_url="http://127.0.0.1:1984/hook",
        email_enabled=True,
        smtp_host="127.0.0.1",
        smtp_port=25,
        smtp_to="to@example.com",
    )
    dispatcher = NotificationDispatcher(
        load_settings=lambda: settings,
        http_transport=httpx.MockTransport(handler),
        resolver=_stub_resolver,
    )

    results = await dispatcher.send_test(settings, "cam_front")
    assert len(results) == 3
    assert all("fout" in line for line in results)
    assert http_calls == []
    assert smtp_calls == []

    await dispatcher.notify(
        NotificationEvent(
            camera_id="cam_front",
            camera_name="Voordeur",
            reason="person",
            timestamp=datetime(2026, 12, 29, 18, 0, 0, tzinfo=UTC),
        )
    )
    assert http_calls == []
    assert smtp_calls == []
    assert follow_redirects_values == [False, False]


async def test_notifier_scrubs_telegram_token_across_160_char_boundary_and_invalid_url() -> None:
    secret_token = "123456:ABC_VERY_SECRET_TELEGRAM_TOKEN"
    padded_body = ("x" * 150) + secret_token + " trailing"

    def status_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, text=padded_body)

    settings = NotificationSettings(
        enabled=True,
        telegram_enabled=True,
        telegram_bot_token=secret_token,
        telegram_chat_id="999",
    )
    dispatcher = NotificationDispatcher(
        load_settings=lambda: settings,
        http_transport=httpx.MockTransport(status_handler),
        resolver=_stub_resolver,
    )
    results = await dispatcher.send_test(settings, "cam_front")
    assert len(results) == 1
    assert secret_token not in results[0]
    assert "ABC_VERY_SECRET" not in results[0]

    def invalid_url_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.InvalidURL(f"bad url {request.url}")

    dispatcher_bad = NotificationDispatcher(
        load_settings=lambda: settings,
        http_transport=httpx.MockTransport(invalid_url_handler),
        resolver=_stub_resolver,
    )
    bad_results = await dispatcher_bad.send_test(settings, "cam_front")
    assert len(bad_results) == 1
    assert secret_token not in bad_results[0]
    assert "InvalidURL" in bad_results[0]


async def test_notifier_rejects_ntfy_topic_traversal_and_url_query() -> None:
    http_calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        http_calls.append(request)
        return httpx.Response(200)

    for bad_url, bad_topic in (
        ("https://192.0.2.51", "../admin"),
        ("https://192.0.2.51", "topic?evil=1"),
        ("https://192.0.2.51", "a/b"),
        ("https://192.0.2.51?x=1", "alerts"),
        ("https://192.0.2.51#frag", "alerts"),
    ):
        settings = NotificationSettings(
            enabled=True,
            ntfy_enabled=True,
            ntfy_url=bad_url,
            ntfy_topic=bad_topic,
        )
        dispatcher = NotificationDispatcher(
            load_settings=lambda s=settings: s,
            http_transport=httpx.MockTransport(handler),
            resolver=_stub_resolver,
        )
        results = await dispatcher.send_test(settings, "cam_front")
        assert len(results) == 1
        assert "fout" in results[0]
    assert http_calls == []


async def test_notifier_uses_separate_cooldown_keys_and_health_labels() -> None:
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
    )
    dispatcher = NotificationDispatcher(
        load_settings=lambda: settings,
        http_transport=httpx.MockTransport(handler),
        resolver=_stub_resolver,
    )
    t0 = datetime(2026, 12, 30, 10, 0, 0, tzinfo=UTC)
    await dispatcher.notify(
        NotificationEvent(
            camera_id="cam_front",
            camera_name="Voordeur",
            reason="person",
            timestamp=t0,
        )
    )
    await dispatcher.notify(
        NotificationEvent(
            camera_id="cam_front",
            camera_name="Voordeur",
            reason="camera_offline",
            timestamp=t0 + timedelta(seconds=5),
            include_snapshot=False,
            link_path="/info",
            cooldown_key="health:offline:cam_front",
        )
    )
    await dispatcher.notify(
        NotificationEvent(
            camera_id="cam_front",
            camera_name="Voordeur",
            reason="camera_recovered",
            timestamp=t0 + timedelta(seconds=10),
            include_snapshot=False,
            cooldown_key="health:recovered:cam_front",
        )
    )
    assert len(requests) == 3
    offline_req = requests[1]
    assert offline_req.headers["X-Tags"] == "warning,camera"
    assert offline_req.headers["X-Click"] == "https://ipcam.example.ts.net/info"
    assert "Camera onbereikbaar" in offline_req.content.decode("utf-8")
    assert "Open systeeminfo" in offline_req.content.decode("utf-8")
    recovered_req = requests[2]
    assert recovered_req.headers["X-Tags"] == "white_check_mark,camera"
    assert "Camera weer online" in recovered_req.content.decode("utf-8")
    assert recovered_req.headers["X-Click"] == "https://ipcam.example.ts.net/#camera=cam_front"
