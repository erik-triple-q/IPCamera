# Track A — Security & Safety Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. Note: per repository user rules, **never run `git commit` or `git push` autonomously** — only commit when explicitly asked by Erik.

**Goal:** Close the critical go2rtc HLS proxy traversal vulnerability and harden IPCamera's authentication, sessions, CSRF/Origin checks, SSRF/secret-reuse defenses, SMTP TLS, CSP + local fonts, XSS escaping, supply-chain checksums, Docker runtime, and emergency disk-space floor.

**Architecture:** Introduce two small, dependency-free security modules — `src/ipcamera/delivery/security.py` (headers/CSP, CSRF/Origin, WebSocket origin check, login rate limiter, bounded body reads, endpoint identity matching) and `src/ipcamera/infrastructure/network_guard.py` (IP/DNS SSRF blocking) — and wire them cleanly into existing delivery, infrastructure, application, frontend, script, deploy, and CI files using strict TDD (Red → Green → Refactor).

**Tech Stack:** Python 3.14, FastAPI, Starlette, Pydantic v2, httpx, SQLite, vanilla JS/CSS (zero build step), Docker Compose, GitHub Actions, uv / ruff / mypy / pytest.

**Spec:** [`docs/plans/2026-12-29-track-a-security-hardening-design.md`](2026-12-29-track-a-security-hardening-design.md)

---

## Important Codebase Pitfalls (Read Before Editing)

1. Existing tests in `tests/delivery/test_api.py` call `POST /login` and `POST /logout` via `TestClient` **without** `Origin` or `Sec-Fetch-Site` headers. CSRF checks must reject mismatched Fetch Metadata / `Origin` / `Referer` headers when present, not reject absent headers from non-browser clients.
2. Existing tests in `tests/delivery/test_api.py:24` use RFC 5737 test IPs (`192.0.2.100`, `192.0.2.101`). `is_ip_allowed()` must check `is_unspecified`, `is_link_local`, `is_multicast`, and `is_loopback` — **not** `is_private` or `is_reserved` — so LAN, Tailscale (`100.64.0.0/10`), and test IPs remain allowed.
3. `tests/delivery/test_api.py:670` asserts the exact string `"/static/styles.css?v=63"`. Update it when bumping to `?v=64` in Task 8.
4. `sw.js` precaches `/static/offline.html` (and new `/static/offline.js?v=1`) even while logged out on `/login`. `auth_middleware` must allow `/static/offline.html` and non-HTML static assets while blocking `/static/{index,recordings,settings,info}.html`.
5. `deploy/docker-compose.yml` adds `read_only: true` with `../src:/app/src:ro`, so it must include `tmpfs: [/tmp, /home/ipcam/.cache]` and `PYTHONDONTWRITEBYTECODE: "1"`.
6. Never guess upstream commit SHAs or release zip SHA-256 hashes in Task 9 — resolve and verify them live from upstream before editing `scripts/install_yamnet.sh`, `scripts/install_yolo.sh`, and `scripts/dev.sh`.

---

## File Map

| Action | Path | Responsibility |
| --- | --- | --- |
| Create | `src/ipcamera/delivery/security.py` | CSP & security headers, CSRF/Origin & WS origin checks, `LoginRateLimiter`, `read_limited_body`, `same_*` endpoint helpers |
| Create | `src/ipcamera/infrastructure/network_guard.py` | `OutboundTargetError`, `is_ip_allowed`, `validate_outbound_host`, `validate_outbound_url` |
| Create | `src/ipcamera/delivery/static/login.js` | Externalized login error banner toggle (replaces inline script) |
| Create | `src/ipcamera/delivery/static/offline.js` | Externalized offline retry & `online` reload handlers (replaces inline script & `onclick`) |
| Create | `src/ipcamera/delivery/static/fonts/*.woff2` | Self-hosted IBM Plex Sans & Mono (latin, 400/500/600/700) |
| Modify | `src/ipcamera/delivery/auth.py` | Password-bound HMAC key derivation + 4-part epoch-checked session tokens |
| Modify | `src/ipcamera/infrastructure/settings.py` | `allowed_loopback_ports`, empty-password fail-fast, default-password warning, atomic `0o600` `.auth_secret` |
| Modify | `src/ipcamera/infrastructure/sqlite_repo.py` | `load_session_epoch()`, `bump_session_epoch()`, `0o600` on DB file |
| Modify | `src/ipcamera/domain/models.py` | Strict `Camera.id` pattern + `rtsp://`/`rtsps://` URL validator |
| Modify | `src/ipcamera/delivery/schemas.py` | Strict `host`/`path`/`URL` validators, `max_length` caps, IPv6 bracketing in `build_rtsp_url` |
| Modify | `src/ipcamera/infrastructure/rtsp_probe.py` | Outbound SSRF check before `ffprobe` + broadened `_RTSP_CRED_RE` |
| Modify | `src/ipcamera/infrastructure/notifier.py` | Outbound SSRF check, `follow_redirects=False`, verified SMTP STARTTLS `SSLContext`, scrubbed Telegram transport errors |
| Modify | `src/ipcamera/application/maintenance.py` | Emergency `< 3.0%` free-disk cleanup overriding `protect_manual_recordings` |
| Modify | `src/ipcamera/delivery/broadcaster.py` | `max_clients=32` connection cap (close `1013`) |
| Modify | `src/ipcamera/delivery/app.py` | HLS proxy allowlist, generic 502s, static HTML auth guard, security/CSRF middleware, login rate limit, body/query/cache caps, session epoch, SSRF & secret-reuse wiring, probe semaphore |
| Modify | `src/ipcamera/infrastructure/go2rtc.py` | Atomic `0o600` write for `go2rtc.yaml` |
| Modify | `src/ipcamera/delivery/static/camera-identity.js` | Export `window.escapeHtml = escapeText` |
| Modify | `src/ipcamera/delivery/static/app.js` | Escape all dynamic `innerHTML` interpolations |
| Modify | `src/ipcamera/delivery/static/recordings.js` | Escape all dynamic `innerHTML` interpolations |
| Modify | `src/ipcamera/delivery/static/styles.css` | `@font-face` rules for local IBM Plex WOFF2 |
| Modify | `src/ipcamera/delivery/static/{index,recordings,settings,info,login,offline}.html` | Remove Google Fonts `<link>` tags, remove inline scripts, bump `?v=` params |
| Modify | `src/ipcamera/delivery/static/sw.js` | Precache `/static/offline.js?v=1`, bump cache to `ipcamera-shell-v2` |
| Modify | `scripts/install_yamnet.sh`, `scripts/install_yolo.sh`, `scripts/dev.sh` | Pin commit SHAs/versions + SHA-256 verification |
| Modify | `deploy/entrypoint.sh`, `deploy/docker-compose.yml` | `umask 077`, `cap_drop: [ALL]`, `no-new-privileges`, `read_only`, `tmpfs`, `pids_limit`, `mem_limit`, `PYTHONDONTWRITEBYTECODE` |
| Modify | `.github/workflows/ci.yml` | `permissions: contents: read`, `node --check`, `uvx pip-audit` |
| Modify | `SECURITY.md`, `docs/configuration.md` | Document `IPCAM_ALLOWED_LOOPBACK_PORTS`, session revocation, emergency disk floor |
| Create | `tests/delivery/test_security.py`, `tests/delivery/test_auth.py`, `tests/infrastructure/test_network_guard.py` | Dedicated security, auth, and SSRF test suites |
| Modify | `tests/delivery/test_api.py`, `tests/infrastructure/test_rtsp_probe.py`, `tests/infrastructure/test_notifier.py`, `tests/application/test_maintenance.py` | Regression tests for Tasks 1, 5, 6, 8 |

---

### Task 1: Close Critical go2rtc HLS Proxy Path Traversal & Error Scrubbing

**Files:**
- Modify: `src/ipcamera/delivery/app.py:870-955`
- Test: `tests/delivery/test_api.py`

- [ ] **Step 1: Write failing regression tests in `tests/delivery/test_api.py`**

Append to `tests/delivery/test_api.py`:

```python
def test_hls_proxy_rejects_path_traversal_and_strips_extra_query_params(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    seen: list[tuple[str, dict[str, str]]] = []

    class FakeResp:
        content = b"#EXTM3U\n"
        headers = {"content-type": "application/vnd.apple.mpegurl"}

        def raise_for_status(self) -> None:
            return None

    class FakeClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def __aenter__(self) -> "FakeClient":
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def get(self, path: str, params: dict[str, str] | None = None) -> FakeResp:
            seen.append((path, dict(params or {})))
            return FakeResp()

    monkeypatch.setattr(app_module.httpx, "AsyncClient", FakeClient)

    with _make_client(tmp_path) as client:
        for bad in ("../config", "..%2Fconfig", "a/b.ts", "config", ".hidden.ts"):
            resp = client.get(f"/api/hls/hls/{bad}")
            assert resp.status_code in {400, 404}, (bad, resp.status_code)
        assert seen == []

        ok = client.get("/api/hls/hls/playlist.m3u8?id=abc&n=1&src=evil&foo=bar")
        assert ok.status_code == 200
        assert seen == [("/api/hls/playlist.m3u8", {"id": "abc", "n": "1"})]


def test_proxy_502_does_not_leak_internal_go2rtc_url(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    import httpx

    async def boom(*args: object, **kwargs: object) -> str:
        raise httpx.ConnectError("All connection attempts failed for http://127.0.0.1:1984/api/webrtc")

    monkeypatch.setattr(app_module.Go2RtcClient, "webrtc_offer", boom)

    with _make_client(tmp_path) as client:
        resp = client.post("/api/webrtc/cam_front", content="v=0")
        assert resp.status_code == 502
        assert "127.0.0.1" not in resp.text
        assert "1984" not in resp.text
        assert resp.json()["detail"] == "Upstream stream error"
```

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run pytest tests/delivery/test_api.py -k "hls_proxy_rejects or proxy_502_does_not_leak" -v`
Expected: FAIL (`../config` / `config` hit `FakeClient` or `502` leaks `127.0.0.1:1984`).

- [ ] **Step 3: Implement strict HLS segment validation, query allowlist, and generic 502 details in `src/ipcamera/delivery/app.py`**

Add near module constants at top of `src/ipcamera/delivery/app.py`:

```python
import re

_GO2RTC_HLS_SUBPATH_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]*\.(?:m3u8|ts|mp4|m4s)$")
_GO2RTC_HLS_ALLOWED_PARAMS = frozenset({"id", "n", "m", "mp4"})
```

Replace the 502 error strings in `webrtc_signaling`, `mp4_stream`, `hls_master`, and update `hls_segment`:

```python
        try:
            sdp_answer = await go2rtc.webrtc_offer(browser_stream_name(cam, quality), sdp_offer)
        except httpx.HTTPError as exc:
            logger.warning("go2rtc WebRTC proxy failed for %s: %s", camera_id, type(exc).__name__)
            raise HTTPException(status_code=502, detail="Upstream stream error") from exc
```

```python
        except httpx.HTTPError as exc:
            await client.aclose()
            logger.warning("go2rtc MP4 proxy failed for %s: %s", camera_id, type(exc).__name__)
            raise HTTPException(status_code=502, detail="Upstream stream error") from exc
```

```python
            except httpx.HTTPError as exc:
                logger.warning("go2rtc HLS master proxy failed for %s: %s", src, type(exc).__name__)
                raise HTTPException(status_code=502, detail="Upstream stream error") from exc
```

```python
    @app.get("/api/hls/hls/{subpath:path}")
    async def hls_segment(subpath: str, request: Request) -> Response:
        if _GO2RTC_HLS_SUBPATH_RE.fullmatch(subpath) is None:
            raise HTTPException(status_code=400, detail="Invalid HLS segment path")
        filtered_params = {
            k: v for k, v in request.query_params.items() if k in _GO2RTC_HLS_ALLOWED_PARAMS
        }
        async with httpx.AsyncClient(base_url=cfg.go2rtc_url, timeout=35.0) as client:
            try:
                resp = await client.get(f"/api/hls/{subpath}", params=filtered_params)
                resp.raise_for_status()
            except httpx.HTTPStatusError as exc:
                raise HTTPException(
                    status_code=exc.response.status_code,
                    detail="HLS segment or session not found",
                ) from exc
            except httpx.HTTPError as exc:
                logger.warning("go2rtc HLS segment proxy failed: %s", type(exc).__name__)
                raise HTTPException(status_code=502, detail="Upstream stream error") from exc
        return Response(
            content=resp.content,
            media_type=resp.headers.get("content-type", "application/octet-stream"),
        )
```

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/delivery/test_api.py -k "hls_proxy_rejects or proxy_502_does_not_leak" -v`
Expected: PASS.

---

### Task 2: Delivery Security Module — Headers, Strict CSP, CSRF/Origin Guard, Login Rate Limiter & Body/Query/WS Caps

**Files:**
- Create: `src/ipcamera/delivery/security.py`
- Modify: `src/ipcamera/delivery/broadcaster.py:13-26`
- Modify: `src/ipcamera/delivery/app.py` (middleware, `/login`, `/api/webrtc/{camera_id}`, `/api/clips`, `/ws/*`, `clip_codec_cache` cap)
- Test: `tests/delivery/test_security.py`

- [ ] **Step 1: Write failing tests in `tests/delivery/test_security.py`**

```python
"""Tests for delivery security helpers, headers, CSP, CSRF, rate limiting, and caps."""

from pathlib import Path

from fastapi.testclient import TestClient

from ipcamera.delivery.app import create_app
from ipcamera.delivery.security import (
    LoginRateLimiter,
    is_same_origin_request,
    same_camera_endpoint,
    same_http_origin,
    same_smtp_endpoint,
)
from ipcamera.infrastructure.settings import AppSettings


def _client(tmp_path: Path, *, auth_enabled: bool = True) -> TestClient:
    cameras_file = tmp_path / "cameras.yaml"
    cameras_file.write_text(
        """
cameras:
  - id: cam_front
    name: "Front"
    vendor: "generic"
    model: "Cam"
    rtsp_url: "rtsp://admin:secret@192.0.2.100:554/stream1"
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
        auth_password="strong-test-password-123",
    )
    return TestClient(create_app(settings=settings, start_monitor=False))


def test_login_rate_limiter_blocks_after_five_failures_and_resets() -> None:
    now = [100.0]
    limiter = LoginRateLimiter(max_failures=5, window_seconds=300.0, clock=lambda: now[0])

    for _ in range(4):
        limiter.record_failure("10.0.0.5")
        assert not limiter.is_blocked("10.0.0.5")

    limiter.record_failure("10.0.0.5")
    assert limiter.is_blocked("10.0.0.5")
    assert not limiter.is_blocked("10.0.0.6")

    now[0] += 301.0
    assert not limiter.is_blocked("10.0.0.5")

    for _ in range(5):
        limiter.record_failure("10.0.0.5")
    assert limiter.is_blocked("10.0.0.5")
    limiter.reset("10.0.0.5")
    assert not limiter.is_blocked("10.0.0.5")


def test_same_origin_request_blocks_cross_origin_and_cross_port() -> None:
    assert is_same_origin_request({}, "pi.local:7000")
    assert is_same_origin_request({"origin": "http://pi.local:7000"}, "pi.local:7000")
    assert not is_same_origin_request({"origin": "http://pi.local:8080"}, "pi.local:7000")
    assert not is_same_origin_request({"origin": "https://evil.example"}, "pi.local:7000")
    assert not is_same_origin_request({"sec-fetch-site": "same-site"}, "pi.local:7000")
    assert not is_same_origin_request({"sec-fetch-site": "cross-site"}, "pi.local:7000")
    assert is_same_origin_request({"sec-fetch-site": "same-origin"}, "pi.local:7000")
    assert is_same_origin_request(
        {"origin": "https://cam.ts.net", "x-forwarded-host": "cam.ts.net"},
        "127.0.0.1:7000",
    )
    assert is_same_origin_request(
        {"sec-fetch-site": "none"},
        "pi.local:7000",
        allow_none_fetch_site=True,
    )


def test_endpoint_identity_helpers() -> None:
    assert same_camera_endpoint("rtsp://u:p@192.0.2.10:554/s1", "192.0.2.10", 554, "u")
    assert not same_camera_endpoint("rtsp://u:p@192.0.2.10:554/s1", "192.0.2.99", 554, "u")
    assert not same_camera_endpoint("rtsp://u:p@192.0.2.10:554/s1", "192.0.2.10", 555, "u")
    assert not same_camera_endpoint("rtsp://u:p@192.0.2.10:554/s1", "192.0.2.10", 554, "other")
    assert same_http_origin("https://ntfy.sh/topic1", "https://ntfy.sh:443/topic2")
    assert not same_http_origin("https://ntfy.sh/topic1", "https://evil.example/topic1")
    assert same_smtp_endpoint("smtp.example.com", 587, "a", "SMTP.EXAMPLE.COM", 587, "a")
    assert not same_smtp_endpoint("smtp.example.com", 587, "a", "evil.example", 587, "a")


def test_security_headers_csp_and_static_html_auth_boundary(tmp_path: Path) -> None:
    with _client(tmp_path, auth_enabled=True) as client:
        login_resp = client.get("/login")
        assert login_resp.status_code == 200
        assert login_resp.headers["x-content-type-options"] == "nosniff"
        assert login_resp.headers["x-frame-options"] == "DENY"
        assert login_resp.headers["referrer-policy"] == "no-referrer"
        assert "script-src 'self'" in login_resp.headers["content-security-policy"]
        assert "font-src 'self'" in login_resp.headers["content-security-policy"]

        # Unauthenticated offline.html is allowed (SW precache), app HTML shells are blocked
        assert client.get("/static/offline.html").status_code == 200
        for shell in (
            "/static/index.html",
            "/static/settings.html",
            "/static/recordings.html",
            "/static/info.html",
        ):
            r = client.get(shell, follow_redirects=False)
            assert r.status_code == 303, shell
            assert r.headers["location"] == "/login"

        # Private API responses carry Cache-Control: no-store
        assert client.post(
            "/login",
            data={"username": "admin", "password": "strong-test-password-123"},
            follow_redirects=False,
        ).status_code == 303
        api_resp = client.get("/api/cameras")
        assert api_resp.status_code == 200
        assert api_resp.headers.get("cache-control") == "no-store"
        page_resp = client.get("/")
        assert page_resp.headers.get("cache-control") == "no-store"


def test_csrf_and_ws_origin_reject_cross_origin(tmp_path: Path) -> None:
    with _client(tmp_path, auth_enabled=True) as client:
        client.post(
            "/login",
            data={"username": "admin", "password": "strong-test-password-123"},
            follow_redirects=False,
        )
        bad_post = client.post("/logout", headers={"Origin": "https://evil.example"})
        assert bad_post.status_code == 403

        bad_port = client.post("/logout", headers={"Sec-Fetch-Site": "same-site"})
        assert bad_port.status_code == 403

        try:
            with client.websocket_connect(
                "/ws/audio-levels",
                headers={"Origin": "https://evil.example"},
            ):
                raise AssertionError("Expected cross-origin WebSocket to be rejected")
        except Exception:
            pass


def test_login_rate_limit_and_body_and_clips_limit_caps(tmp_path: Path) -> None:
    with _client(tmp_path, auth_enabled=True) as client:
        oversized = "a" * 9000
        too_big = client.post("/login", content=oversized)
        assert too_big.status_code == 413

        for _ in range(5):
            r = client.post(
                "/login",
                data={"username": "admin", "password": "wrong"},
                follow_redirects=False,
            )
            assert r.status_code == 303
        blocked = client.post(
            "/login",
            data={"username": "admin", "password": "strong-test-password-123"},
            follow_redirects=False,
        )
        assert blocked.status_code == 429

    with _client(tmp_path, auth_enabled=False) as open_client:
        assert open_client.get("/api/clips?limit=0").status_code == 422
        assert open_client.get("/api/clips?limit=9999").status_code == 422
        assert open_client.post("/api/webrtc/cam_front", content="x" * 70000).status_code == 413
```

- [ ] **Step 2: Run test to verify failure**

Run: `uv run pytest tests/delivery/test_security.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ipcamera.delivery.security'`.

- [ ] **Step 3: Create `src/ipcamera/delivery/security.py`**

```python
"""HTTP/WebSocket security headers, CSRF origin validation, rate limiting, and body caps."""

import time
from collections import OrderedDict, deque
from collections.abc import Callable, Mapping
from urllib.parse import urlsplit

from fastapi import Request, Response, WebSocket

from ipcamera.delivery.schemas import parse_rtsp_url

CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "media-src 'self' blob:; "
    "connect-src 'self' ws: wss:; "
    "font-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)

_AUTH_HTML_PATHS = frozenset({"/", "/recordings", "/settings", "/info"})
_STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
LOGIN_MAX_BODY_BYTES = 8 * 1024
WEBRTC_MAX_BODY_BYTES = 64 * 1024


class PayloadTooLargeError(Exception):
    """Raised when a request body exceeds its configured byte limit."""


def apply_security_headers(response: Response, path: str) -> None:
    """Attach baseline hardening headers and private Cache-Control rules."""
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault("Content-Security-Policy", CSP_POLICY)
    if path.startswith("/api/") or path in _AUTH_HTML_PATHS:
        response.headers.setdefault("Cache-Control", "no-store")


def _normalize_host_port(netloc: str, scheme: str = "") -> str:
    raw = netloc.strip().lower()
    if not raw:
        return ""
    parsed = urlsplit(f"{scheme or 'http'}://{raw}")
    host = (parsed.hostname or "").lower()
    if not host:
        return ""
    if ":" in host:
        host = f"[{host}]"
    port = parsed.port
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443) or port is None:
        return host
    return f"{host}:{port}"


def _effective_request_host(headers: Mapping[str, str], fallback_host: str) -> str:
    forwarded = headers.get("x-forwarded-host", "").split(",")[0].strip()
    candidate = forwarded or headers.get("host", "").strip() or fallback_host
    proto = headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return _normalize_host_port(candidate, proto)


def is_same_origin_request(
    headers: Mapping[str, str],
    fallback_host: str,
    *,
    allow_none_fetch_site: bool = False,
) -> bool:
    """Validate Fetch Metadata / Origin / Referer headers when present."""
    lower = {k.lower(): v for k, v in headers.items()}
    fetch_site = lower.get("sec-fetch-site", "").strip().lower()
    if fetch_site:
        allowed_sites = {"same-origin", "none"} if allow_none_fetch_site else {"same-origin"}
        if fetch_site not in allowed_sites:
            return False

    expected = _effective_request_host(lower, fallback_host)
    origin = lower.get("origin", "").strip()
    if origin:
        if origin.lower() == "null":
            return False
        parsed = urlsplit(origin)
        actual = _normalize_host_port(parsed.netloc, parsed.scheme.lower())
        return bool(expected) and actual == expected

    referer = lower.get("referer", "").strip()
    if referer:
        parsed = urlsplit(referer)
        actual = _normalize_host_port(parsed.netloc, parsed.scheme.lower())
        return bool(expected) and actual == expected

    return True


def is_state_changing_method(method: str) -> bool:
    """Return True for HTTP methods that may mutate state."""
    return method.upper() in _STATE_CHANGING_METHODS


def is_ws_origin_allowed(websocket: WebSocket) -> bool:
    """Validate WebSocket Origin header before accepting the upgrade."""
    origin = websocket.headers.get("origin", "").strip()
    if not origin:
        return True
    fallback = websocket.headers.get("host", "")
    return is_same_origin_request(websocket.headers, fallback)


def is_public_static_path(path: str) -> bool:
    """Allow static assets and offline.html without auth, blocking protected HTML shells."""
    if not path.startswith("/static/"):
        return False
    if path == "/static/offline.html":
        return True
    return not path.lower().endswith(".html")


async def read_limited_body(request: Request, max_bytes: int) -> bytes:
    """Read request body up to ``max_bytes``, raising PayloadTooLargeError if exceeded."""
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > max_bytes:
                raise PayloadTooLargeError
        except ValueError:
            pass
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            raise PayloadTooLargeError
        chunks.append(chunk)
    return b"".join(chunks)


class LoginRateLimiter:
    """Sliding-window in-memory limiter for failed login attempts per client IP."""

    def __init__(
        self,
        *,
        max_failures: int = 5,
        window_seconds: float = 300.0,
        max_tracked_ips: int = 4096,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_failures = max_failures
        self._window_seconds = window_seconds
        self._max_tracked_ips = max_tracked_ips
        self._clock = clock
        self._failures: OrderedDict[str, deque[float]] = OrderedDict()

    def _prune(self, client_ip: str, now: float) -> deque[float] | None:
        dq = self._failures.get(client_ip)
        if dq is None:
            return None
        cutoff = now - self._window_seconds
        while dq and dq[0] <= cutoff:
            dq.popleft()
        if not dq:
            self._failures.pop(client_ip, None)
            return None
        return dq

    def is_blocked(self, client_ip: str) -> bool:
        """Return True when ``client_ip`` reached max_failures within the active window."""
        dq = self._prune(client_ip, self._clock())
        return dq is not None and len(dq) >= self._max_failures

    def record_failure(self, client_ip: str) -> None:
        """Record one failed login attempt for ``client_ip``."""
        now = self._clock()
        dq = self._prune(client_ip, now)
        if dq is None:
            if len(self._failures) >= self._max_tracked_ips:
                self._failures.popitem(last=False)
            dq = deque()
            self._failures[client_ip] = dq
        else:
            self._failures.move_to_end(client_ip)
        dq.append(now)

    def reset(self, client_ip: str) -> None:
        """Clear recorded failures for ``client_ip`` after a valid login."""
        self._failures.pop(client_ip, None)


def same_camera_endpoint(existing_url: str, host: str, port: int, username: str) -> bool:
    """Return True when target camera host, port, and username match the stored URL."""
    ex_host, ex_port, _, ex_user, _ = parse_rtsp_url(existing_url)
    return (
        ex_host.strip().lower() == host.strip().lower().strip("[]")
        and ex_port == port
        and ex_user == username
    )


def same_http_origin(existing_url: str, new_url: str) -> bool:
    """Return True when two HTTP(S) URLs share the exact same scheme, host, and port."""
    a = urlsplit(existing_url.strip())
    b = urlsplit(new_url.strip())
    scheme_a, scheme_b = a.scheme.lower(), b.scheme.lower()
    if scheme_a not in {"http", "https"} or scheme_a != scheme_b:
        return False
    return _normalize_host_port(a.netloc, scheme_a) == _normalize_host_port(b.netloc, scheme_b)


def same_smtp_endpoint(
    existing_host: str,
    existing_port: int,
    existing_username: str,
    host: str,
    port: int,
    username: str,
) -> bool:
    """Return True when SMTP host, port, and username match the stored settings."""
    return (
        existing_host.strip().lower() == host.strip().lower()
        and existing_port == port
        and existing_username.strip() == username.strip()
    )
```

- [ ] **Step 4: Add `max_clients` cap to `src/ipcamera/delivery/broadcaster.py`**

Update `__init__` and `connect`:

```python
    def __init__(self, max_clients: int = 32) -> None:
        self._clients: set[WebSocket] = set()
        self._max_clients = max_clients
        self._loop: asyncio.AbstractEventLoop | None = None

    async def connect(self, websocket: WebSocket) -> bool:
        """Accept and register a WebSocket client, or reject with 1013 when at capacity."""
        if len(self._clients) >= self._max_clients:
            await websocket.close(code=1013)
            return False
        await websocket.accept()
        self._loop = asyncio.get_running_loop()
        self._clients.add(websocket)
        return True
```

- [ ] **Step 5: Wire security middleware, CSRF check, login rate limit, body caps, query cap, `clip_codec_cache` cap, and WS origin checks in `src/ipcamera/delivery/app.py`**

Key edits in `src/ipcamera/delivery/app.py`:
- Import `Query` from `fastapi` and import helpers from `ipcamera.delivery.security`.
- Add `login_limiter = LoginRateLimiter()` and `_CLIP_CODEC_CACHE_MAX = 1000`.
- Add `security_and_csrf_middleware` wrapping every request:
  - Reject state-changing requests failing `is_same_origin_request(request.headers, request.url.netloc, allow_none_fetch_site=(request.url.path == "/login"))` with `Response(status_code=403, content="Forbidden")`.
  - Call `response = await call_next(request)`, then `apply_security_headers(response, request.url.path)`.
- In `auth_middleware`, replace `or path.startswith("/static/")` with `or is_public_static_path(path)`.
- In `POST /login`:
  - Read body via `read_limited_body(request, LOGIN_MAX_BODY_BYTES)` → return `Response(status_code=413, content="Payload too large")` on `PayloadTooLargeError`.
  - Check `client_ip = request.client.host if request.client else "unknown"`. If `login_limiter.is_blocked(client_ip)`, log `WARNING` and return `Response(status_code=429, content="Too many login attempts", headers={"Retry-After": "300"})`.
  - On invalid credentials: `login_limiter.record_failure(client_ip)` and `logger.warning("Failed login attempt from %s for user %r", client_ip, username[:64])`.
  - On valid credentials: `login_limiter.reset(client_ip)`.
- In `POST /api/webrtc/{camera_id}`: read body via `read_limited_body(request, WEBRTC_MAX_BODY_BYTES)` → `413` on `PayloadTooLargeError`.
- In `GET /api/clips`: `limit: int = Query(default=200, ge=1, le=2000)`.
- Before inserting into `clip_codec_cache`, pop oldest key if `len(clip_codec_cache) >= _CLIP_CODEC_CACHE_MAX`.
- In both `/ws/audio-levels` and `/ws/stream/{camera_id}`: call `if not is_ws_origin_allowed(websocket): await websocket.close(code=1008); return` before `accept()`. In `/ws/audio-levels`, check `if not await broadcaster.connect(websocket): return`.

- [ ] **Step 6: Run tests to verify pass**

Run: `uv run pytest tests/delivery/test_security.py tests/delivery/test_api.py -v`
Expected: PASS.

---

### Task 3: Hardened Auth, Startup Password Guard, Atomic `.auth_secret` & Revocable Session Epoch

**Files:**
- Modify: `src/ipcamera/delivery/auth.py`
- Modify: `src/ipcamera/infrastructure/settings.py`
- Modify: `src/ipcamera/infrastructure/sqlite_repo.py`
- Modify: `src/ipcamera/delivery/app.py` (pass `password` + `epoch`, bump epoch on `/logout`)
- Test: `tests/delivery/test_auth.py`

- [ ] **Step 1: Write failing tests in `tests/delivery/test_auth.py`**

```python
"""Tests for password-bound signing keys, revocable session epochs, and startup guards."""

import logging
import stat
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ipcamera.delivery.app import create_app
from ipcamera.delivery.auth import sign_session, verify_session
from ipcamera.infrastructure.settings import AppSettings


def test_session_token_bound_to_password_and_epoch() -> None:
    token = sign_session("admin", "secret", password="pw1", epoch=2, now=1_000)
    assert verify_session(token, "secret", password="pw1", expected_epoch=2, now=1_001) == "admin"
    assert verify_session(token, "secret", password="pw2", expected_epoch=2, now=1_001) is None
    assert verify_session(token, "secret", password="pw1", expected_epoch=3, now=1_001) is None
    assert verify_session(token, "secret", password="pw1", expected_epoch=2, now=10_000_000) is None
    assert verify_session("admin:1000:deadbeef", "secret", password="pw1", expected_epoch=0) is None


def test_empty_auth_password_rejected_and_default_password_warns(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with pytest.raises(ValueError, match="empty"):
        AppSettings(
            data_dir=tmp_path / "d1",
            auth_enabled=True,
            auth_password="   ",
        )

    with caplog.at_level(logging.WARNING):
        settings = AppSettings(
            data_dir=tmp_path / "d2",
            auth_enabled=True,
            auth_password="ipcamera",
        )
    assert any("default" in rec.message.lower() for rec in caplog.records)
    secret_file = settings.data_dir / ".auth_secret"
    assert secret_file.is_file()
    mode = stat.S_IMODE(secret_file.stat().st_mode)
    assert mode == 0o600


def test_allowed_loopback_ports_never_includes_go2rtc_ports(tmp_path: Path) -> None:
    settings = AppSettings(
        data_dir=tmp_path / "d3",
        auth_enabled=False,
        allowed_loopback_ports="8123, 1984, 8554, bad, 99999, 8080",
    )
    assert settings.parsed_allowed_loopback_ports() == frozenset({8080, 8123})


def test_logout_revokes_copied_session_cookie(tmp_path: Path) -> None:
    cameras = tmp_path / "cameras.yaml"
    cameras.write_text("cameras: []\n", encoding="utf-8")
    settings = AppSettings(
        cameras_file=cameras,
        recordings_dir=tmp_path / "rec",
        data_dir=tmp_path / "data",
        go2rtc_config_file=tmp_path / "go2rtc.yaml",
        auth_enabled=True,
        auth_username="admin",
        auth_password="my-unique-password",
    )
    with TestClient(create_app(settings=settings, start_monitor=False)) as client:
        resp = client.post(
            "/login",
            data={"username": "admin", "password": "my-unique-password"},
            follow_redirects=False,
        )
        stolen_cookie = resp.cookies.get("ipcam_session")
        assert stolen_cookie
        assert client.get("/api/cameras").status_code == 200

        # Logout increments epoch server-side
        assert client.post("/logout", follow_redirects=False).status_code == 303

        # Replaying the stolen cookie must now fail
        client.cookies.set("ipcam_session", stolen_cookie)
        assert client.get("/api/cameras").status_code == 401
```

- [ ] **Step 2: Run test to verify failure**

Run: `uv run pytest tests/delivery/test_auth.py -v`
Expected: FAIL (`sign_session` unexpected keyword `password`, `allowed_loopback_ports` missing).

- [ ] **Step 3: Update `src/ipcamera/delivery/auth.py`**

```python
"""Lightweight HMAC-signed cookie session helpers with password binding and epoch revocation."""

import hashlib
import hmac
import time

SESSION_COOKIE_NAME = "ipcam_session"
SESSION_TTL_SECONDS = 30 * 24 * 3600


def verify_credentials(
    username: str,
    password: str,
    expected_username: str,
    expected_password: str,
) -> bool:
    """Constant-time comparison of submitted login credentials."""
    user_ok = hmac.compare_digest(username.encode("utf-8"), expected_username.encode("utf-8"))
    pass_ok = hmac.compare_digest(password.encode("utf-8"), expected_password.encode("utf-8"))
    return user_ok and pass_ok


def derive_signing_key(secret: str, password: str) -> bytes:
    """Bind the session signing key to the current password so changes revoke sessions."""
    return hmac.new(
        secret.encode("utf-8"),
        password.encode("utf-8"),
        hashlib.sha256,
    ).digest()


def sign_session(
    username: str,
    secret: str,
    *,
    password: str = "",
    epoch: int = 0,
    now: int | None = None,
) -> str:
    """Create a signed session token valid for 30 days."""
    current = int(time.time()) if now is None else now
    expires = current + SESSION_TTL_SECONDS
    payload = f"{username}:{epoch}:{expires}"
    key = derive_signing_key(secret, password)
    sig = hmac.new(key, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}:{sig}"


def verify_session(
    token: str | None,
    secret: str,
    *,
    password: str = "",
    expected_epoch: int = 0,
    now: int | None = None,
) -> str | None:
    """Validate a signed session token and return the username, or None."""
    if not token:
        return None
    parts = token.rsplit(":", 3)
    if len(parts) != 4:
        return None
    username, epoch_str, expires_str, sig = parts
    try:
        epoch = int(epoch_str)
        expires = int(expires_str)
    except ValueError:
        return None
    current = int(time.time()) if now is None else now
    if epoch != expected_epoch or expires < current:
        return None
    payload = f"{username}:{epoch_str}:{expires_str}"
    key = derive_signing_key(secret, password)
    expected_sig = hmac.new(key, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        return None
    return username
```

- [ ] **Step 4: Update `src/ipcamera/infrastructure/settings.py`**

Add imports `logging`, `os`, `logger = logging.getLogger(__name__)`, constant `_FORBIDDEN_LOOPBACK_PORTS = frozenset({1984, 8554})` and `_WEAK_DEFAULT_PASSWORDS = frozenset({"ipcamera", "changeme"})`, field `allowed_loopback_ports: str = ""`, method `parsed_allowed_loopback_ports()`, password check, and atomic `0o600` `.auth_secret` creation:

```python
    allowed_loopback_ports: str = ""

    def parsed_allowed_loopback_ports(self) -> frozenset[int]:
        """Parse comma-separated loopback ports allowed for outbound integrations."""
        ports: set[int] = set()
        for raw in self.allowed_loopback_ports.split(","):
            item = raw.strip()
            if not item:
                continue
            try:
                port = int(item)
            except ValueError:
                continue
            if 1 <= port <= 65535 and port not in _FORBIDDEN_LOOPBACK_PORTS:
                ports.add(port)
        return frozenset(ports)

    @model_validator(mode="after")
    def _validate_auth_and_secret(self) -> AppSettings:
        if self.auth_enabled:
            if not self.auth_password.strip():
                raise ValueError("IPCAM_AUTH_PASSWORD must not be empty when auth is enabled")
            if self.auth_password in _WEAK_DEFAULT_PASSWORDS:
                logger.warning(
                    "Using default IPCAM_AUTH_PASSWORD; change it immediately in .env."
                )
        if self.auth_secret:
            return self
        secret_file = self.data_dir / ".auth_secret"
        if secret_file.is_file():
            stored = secret_file.read_text(encoding="utf-8").strip()
            if stored:
                try:
                    secret_file.chmod(0o600)
                except OSError:
                    pass
                self.auth_secret = stored
                return self
        generated = secrets.token_hex(32)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        tmp_file = self.data_dir / f".auth_secret.{os.getpid()}.tmp"
        fd = os.open(tmp_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, generated.encode("utf-8"))
        finally:
            os.close(fd)
        os.replace(tmp_file, secret_file)
        self.auth_secret = generated
        return self
```

- [ ] **Step 5: Add `load_session_epoch()`, `bump_session_epoch()`, and `0o600` DB permissions in `src/ipcamera/infrastructure/sqlite_repo.py`**

In `_init_schema()`, after `executescript(...)`:

```python
        try:
            self._db_path.chmod(0o600)
        except OSError:
            pass
```

Add methods on `SqliteStorage`:

```python
    def load_session_epoch(self) -> int:
        """Return the current server-side session revocation epoch."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value_json FROM app_settings WHERE key = 'session_epoch'"
            ).fetchone()
        if row is None:
            return 0
        try:
            return int(json.loads(str(row["value_json"])))
        except (TypeError, ValueError):
            return 0

    def bump_session_epoch(self) -> int:
        """Increment and persist session_epoch to revoke all issued cookies."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value_json FROM app_settings WHERE key = 'session_epoch'"
            ).fetchone()
            current = int(json.loads(str(row["value_json"]))) if row is not None else 0
            nxt = current + 1
            conn.execute(
                "INSERT OR REPLACE INTO app_settings (key, value_json) VALUES ('session_epoch', ?)",
                (json.dumps(nxt),),
            )
            return nxt
```

- [ ] **Step 6: Wire `password` and `session_epoch` into `src/ipcamera/delivery/app.py`**

Initialize `session_epoch_state = [storage.load_session_epoch()]`. Pass `password=cfg.auth_password, expected_epoch=session_epoch_state[0]` to every `verify_session(...)`, pass `password=cfg.auth_password, epoch=session_epoch_state[0]` to `sign_session(...)`, and in `POST /logout`:

```python
    @app.post("/logout")
    async def logout() -> RedirectResponse:
        session_epoch_state[0] = await asyncio.to_thread(storage.bump_session_epoch)
        resp = RedirectResponse(url="/login", status_code=303)
        resp.delete_cookie(SESSION_COOKIE_NAME)
        return resp
```

- [ ] **Step 7: Run tests to verify pass**

Run: `uv run pytest tests/delivery/test_auth.py tests/delivery/test_security.py tests/delivery/test_api.py -v`
Expected: PASS.

---

### Task 4: Strict Input Validation & SSRF Network Guard

**Files:**
- Modify: `src/ipcamera/domain/models.py`
- Modify: `src/ipcamera/delivery/schemas.py`
- Create: `src/ipcamera/infrastructure/network_guard.py`
- Test: `tests/infrastructure/test_network_guard.py`

- [ ] **Step 1: Write failing tests in `tests/infrastructure/test_network_guard.py`**

```python
"""Tests for SSRF IP/DNS guards and strict camera/URL input validation."""

import ipaddress
import socket

import pytest
from pydantic import ValidationError

from ipcamera.delivery.schemas import SetupCameraCreateIn, build_rtsp_url
from ipcamera.domain.models import Camera
from ipcamera.infrastructure.network_guard import (
    OutboundTargetError,
    is_ip_allowed,
    validate_outbound_host,
    validate_outbound_url,
)


@pytest.mark.parametrize(
    ("ip_str", "port", "allowed_ports", "expected"),
    [
        ("127.0.0.1", 8080, frozenset(), False),
        ("127.0.0.1", 8123, frozenset({8123}), True),
        ("127.0.0.1", 1984, frozenset({1984}), False),
        ("127.0.0.1", 8554, frozenset({8554}), False),
        ("::1", 8080, frozenset(), False),
        ("::ffff:127.0.0.1", 8080, frozenset(), False),
        ("0.0.0.0", 80, frozenset(), False),
        ("169.254.169.254", 80, frozenset(), False),
        ("fe80::1", 80, frozenset(), False),
        ("224.0.0.1", 80, frozenset(), False),
        ("192.168.1.50", 554, frozenset(), True),
        ("100.64.0.10", 443, frozenset(), True),
        ("192.0.2.100", 554, frozenset(), True),
        ("93.184.216.34", 443, frozenset(), True),
    ],
)
def test_is_ip_allowed_matrix(
    ip_str: str, port: int, allowed_ports: frozenset[int], expected: bool
) -> None:
    assert is_ip_allowed(ipaddress.ip_address(ip_str), port, allowed_ports) is expected


async def test_validate_outbound_host_and_url_check_resolved_ips() -> None:
    def loopback_resolver(host: str, port: int) -> list[tuple[object, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

    def public_resolver(host: str, port: int) -> list[tuple[object, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.25", port))]

    with pytest.raises(OutboundTargetError):
        await validate_outbound_host("evil.local", 80, resolver=loopback_resolver)

    await validate_outbound_host("cam.local", 554, resolver=public_resolver)

    with pytest.raises(OutboundTargetError):
        await validate_outbound_url("file:///etc/passwd", resolver=public_resolver)

    with pytest.raises(OutboundTargetError):
        await validate_outbound_url("http://evil.local/hook", resolver=loopback_resolver)

    await validate_outbound_url("https://hook.local/event", resolver=public_resolver)


def test_camera_and_schema_reject_injection_chars_and_leading_dash() -> None:
    with pytest.raises(ValidationError):
        Camera(
            id="-bad",
            name="Bad",
            vendor="g",
            model="m",
            rtsp_url="rtsp://192.0.2.10:554/s1",
        )
    with pytest.raises(ValidationError):
        Camera(
            id="ok_cam",
            name="Bad",
            vendor="g",
            model="m",
            rtsp_url="http://192.0.2.10:80/s1",
        )
    with pytest.raises(ValidationError):
        SetupCameraCreateIn(
            id="ok_cam",
            name="Bad",
            vendor="g",
            model="m",
            enabled=True,
            host="192.0.2.10#frag",
            path="/s1",
        )
    assert build_rtsp_url("fe80::1", 554, "/s1", "u", "p") == "rtsp://u:p@[fe80::1]:554/s1"
```

- [ ] **Step 2: Run test to verify failure**

Run: `uv run pytest tests/infrastructure/test_network_guard.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ipcamera.infrastructure.network_guard'`.

- [ ] **Step 3: Create `src/ipcamera/infrastructure/network_guard.py`**

```python
"""Outbound host/URL SSRF validation blocking loopback, link-local, unspecified, and multicast."""

import asyncio
import ipaddress
import socket
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

FORBIDDEN_LOOPBACK_PORTS = frozenset({1984, 8554})

type HostResolver = Callable[[str, int], list[tuple[Any, ...]]]
type IpAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


class OutboundTargetError(ValueError):
    """Raised when an outbound camera or notification target violates network policy."""


def is_ip_allowed(
    ip: IpAddress,
    port: int,
    allowed_loopback_ports: frozenset[int] = frozenset(),
) -> bool:
    """Return True if ``ip`` and ``port`` are permitted for outbound connections."""
    candidate: IpAddress = ip
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        candidate = ip.ipv4_mapped
    if candidate.is_unspecified or candidate.is_link_local or candidate.is_multicast:
        return False
    if candidate.is_loopback:
        return port in allowed_loopback_ports and port not in FORBIDDEN_LOOPBACK_PORTS
    return True


async def validate_outbound_host(
    host: str,
    port: int,
    *,
    allowed_loopback_ports: frozenset[int] = frozenset(),
    resolver: HostResolver | None = None,
) -> None:
    """Resolve ``host`` and raise OutboundTargetError if any resolved IP is forbidden."""
    clean = host.strip().strip("[]")
    if not clean:
        raise OutboundTargetError("Host mag niet leeg zijn")
    if any(ch in clean for ch in "@/\\?# \t\r\n") or any(ord(ch) < 32 or ord(ch) == 127 for ch in clean):
        raise OutboundTargetError("Ongeldige hostnaam")
    try:
        literal = ipaddress.ip_address(clean)
    except ValueError:
        literal = None
    if literal is not None:
        if not is_ip_allowed(literal, port, allowed_loopback_ports):
            raise OutboundTargetError("Doeladres is niet toegestaan (loopback/link-local)")
        return

    if resolver is not None:
        infos = resolver(clean, port)
    else:
        loop = asyncio.get_running_loop()
        try:
            infos = await loop.getaddrinfo(clean, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise OutboundTargetError("Hostnaam kon niet worden opgelost") from exc

    if not infos:
        raise OutboundTargetError("Hostnaam kon niet worden opgelost")

    for info in infos:
        sockaddr = info[4]
        raw_ip = str(sockaddr[0]).split("%", 1)[0]
        ip = ipaddress.ip_address(raw_ip)
        if not is_ip_allowed(ip, port, allowed_loopback_ports):
            raise OutboundTargetError("Doeladres is niet toegestaan (loopback/link-local)")


async def validate_outbound_url(
    url: str,
    *,
    allowed_loopback_ports: frozenset[int] = frozenset(),
    resolver: HostResolver | None = None,
) -> None:
    """Validate scheme and resolved target IP for an outbound HTTP(S) URL."""
    parsed = urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.hostname:
        raise OutboundTargetError("URL moet beginnen met http:// of https://")
    port = parsed.port or (443 if scheme == "https" else 80)
    await validate_outbound_host(
        parsed.hostname,
        port,
        allowed_loopback_ports=allowed_loopback_ports,
        resolver=resolver,
    )
```

- [ ] **Step 4: Tighten `src/ipcamera/domain/models.py` and `src/ipcamera/delivery/schemas.py`**

In `src/ipcamera/domain/models.py`: import `field_validator`, change `Camera.id` to `Field(min_length=1, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")`, and validate `rtsp_url`/`sub_rtsp_url`:

```python
    @field_validator("rtsp_url", "sub_rtsp_url")
    @classmethod
    def _validate_rtsp_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        lower = value.lower()
        if not (lower.startswith("rtsp://") or lower.startswith("rtsps://")):
            raise ValueError("RTSP URL must start with rtsp:// or rtsps://")
        if any(ord(ch) <= 32 or ord(ch) == 127 for ch in value):
            raise ValueError("RTSP URL must not contain whitespace or control characters")
        return value
```

In `src/ipcamera/delivery/schemas.py`: import `field_validator`, update `build_rtsp_url` to bracket IPv6 hosts (`host_part = f"[{clean_host}]" if ":" in clean_host and not clean_host.startswith("[") else clean_host`), add `max_length` caps and host/path/URL validators on `SetupCameraUpdateIn`, `SetupCameraCreateIn`, `SetupTestIn`, and `NotificationSettingsUpdateIn`. Reject `@`, `/`, `\`, `?`, `#`, whitespace, and control chars in `host`; require `http://` or `https://` for non-empty `ntfy_url`, `webhook_url`, and `public_base_url`.

- [ ] **Step 5: Run tests to verify pass**

Run: `uv run pytest tests/infrastructure/test_network_guard.py tests/domain/test_trigger.py tests/delivery/test_api.py -v`
Expected: PASS.

---

### Task 5: Wire SSRF Guard, Secret-Reuse Checks, Probe Semaphore & Credential Scrubbing

**Files:**
- Modify: `src/ipcamera/infrastructure/rtsp_probe.py`
- Modify: `src/ipcamera/infrastructure/notifier.py`
- Modify: `src/ipcamera/delivery/app.py`
- Test: `tests/infrastructure/test_rtsp_probe.py`, `tests/infrastructure/test_notifier.py`, `tests/delivery/test_api.py`

- [ ] **Step 1: Write failing tests**

In `tests/infrastructure/test_rtsp_probe.py`:

```python
def test_credential_redaction_covers_rtsps_uppercase_and_at_in_password() -> None:
    from ipcamera.infrastructure.rtsp_probe import redact_rtsp_credentials

    assert redact_rtsp_credentials("RTSPS://admin:p@ss@192.0.2.10:322/s1") == (
        "rtsp://***@192.0.2.10:322/s1"
    )
    assert redact_rtsp_credentials("rtsp://user:secret@192.0.2.10:554/s1") == (
        "rtsp://***@192.0.2.10:554/s1"
    )
```

In `tests/infrastructure/test_notifier.py` (add `import pytest` at the top of the file):

```python
async def test_notifier_uses_verified_tls_context_for_smtp_starttls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ssl
    from ipcamera.infrastructure import notifier as notifier_mod

    captured: dict[str, object] = {}

    class FakeSmtp:
        def __init__(self, host: str, port: int, timeout: int = 10) -> None:
            pass

        def __enter__(self) -> "FakeSmtp":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def starttls(self, *, context: object = None) -> None:
            captured["context"] = context

        def login(self, user: str, password: str) -> None:
            pass

        def send_message(self, msg: object) -> None:
            pass

    monkeypatch.setattr(notifier_mod.smtplib, "SMTP", FakeSmtp)
    settings = NotificationSettings(
        enabled=True,
        email_enabled=True,
        smtp_host="smtp.example.com",
        smtp_port=587,
        smtp_username="u",
        smtp_password="p",
        smtp_to="to@example.com",
        smtp_use_tls=True,
    )
    dispatcher = NotificationDispatcher(load_settings=lambda: settings)
    event = NotificationEvent(
        camera_id="cam_front",
        camera_name="Front",
        reason="person",
        timestamp=datetime(2026, 12, 29, 12, 0, tzinfo=UTC),
    )
    dispatcher._send_email(settings, event, "Title", "Body")
    assert isinstance(captured.get("context"), ssl.SSLContext)
    assert captured["context"].verify_mode == ssl.CERT_REQUIRED


async def test_notifier_telegram_transport_error_does_not_leak_bot_token() -> None:
    def failing_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"failed connecting to {request.url}")

    settings = NotificationSettings(
        enabled=True,
        telegram_enabled=True,
        telegram_bot_token="TOP_SECRET_BOT_TOKEN",
        telegram_chat_id="12345",
    )
    dispatcher = NotificationDispatcher(
        load_settings=lambda: settings,
        http_transport=httpx.MockTransport(failing_handler),
    )
    results = await dispatcher.send_test(settings, "cam_front")
    assert results
    assert all("TOP_SECRET_BOT_TOKEN" not in line for line in results)
```

In `tests/delivery/test_api.py`:

```python
def test_camera_and_notification_secret_not_reused_when_host_changes(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        # Swap camera host with empty password -> stored password must be cleared
        res = client.put(
            "/api/setup/cameras/cam_front",
            json={
                "name": "Front Door Camera",
                "vendor": "generic",
                "model": "Bullet-4MP",
                "enabled": True,
                "host": "192.0.2.250",
                "port": 554,
                "path": "/h264Preview_01_main",
                "username": "admin",
                "password": "",
            },
        )
        assert res.status_code == 200
        assert res.json()["has_password"] is False

        # Save notification settings with webhook secret
        first = client.put(
            "/api/setup/notifications",
            json={
                "enabled": True,
                "webhook_enabled": True,
                "webhook_url": "https://hooks.example.com/a",
                "webhook_secret": "s3cr3t",
            },
        )
        assert first.status_code == 200
        assert first.json()["has_webhook_secret"] is True

        # Change webhook origin with blank secret -> secret must be cleared
        swapped = client.put(
            "/api/setup/notifications",
            json={
                "enabled": True,
                "webhook_enabled": True,
                "webhook_url": "https://attacker.example/b",
                "webhook_secret": "",
            },
        )
        assert swapped.status_code == 200
        assert swapped.json()["has_webhook_secret"] is False

        # Loopback target must be blocked with 400
        loopback = client.put(
            "/api/setup/notifications",
            json={
                "enabled": True,
                "webhook_enabled": True,
                "webhook_url": "http://127.0.0.1:1984/api/config",
            },
        )
        assert loopback.status_code == 400
```

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run pytest tests/infrastructure/test_rtsp_probe.py tests/infrastructure/test_notifier.py tests/delivery/test_api.py -k "redaction_covers or verified_tls_context or does_not_leak_bot_token or secret_not_reused" -v`
Expected: FAIL on all 4 new tests.

- [ ] **Step 3: Implement fixes in `rtsp_probe.py`, `notifier.py`, and `app.py`**

- In `src/ipcamera/infrastructure/rtsp_probe.py`:
  - Replace `_RTSP_CRED_RE` with `re.compile(r"rtsps?://[^\s/]+@", re.IGNORECASE)` and extract `def redact_rtsp_credentials(text: str) -> str: return _RTSP_CRED_RE.sub("rtsp://***@", text)`.
  - Add `allowed_loopback_ports: frozenset[int] = frozenset()` to `probe_rtsp_stream()`, parse `urlsplit(rtsp_url)`, and call `await validate_outbound_host(host, port, allowed_loopback_ports=allowed_loopback_ports)` before spawning `ffprobe`, returning `ProbeResult(ok=False, detail=str(exc))` on `OutboundTargetError`.
- In `src/ipcamera/infrastructure/notifier.py`:
  - Import `ssl`, `OutboundTargetError`, `validate_outbound_host`, `validate_outbound_url`, `HostResolver`.
  - Accept `allowed_loopback_ports: frozenset[int] = frozenset()` and `resolver: HostResolver | None = None` in `NotificationDispatcher.__init__`.
  - Use `follow_redirects=False` when constructing `httpx.AsyncClient`.
  - Validate `settings.ntfy_url`, `settings.webhook_url`, and `(settings.smtp_host, settings.smtp_port)` before sending.
  - Use `smtp.starttls(context=ssl.create_default_context())`.
  - In `_send_telegram`, wrap `client.post(...)` in `try ... except httpx.HTTPError as exc: raise RuntimeError(f"Telegram transport error: {type(exc).__name__}") from None`.
  - In `send_test`, catch `OutboundTargetError` cleanly and report the channel error.
- In `src/ipcamera/delivery/app.py`:
  - Add `allowed_loopback_ports = cfg.parsed_allowed_loopback_ports()` and `probe_semaphore = asyncio.Semaphore(2)`.
  - Pass `allowed_loopback_ports=allowed_loopback_ports` into `NotificationDispatcher` and `probe_rtsp_stream`.
  - Validate outbound hosts/URLs in `create_setup_camera`, `update_setup_camera`, `test_setup_camera`, `update_notification_settings`, and `test_notification_settings` → return HTTP `400` on `OutboundTargetError`.
  - Guard secret reuse using `same_camera_endpoint(...)` in `update_setup_camera` and `test_setup_camera`, and `same_http_origin(...)` / `same_smtp_endpoint(...)` in `update_notification_settings`.
  - Wrap `probe_rtsp_stream(...)` in `async with probe_semaphore:` inside `test_setup_camera`.

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/infrastructure/test_rtsp_probe.py tests/infrastructure/test_notifier.py tests/delivery/test_api.py -v`
Expected: PASS.

---

### Task 6: Emergency Low-Disk Safety Floor

**Files:**
- Modify: `src/ipcamera/application/maintenance.py:223-267`
- Test: `tests/application/test_maintenance.py`

- [ ] **Step 1: Write failing test in `tests/application/test_maintenance.py`**

```python
async def test_emergency_disk_floor_removes_manual_clips_even_when_protected() -> None:
    old_manual = RecordingClip(
        id="manual-old",
        camera_id="cam1",
        started_at=_NOW - timedelta(hours=2),
        duration_seconds=30.0,
        peak_dbfs=-20.0,
        file_path=Path("recordings/cam1/manual-old.mp4"),
        trigger_reason="manual",
    )
    active_clip = RecordingClip(
        id="rec-live",
        camera_id="cam1",
        started_at=_NOW - timedelta(minutes=1),
        duration_seconds=10.0,
        peak_dbfs=-20.0,
        file_path=Path("recordings/cam1/rec-live.mp4"),
        trigger_reason="manual",
    )
    store = FakeClipStore(
        clips=[old_manual, active_clip],
        sizes={"manual-old": 4_000_000_000, "rec-live": 1_000_000_000},
    )
    service = MaintenanceService(
        clock=FakeClock(),
        clip_store=store,
        files=FakeFiles(existing={old_manual.file_path, active_clip.file_path}),
        janitor=FakeJanitor(),
        activity=FakeActivity(),
        storage_settings_for=lambda: StorageSettings(
            min_free_disk_pct=0.0,
            protect_manual_recordings=True,
        ),
        disk_usage_for=lambda: DiskUsage(total_bytes=100_000_000_000, free_bytes=2_000_000_000),
    )

    report = await service.enforce_disk_space(notify=False)
    assert report.disk_space_removed == 1
    assert store.last_protect_manual_disk is False
    assert [c.id for c in store.clips] == ["rec-live"]
```

- [ ] **Step 2: Run test to verify failure**

Run: `uv run pytest tests/application/test_maintenance.py -k emergency_disk_floor -v`
Expected: FAIL (0 clips removed).

- [ ] **Step 3: Add `_EMERGENCY_FREE_DISK_PCT = 3.0` logic in `src/ipcamera/application/maintenance.py`**

In `_enforce_disk_space_sync()`:

```python
        emergency = usage.free_pct < _EMERGENCY_FREE_DISK_PCT
        if not emergency and (
            settings.min_free_disk_pct <= 0.0 or usage.free_pct >= settings.min_free_disk_pct
        ):
            return 0, 0, None

        target_free_pct = min(90.0, settings.min_free_disk_pct + settings.free_disk_buffer_pct)
        if emergency:
            target_free_pct = max(target_free_pct, _EMERGENCY_FREE_DISK_PCT + 2.0)
            logger.warning(
                "Emergency low-disk cleanup triggered (%.1f%% free < %.1f%%); "
                "manual-clip protection temporarily overridden.",
                usage.free_pct,
                _EMERGENCY_FREE_DISK_PCT,
            )
```

And pass `protect_manual=False if emergency else settings.protect_manual_recordings` to `oldest_clip_ids_for_bytes(...)`.

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/application/test_maintenance.py -v`
Expected: PASS.

---

### Task 7: Frontend XSS Escaping & Inline-Script Removal for Strict CSP

**Files:**
- Modify: `src/ipcamera/delivery/static/camera-identity.js`
- Modify: `src/ipcamera/delivery/static/app.js:1033-1145, 1763-1790, 1942-2010`
- Modify: `src/ipcamera/delivery/static/recordings.js:384-410, 498-625`
- Create: `src/ipcamera/delivery/static/login.js`
- Create: `src/ipcamera/delivery/static/offline.js`
- Modify: `src/ipcamera/delivery/static/login.html`
- Modify: `src/ipcamera/delivery/static/offline.html`
- Modify: `src/ipcamera/delivery/static/sw.js`

- [ ] **Step 1: Export `window.escapeHtml = escapeText` in `src/ipcamera/delivery/static/camera-identity.js`**

```javascript
  window.cameraDisplayTitle = cameraDisplayTitle;
  window.cameraDeviceTagHtml = cameraDeviceTagHtml;
  window.cameraDeviceLabel = cameraDeviceLabel;
  window.escapeHtml = escapeText;
```

- [ ] **Step 2: Escape all dynamic `innerHTML` interpolations in `app.js` and `recordings.js`**

Define a defensive fallback at top of both `app.js` and `recordings.js`:

```javascript
const esc = (v) =>
  typeof window.escapeHtml === "function"
    ? window.escapeHtml(v)
    : String(v ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
```

Wrap every dynamic value in:
- `app.js`: `displayTitle`, `cam.name`, `formatAudioSummary(trig)`, `formatVisionSummary(cam.vision)`, `badgeText`, `a.severity`, `a.href`, `a.actionType`, `a.actionLabel`, `a.text`, `camLabel`, `reason`, `dur`, `timeStr`, mini-clip table cells.
- `recordings.js`: `camLabel`, `triggerInfo.kind`, `triggerInfo.label`, `localTime`, `formatDuration(...)`, `subParts` items, `group.label`, `latestAt`, `day.label`.

- [ ] **Step 3: Create `src/ipcamera/delivery/static/login.js` and `src/ipcamera/delivery/static/offline.js`**

`src/ipcamera/delivery/static/login.js`:

```javascript
(function () {
  "use strict";
  if (new URLSearchParams(location.search).get("error") === "1") {
    const el = document.getElementById("login-error");
    if (el) el.classList.remove("hidden");
  }
})();
```

`src/ipcamera/delivery/static/offline.js`:

```javascript
(function () {
  "use strict";
  const retryBtn = document.getElementById("retry-btn");
  if (retryBtn) {
    retryBtn.addEventListener("click", () => location.reload());
  }
  window.addEventListener("online", () => location.reload());
})();
```

- [ ] **Step 4: Remove inline `<script>` / `onclick` from `login.html` & `offline.html` and update `sw.js`**

- In `login.html`, replace the inline `<script>...</script>` with `<script src="/static/login.js?v=1" defer></script>`.
- In `offline.html`, change button to `<button id="retry-btn" type="button">Opnieuw proberen</button>` and replace the inline `<script>...</script>` with `<script src="/static/offline.js?v=1" defer></script>`.
- In `sw.js`, set `const CACHE_NAME = "ipcamera-shell-v2";` and add `"/static/offline.js?v=1"` to `PRECACHE_URLS`.

- [ ] **Step 5: Verify JS syntax and zero inline scripts/handlers**

Run: `node --check src/ipcamera/delivery/static/*.js && ! grep -En '<script[^>]*>[^<]+|\bon[a-z]+=' src/ipcamera/delivery/static/*.html`
Expected: exit code `0`.

---

### Task 8: Local IBM Plex WOFF2 Fonts & Removal of External Google Fonts

**Files:**
- Create: `src/ipcamera/delivery/static/fonts/ibm-plex-sans-{400,500,600,700}-latin.woff2` and `ibm-plex-mono-{400,500,600,700}-latin.woff2`
- Modify: `src/ipcamera/delivery/static/styles.css` (top of file)
- Modify: `src/ipcamera/delivery/static/{index,recordings,settings,info,login}.html`
- Modify: `tests/delivery/test_api.py:670`

- [ ] **Step 1: Download official latin-subset IBM Plex Sans & Mono WOFF2 files (weights 400, 500, 600, 700) into `src/ipcamera/delivery/static/fonts/`**

Use `@fontsource/ibm-plex-sans` / `@fontsource/ibm-plex-mono` (or Google Fonts WOFF2 URLs via curl with a modern User-Agent), verify each file is a valid WOFF2 binary (`file *.woff2` reports `Web Open Font Format (Version 2)`), and record total size (~140 KB).

- [ ] **Step 2: Add `@font-face` declarations at top of `src/ipcamera/delivery/static/styles.css`**

Declare `font-family: "IBM Plex Sans"` and `font-family: "IBM Plex Mono"` for weights `400`, `500`, `600`, `700` pointing to `/static/fonts/ibm-plex-{sans,mono}-{weight}-latin.woff2` with `font-display: swap;`.

- [ ] **Step 3: Remove Google Fonts `<link>` tags from all 5 HTML pages and bump `?v=` parameters**

- Delete `<link rel="preconnect" href="https://fonts.googleapis.com" />`, `<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />`, and the `fonts.googleapis.com/css2?...` `<link>` from `index.html`, `recordings.html`, `settings.html`, `info.html`, and `login.html`.
- Bump `styles.css?v=63` → `styles.css?v=64`, `camera-identity.js?v=2` → `camera-identity.js?v=3`, `app.js?v=68` → `app.js?v=69`, `recordings.js?v=31` → `recordings.js?v=32`.
- Update `tests/delivery/test_api.py:670` assertion to `"/static/styles.css?v=64"`.

- [ ] **Step 4: Verify no external font references remain**

Run: `! grep -rn "fonts\.googleapis\|fonts\.gstatic" src/ipcamera/delivery/static/ && uv run pytest tests/delivery/test_api.py -k consistent_pwa_meta_tags -v`
Expected: PASS.

---

### Task 9: Supply-Chain Checksums, Atomic Secret File Permissions, Docker Hardening & CI

**Files:**
- Modify: `scripts/install_yamnet.sh`
- Modify: `scripts/install_yolo.sh`
- Modify: `scripts/dev.sh`
- Modify: `src/ipcamera/infrastructure/go2rtc.py:96-109`
- Modify: `deploy/entrypoint.sh`
- Modify: `deploy/docker-compose.yml`
- Modify: `.github/workflows/ci.yml`

- [ ] **Step 1: Resolve exact upstream commit SHAs and macOS `go2rtc` v1.9.15 zip SHA-256**

Query GitHub/HuggingFace APIs live to obtain:
- Immutable commit SHA of `tensorflow/models` whose `yamnet_class_map.csv` matches `cdf24d193e196d9e95912a2667051ae203e92a2ba09449218ccb40ef787c6df2`.
- Immutable commit SHA of `aaurelions/yolo11n.onnx` whose `yolo11n.onnx` matches `5ad2aa77f7f678c06880f024444cb02f5eb53f991b4a64c819805c6c701fc9b8`.
- Official SHA-256 checksums for `go2rtc_mac_arm64.zip` and `go2rtc_mac_amd64.zip` from `AlexxIT/go2rtc` release `v1.9.15`.

*(Do not invent or hardcode unverified hashes.)*

- [ ] **Step 2: Pin downloads and add portable SHA-256 verification to `scripts/install_yamnet.sh`, `scripts/install_yolo.sh`, and `scripts/dev.sh`**

Use a helper function inside each script:

```bash
verify_sha256() {
  local expected="$1"
  local file="$2"
  if command -v sha256sum >/dev/null 2>&1; then
    echo "${expected}  ${file}" | sha256sum -c -
  else
    echo "${expected}  ${file}" | shasum -a 256 -c -
  fi
}
```

Use verified hashes:
- `yamnet.onnx`: `97e095701a0d7849a087f7d6b70820f086eac2c353df3ca341722cfa2d5d16e5`
- `yamnet_class_map.csv`: `cdf24d193e196d9e95912a2667051ae203e92a2ba09449218ccb40ef787c6df2`
- `yolo11n.onnx`: `5ad2aa77f7f678c06880f024444cb02f5eb53f991b4a64c819805c6c701fc9b8`
- `scripts/dev.sh`: pin `GO2RTC_VERSION="1.9.15"` and verify zip checksum before `unzip`.

- [ ] **Step 3: Atomic `0o600` write in `src/ipcamera/infrastructure/go2rtc.py`**

Replace `config_path.write_text(rendered, encoding="utf-8")` in `write_go2rtc_config`:

```python
    config_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = config_path.with_name(f".{config_path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, rendered.encode("utf-8"))
    finally:
        os.close(fd)
    os.replace(tmp_path, config_path)
    return True
```

- [ ] **Step 4: Harden `deploy/entrypoint.sh` and `deploy/docker-compose.yml`**

In `deploy/entrypoint.sh`, add `umask 077` right after `set -euo pipefail`.

In `deploy/docker-compose.yml`, add:

```yaml
    cap_drop:
      - ALL
    security_opt:
      - no-new-privileges:true
    read_only: true
    tmpfs:
      - /tmp
      - /home/ipcam/.cache
    pids_limit: 256
    mem_limit: 2g
    environment:
      IPCAM_GO2RTC_CONFIG_FILE: /app/data/go2rtc.yaml
      PYTHONDONTWRITEBYTECODE: "1"
```

- [ ] **Step 5: Harden `.github/workflows/ci.yml`**

Add `permissions: contents: read`, JS syntax check (`node --check src/ipcamera/delivery/static/*.js`), and dependency audit (`uvx pip-audit` on exported frozen requirements).

- [ ] **Step 6: Verify shell scripts and go2rtc write permissions test**

Run: `bash -n scripts/install_yamnet.sh scripts/install_yolo.sh scripts/dev.sh deploy/entrypoint.sh && uv run pytest tests/infrastructure/test_storage_and_go2rtc.py -v`
Expected: PASS.

---

### Task 10: Full Regression Verification & Security Documentation Sync

**Files:**
- Modify: `SECURITY.md`
- Modify: `docs/configuration.md`

- [ ] **Step 1: Update `SECURITY.md` and `docs/configuration.md`**

- Document `IPCAM_ALLOWED_LOOPBACK_PORTS` (default empty; `1984` and `8554` never permitted) in `docs/configuration.md`.
- Note session revocation (logout epoch + password binding), login rate limiting (`5` attempts / `5 min`), strict CSP with self-hosted IBM Plex fonts, SSRF loopback blocking, and emergency `3%` free-disk floor in `SECURITY.md`.

- [ ] **Step 2: Run full automated verification**

Run:

```bash
make check && node --check src/ipcamera/delivery/static/*.js && ! grep -En '<script[^>]*>[^<]+|\bon[a-z]+=' src/ipcamera/delivery/static/*.html && ! grep -rn "fonts\.googleapis\|fonts\.gstatic" src/ipcamera/delivery/static/
```

Expected: `ruff check`, `mypy src`, all pytest tests, `node --check`, inline-script grep, and external-font grep all pass with exit code `0`.

- [ ] **Step 3: Explicitly note unverified live checks**

Remind Erik to verify on live hardware after deployment (`make deploy-pi`):
- Container starts cleanly and stays healthy with `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`, and `umask 077` (recording write, `go2rtc.yaml` write, SQLite DB write).
- Browser DevTools Console shows zero CSP errors and IBM Plex WOFF2 files load from `/static/fonts/` with HTTP `200`.

- [ ] **Step 4: Optional commit (only on explicit user request)**

Do **not** commit automatically. Only run `git commit` if Erik explicitly instructs it.
