"""Unit and integration tests for delivery security controls."""

import asyncio
import contextlib
import threading
from collections.abc import AsyncIterator, Mapping
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pytest import MonkeyPatch
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.types import Message
from starlette.websockets import WebSocketDisconnect

from ipcamera.delivery import app as app_module
from ipcamera.delivery.app import create_app
from ipcamera.delivery.broadcaster import AudioStatusBroadcaster
from ipcamera.delivery.security import (
    LoginRateLimiter,
    PayloadTooLargeError,
    is_same_origin_request,
    read_limited_body,
    same_camera_endpoint,
    same_http_origin,
    same_smtp_endpoint,
)
from ipcamera.infrastructure.settings import AppSettings


def _make_client(tmp_path: Path, *, auth_enabled: bool = True) -> TestClient:
    cameras_file = tmp_path / "cameras.yaml"
    cameras_file.write_text(
        """
cameras:
  - id: cam_front
    name: "Front Door Camera"
    vendor: "generic"
    model: "Bullet-4MP"
    rtsp_url: "rtsp://admin:supersecret@192.0.2.100:554/h264Preview_01_main"
    enabled: true
""",
        encoding="utf-8",
    )
    settings = AppSettings(
        cameras_file=cameras_file,
        recordings_dir=tmp_path / "recordings",
        data_dir=tmp_path / "data",
        go2rtc_config_file=tmp_path / "go2rtc.yaml",
        auth_enabled=auth_enabled,
        auth_username="admin",
        auth_password="ipcamera",
    )
    return TestClient(create_app(settings=settings, start_monitor=False))


def _assert_security_headers(headers: Mapping[str, str]) -> None:
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"
    assert headers["referrer-policy"] == "same-origin"
    assert headers["permissions-policy"] == "camera=(), microphone=(), geolocation=()"
    csp = headers["content-security-policy"]
    assert "script-src 'self'" in csp
    assert "worker-src 'self'" in csp
    assert "font-src 'self'" in csp


def test_login_rate_limiter_blocks_after_five_failures_and_resets() -> None:
    now = [100.0]
    limiter = LoginRateLimiter(
        max_failures=5,
        window_seconds=300.0,
        clock=lambda: now[0],
    )

    for _ in range(4):
        limiter.record_failure("203.0.113.10")
        assert limiter.is_blocked("203.0.113.10") is False

    limiter.record_failure("203.0.113.10")
    assert limiter.is_blocked("203.0.113.10") is True
    assert limiter.is_blocked("203.0.113.11") is False

    now[0] += 300.0
    assert limiter.is_blocked("203.0.113.10") is False

    for _ in range(5):
        limiter.record_failure("203.0.113.12")
    assert limiter.is_blocked("203.0.113.12") is True
    limiter.reset("203.0.113.12")
    assert limiter.is_blocked("203.0.113.12") is False

    bounded = LoginRateLimiter(max_failures=1, window_seconds=300.0, max_tracked_ips=2)
    bounded.record_failure("198.51.100.1")
    bounded.record_failure("198.51.100.2")
    assert bounded.is_blocked("198.51.100.1") is True
    bounded.record_failure("198.51.100.3")
    assert bounded.is_blocked("198.51.100.1") is False
    assert bounded.is_blocked("198.51.100.2") is True
    assert bounded.is_blocked("198.51.100.3") is True


def test_same_origin_request_blocks_cross_origin_and_cross_port() -> None:
    assert is_same_origin_request({}, "testserver") is True
    assert is_same_origin_request({"origin": "http://testserver"}, "testserver") is True
    assert is_same_origin_request({"origin": "http://testserver:8080"}, "testserver") is False
    assert is_same_origin_request({"origin": "https://evil.example"}, "testserver") is False
    assert is_same_origin_request({"origin": "null"}, "testserver") is False
    assert (
        is_same_origin_request(
            {"origin": "null", "sec-fetch-site": "same-origin"},
            "rpi52:7000",
            fallback_scheme="http",
        )
        is True
    )
    assert (
        is_same_origin_request(
            {"origin": "null", "sec-fetch-site": "cross-site"},
            "rpi52:7000",
            fallback_scheme="http",
        )
        is False
    )
    assert (
        is_same_origin_request(
            {"origin": "null", "sec-fetch-site": "none"},
            "rpi52:7000",
            allow_none_fetch_site=True,
            fallback_scheme="http",
        )
        is False
    )
    assert (
        is_same_origin_request(
            {
                "host": "rpi52:7000",
                "origin": "http://rpi52:7000",
                "referer": "http://rpi52:7000/login",
            },
            "rpi52:7000",
            allow_none_fetch_site=True,
            fallback_scheme="http",
        )
        is True
    )
    assert is_same_origin_request({"sec-fetch-site": "same-site"}, "testserver") is False
    assert is_same_origin_request({"sec-fetch-site": "cross-site"}, "testserver") is False
    assert is_same_origin_request({"sec-fetch-site": "same-origin"}, "testserver") is True
    assert is_same_origin_request({"sec-fetch-site": "none"}, "testserver") is False
    assert (
        is_same_origin_request(
            {"sec-fetch-site": "none"},
            "testserver",
            allow_none_fetch_site=True,
        )
        is True
    )
    assert (
        is_same_origin_request(
            {
                "x-forwarded-host": "cam.example.com:443, internal.local",
                "origin": "https://cam.example.com",
            },
            "internal:8000",
        )
        is True
    )
    assert (
        is_same_origin_request(
            {
                "x-forwarded-host": "cam.example.com",
                "origin": "https://evil.example",
            },
            "cam.example.com",
        )
        is False
    )
    assert is_same_origin_request({"referer": "http://testserver/settings"}, "testserver") is True
    assert (
        is_same_origin_request({"referer": "https://evil.example/settings"}, "testserver") is False
    )
    assert (
        is_same_origin_request(
            {"host": "example.com:80", "origin": "https://example.com"},
            "example.com:80",
        )
        is False
    )
    assert (
        is_same_origin_request(
            {
                "x-forwarded-proto": "https",
                "x-forwarded-host": "cam.example.com",
                "origin": "http://cam.example.com",
            },
            "internal:8000",
        )
        is False
    )
    # Fallback scheme enforcement when x-forwarded-proto is absent vs present.
    assert (
        is_same_origin_request(
            {"origin": "https://testserver"},
            "testserver",
            fallback_scheme="http",
        )
        is False
    )
    assert (
        is_same_origin_request(
            {"origin": "https://cam.example.com", "x-forwarded-proto": "https"},
            "cam.example.com",
            fallback_scheme="http",
        )
        is True
    )
    # Malformed IPv6, userinfo, and path-bearing Host/Origin values must be rejected.
    assert is_same_origin_request({"origin": "http://[::1"}, "testserver") is False
    assert is_same_origin_request({"origin": "http://user:pass@testserver"}, "testserver") is False
    assert (
        is_same_origin_request(
            {"origin": "http://testserver", "host": "user@testserver"},
            "testserver",
        )
        is False
    )
    assert (
        is_same_origin_request(
            {"origin": "http://testserver", "host": "testserver/evil"},
            "testserver",
        )
        is False
    )
    assert (
        same_http_origin("https://[broken", "https://example.com") is False
    )
    # Duplicate Origin headers must be rejected.
    dup_origin = Headers(
        raw=[
            (b"origin", b"http://testserver"),
            (b"origin", b"https://evil.example"),
        ]
    )
    assert is_same_origin_request(dup_origin, "testserver") is False


def test_endpoint_identity_helpers() -> None:
    rtsp = "rtsp://admin:pw@192.0.2.10:554/stream1"
    assert same_camera_endpoint(rtsp, "192.0.2.10", 554, "admin") is True
    assert same_camera_endpoint(rtsp, "192.0.2.11", 554, "admin") is False
    assert same_camera_endpoint(rtsp, "192.0.2.10", 8554, "admin") is False
    assert same_camera_endpoint(rtsp, "192.0.2.10", 554, "viewer") is False
    assert same_camera_endpoint("rtsp://admin:pw@cam.local/live", "CAM.LOCAL", 554, "admin") is True
    assert (
        same_camera_endpoint(
            "rtsp://admin:pw@192.0.2.10:badport/stream", "192.0.2.10", 554, "admin"
        )
        is False
    )

    assert (
        same_http_origin("https://ntfy.example.com/a", "https://ntfy.example.com:443/b") is True
    )
    assert same_http_origin("http://ntfy.example.com/a", "https://ntfy.example.com/a") is False
    assert same_http_origin("https://ntfy.example.com/a", "https://evil.example.com/a") is False
    assert (
        same_http_origin("https://ntfy.example.com:8443/a", "https://ntfy.example.com/a") is False
    )
    assert same_http_origin("", "https://ntfy.example.com/a") is False

    assert (
        same_smtp_endpoint("mail.example.com", 587, "user", "MAIL.EXAMPLE.COM", 587, "user") is True
    )
    assert (
        same_smtp_endpoint("mail.example.com", 587, "user", "mail.other.com", 587, "user") is False
    )
    assert (
        same_smtp_endpoint("mail.example.com", 587, "user", "mail.example.com", 465, "user")
        is False
    )
    assert (
        same_smtp_endpoint("mail.example.com", 587, "user", "mail.example.com", 587, "other")
        is False
    )


def test_security_headers_csp_and_static_html_auth_boundary(tmp_path: Path) -> None:
    with _make_client(tmp_path, auth_enabled=True) as client:
        offline = client.get("/static/offline.html")
        assert offline.status_code == 200
        _assert_security_headers(offline.headers)

        worker = client.get("/static/pip-worker.js")
        assert worker.status_code == 200
        _assert_security_headers(worker.headers)

        for name in ("index", "settings", "recordings", "info"):
            resp = client.get(f"/static/{name}.html", follow_redirects=False)
            assert resp.status_code == 303
            assert resp.headers["location"] == "/login"
            _assert_security_headers(resp.headers)

        unauth_api = client.get("/api/cameras")
        assert unauth_api.status_code == 401
        _assert_security_headers(unauth_api.headers)
        assert unauth_api.headers["cache-control"] == "no-store"

        unauth_root = client.get("/", follow_redirects=False)
        assert unauth_root.status_code == 303
        assert unauth_root.headers["location"] == "/login"
        _assert_security_headers(unauth_root.headers)
        assert unauth_root.headers["cache-control"] == "no-store"

        login_resp = client.post(
            "/login",
            data={"username": "admin", "password": "ipcamera"},
            follow_redirects=False,
        )
        assert login_resp.status_code == 303

        api_resp = client.get("/api/cameras")
        assert api_resp.status_code == 200
        _assert_security_headers(api_resp.headers)
        assert api_resp.headers["cache-control"] == "no-store"

        root_resp = client.get("/")
        assert root_resp.status_code == 200
        _assert_security_headers(root_resp.headers)
        assert root_resp.headers["cache-control"] == "no-store"

        for page in ("/recordings", "/settings", "/info"):
            page_resp = client.get(page)
            assert page_resp.status_code == 200
            _assert_security_headers(page_resp.headers)
            assert page_resp.headers["cache-control"] == "no-store"


def test_csrf_and_ws_origin_reject_cross_origin(tmp_path: Path) -> None:
    with _make_client(tmp_path, auth_enabled=True) as client:
        cross_origin = client.post(
            "/logout",
            headers={"origin": "https://evil.example"},
            follow_redirects=False,
        )
        assert cross_origin.status_code == 403
        _assert_security_headers(cross_origin.headers)

        same_site = client.post(
            "/logout",
            headers={"sec-fetch-site": "same-site"},
            follow_redirects=False,
        )
        assert same_site.status_code == 403
        _assert_security_headers(same_site.headers)

        with (
            pytest.raises(WebSocketDisconnect) as exc_info,
            client.websocket_connect(
                "/ws/audio-levels",
                headers={"origin": "https://evil.example"},
            ),
        ):
            pass
        assert exc_info.value.code == 1008

        with (
            pytest.raises(WebSocketDisconnect) as stream_exc,
            client.websocket_connect(
                "/ws/stream/cam_front",
                headers={"origin": "https://evil.example"},
            ),
        ):
            pass
        assert stream_exc.value.code == 1008

        # Valid same-origin authenticated WebSocket handshake succeeds.
        login = client.post(
            "/login",
            data={"username": "admin", "password": "ipcamera"},
            follow_redirects=False,
        )
        assert login.status_code == 303
        with client.websocket_connect(
            "/ws/audio-levels",
            headers={"origin": "http://testserver"},
        ):
            pass


def test_login_rate_limit_and_body_and_clips_limit_caps(tmp_path: Path) -> None:
    with _make_client(tmp_path, auth_enabled=True) as client:
        oversized_login = client.post(
            "/login",
            content=b"a" * 9000,
            headers={"content-type": "application/x-www-form-urlencoded"},
            follow_redirects=False,
        )
        assert oversized_login.status_code == 413
        _assert_security_headers(oversized_login.headers)

        for _ in range(5):
            bad = client.post(
                "/login",
                data={"username": "admin", "password": "wrong"},
                follow_redirects=False,
            )
            assert bad.status_code == 303

        blocked = client.post(
            "/login",
            data={"username": "admin", "password": "ipcamera"},
            follow_redirects=False,
        )
        assert blocked.status_code == 429
        assert blocked.headers["retry-after"] == "300"

    with _make_client(tmp_path, auth_enabled=False) as client:
        assert client.get("/api/clips?limit=0").status_code == 422
        assert client.get("/api/clips?limit=9999").status_code == 422

        oversized_sdp = client.post(
            "/api/webrtc/cam_front",
            content=b"v" * 70000,
            headers={"content-type": "application/sdp"},
        )
        assert oversized_sdp.status_code == 413

        invalid_utf8_sdp = client.post(
            "/api/webrtc/cam_front",
            content=b"\xff\xfe",
            headers={"content-type": "application/sdp"},
        )
        assert invalid_utf8_sdp.status_code == 400
        assert invalid_utf8_sdp.text == "Invalid SDP encoding"


@pytest.mark.asyncio
async def test_read_limited_body_enforces_streaming_cap_without_accurate_length() -> None:
    def _make_request(chunks: list[bytes], content_length: str | None) -> Request:
        pending = list(chunks)

        async def _receive() -> Message:
            if pending:
                body = pending.pop(0)
                return {"type": "http.request", "body": body, "more_body": bool(pending)}
            return {"type": "http.request", "body": b"", "more_body": False}

        headers: list[tuple[bytes, bytes]] = []
        if content_length is not None:
            headers.append((b"content-length", content_length.encode("ascii")))
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/login",
            "headers": headers,
        }
        return Request(scope, _receive)

    missing_len = _make_request([b"1234", b"5678"], content_length=None)
    with pytest.raises(PayloadTooLargeError):
        await read_limited_body(missing_len, max_bytes=6)

    understated = _make_request([b"1234", b"5678"], content_length="4")
    with pytest.raises(PayloadTooLargeError):
        await read_limited_body(understated, max_bytes=6)


@pytest.mark.asyncio
async def test_broadcaster_rejects_clients_beyond_max_clients() -> None:
    class _FakeWebSocket:
        def __init__(self, gate: asyncio.Event | None = None) -> None:
            self.accepted = False
            self.closed_code: int | None = None
            self._gate = gate

        async def accept(self) -> None:
            if self._gate is not None:
                await self._gate.wait()
            self.accepted = True

        async def close(self, code: int = 1000) -> None:
            self.closed_code = code

    broadcaster = AudioStatusBroadcaster(max_clients=2)
    ws1, ws2, ws3 = _FakeWebSocket(), _FakeWebSocket(), _FakeWebSocket()

    assert await broadcaster.connect(ws1) is True  # type: ignore[arg-type]
    assert await broadcaster.connect(ws2) is True  # type: ignore[arg-type]
    assert await broadcaster.connect(ws3) is False  # type: ignore[arg-type]
    assert ws1.accepted is True
    assert ws2.accepted is True
    assert ws3.accepted is False
    assert ws3.closed_code == 1013

    # Concurrent connects must not exceed max_clients while awaiting accept().
    gate = asyncio.Event()
    concurrent = AudioStatusBroadcaster(max_clients=1)
    c1, c2 = _FakeWebSocket(gate=gate), _FakeWebSocket(gate=gate)
    t1 = asyncio.create_task(concurrent.connect(c1))  # type: ignore[arg-type]
    await asyncio.sleep(0)
    t2 = asyncio.create_task(concurrent.connect(c2))  # type: ignore[arg-type]
    await asyncio.sleep(0)
    gate.set()
    r1, r2 = await asyncio.gather(t1, t2)
    assert (r1, r2) == (True, False)
    assert c2.closed_code == 1013

    # Disconnecting frees the slot for subsequent clients.
    concurrent.disconnect(c1)  # type: ignore[arg-type]
    c3 = _FakeWebSocket()
    assert await concurrent.connect(c3) is True  # type: ignore[arg-type]


def test_stream_ws_enforces_max_clients_and_releases_on_disconnect(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    loops: list[asyncio.AbstractEventLoop] = []
    releases: list[asyncio.Event] = []
    exited: list[threading.Event] = []

    class _FakeUpstream:
        def __init__(self, release: asyncio.Event) -> None:
            self._release = release

        async def send(self, _data: object) -> None:
            return None

        def __aiter__(self) -> AsyncIterator[bytes]:
            return self._wait()

        async def _wait(self) -> AsyncIterator[bytes]:
            await self._release.wait()
            if False:
                yield b""

    @contextlib.asynccontextmanager
    async def _fake_connect(*_args: object, **_kwargs: object) -> AsyncIterator[_FakeUpstream]:
        release = asyncio.Event()
        done = threading.Event()
        loops.append(asyncio.get_running_loop())
        releases.append(release)
        exited.append(done)
        try:
            yield _FakeUpstream(release)
        finally:
            done.set()

    monkeypatch.setattr(app_module, "_MAX_STREAM_WS_CLIENTS", 1)
    monkeypatch.setattr(app_module.websockets, "connect", _fake_connect)

    with _make_client(tmp_path, auth_enabled=False) as client:
        with client.websocket_connect("/ws/stream/cam_front"):
            with (
                pytest.raises(WebSocketDisconnect) as exc_info,
                client.websocket_connect("/ws/stream/cam_front"),
            ):
                pass
            assert exc_info.value.code == 1013
            loops[0].call_soon_threadsafe(releases[0].set)
            assert exited[0].wait(timeout=2.0)

        # After the first stream closes, the slot must be released.
        with client.websocket_connect("/ws/stream/cam_front"):
            loops[1].call_soon_threadsafe(releases[1].set)
            assert exited[1].wait(timeout=2.0)


def test_lan_http_login_and_post_login_access_on_custom_port(tmp_path: Path) -> None:
    cameras_file = tmp_path / "cameras.yaml"
    cameras_file.write_text(
        """
cameras:
  - id: cam_front
    name: "Front Door Camera"
    vendor: "generic"
    model: "Bullet-4MP"
    rtsp_url: "rtsp://admin:supersecret@192.0.2.100:554/h264Preview_01_main"
    enabled: true
""",
        encoding="utf-8",
    )
    settings = AppSettings(
        cameras_file=cameras_file,
        recordings_dir=tmp_path / "recordings",
        data_dir=tmp_path / "data",
        go2rtc_config_file=tmp_path / "go2rtc.yaml",
        auth_enabled=True,
        auth_username="admin",
        auth_password="ipcamera",
    )
    with TestClient(
        create_app(settings=settings, start_monitor=False),
        base_url="http://rpi52:7000",
    ) as client:
        login_page = client.get("/login")
        assert login_page.status_code == 200
        assert login_page.headers["referrer-policy"] == "same-origin"
        assert login_page.headers["cache-control"] == "no-store"

        login_resp = client.post(
            "/login",
            data={"username": "admin", "password": "ipcamera"},
            headers={
                "origin": "http://rpi52:7000",
                "referer": "http://rpi52:7000/login",
            },
            follow_redirects=False,
        )
        assert login_resp.status_code == 303
        assert login_resp.headers["location"] == "/"
        set_cookie = login_resp.headers["set-cookie"]
        assert "ipcam_session=" in set_cookie
        assert "; secure" not in set_cookie.lower()

        assert client.get("/").status_code == 200
        assert client.get("/api/cameras").status_code == 200

        logout_resp = client.post(
            "/logout",
            headers={"origin": "http://rpi52:7000"},
            follow_redirects=False,
        )
        assert logout_resp.status_code == 303
        assert logout_resp.headers["location"] == "/login"


def test_ws_origin_rejection_logs_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    cameras_file = tmp_path / "cameras.yaml"
    cameras_file.write_text("cameras: []\n", encoding="utf-8")
    settings = AppSettings(
        cameras_file=cameras_file,
        recordings_dir=tmp_path / "recordings",
        data_dir=tmp_path / "data",
        go2rtc_config_file=tmp_path / "go2rtc.yaml",
        auth_enabled=False,
    )
    with (
        caplog.at_level(logging.WARNING),
        TestClient(create_app(settings=settings, start_monitor=False)) as client,
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect(
            "/ws/audio-levels",
            headers={"origin": "https://evil.example"},
        ),
    ):
        pass

    assert "WebSocket origin rejected" in caplog.text
    assert "/ws/audio-levels" in caplog.text
