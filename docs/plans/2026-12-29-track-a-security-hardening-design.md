# Track A — Security & Safety Hardening Design Spec

**Date:** 2026-12-29
**Status:** Approved design (pre-implementation)
**Scope:** Perimeter & proxy safety, authentication & session revocation, SSRF & secret-reuse protection, SMTP TLS, frontend XSS & strict CSP with local fonts, supply-chain pinning, Docker hardening, and emergency disk-space safety.

---

## 1. Threat Model & Context

IPCamera runs as a single Docker container (`network_mode: host`, non-root user `ipcam`, PID 1 `tini`) on a Raspberry Pi 5, accessed over LAN HTTP or Tailscale Serve HTTPS. It stores RTSP camera credentials in plaintext in `.env`, `cameras.yaml`, SQLite (`data/ipcamera.db`), and generated `data/go2rtc.yaml`, while `go2rtc` runs unauthenticated on `127.0.0.1:1984` (HTTP API) and `127.0.0.1:8554` (RTSP relay).

### Locked-in Design Decisions

1. **Architecture (Approach 1):** Add two focused, dependency-free security modules — `src/ipcamera/delivery/security.py` and `src/ipcamera/infrastructure/network_guard.py` — plus targeted changes in existing adapters, routes, static assets, scripts, deploy files, and CI. Keep `network_mode: host` so WebRTC ICE candidates and Tailscale Serve keep working reliably.
2. **SSRF Boundary:** Always block loopback (`127.0.0.0/8`, `::1`), unspecified (`0.0.0.0/8`, `::`), link-local/metadata (`169.254.0.0/16`, `fe80::/10`), multicast, and IPv4-mapped IPv6 equivalents (`::ffff:127.0.0.1`) on outbound notifications, SMTP, and camera probes/RTSP. Allow LAN (`192.168.0.0/16`, `10.0.0.0/8`, `172.16.0.0/12`, Tailscale `100.64.0.0/10`) and public IPs (including RFC 5737 test ranges used in unit tests). Provide an optional env escape hatch `IPCAM_ALLOWED_LOOPBACK_PORTS` (comma-separated ports, default `""`), which **never** allows `go2rtc` internal ports (`1984`, `8554`).
3. **Auth & Sessions:** Reject empty `auth_password` at startup (`ValueError`) when `auth_enabled=True`. Emit a prominent `WARNING` when `auth_password` is still `"ipcamera"` or `"changeme"` (keeping local dev/tests working). Derive session signing key via `HMAC-SHA256(auth_secret, auth_password)` so password changes immediately invalidate existing sessions. Store `session_epoch: int` in SQLite `app_settings` (default `0`, incremented on `POST /logout`) and encode it in the cookie token so logout revokes copied cookies. Rate-limit failed logins per client IP (`5` failures / `300s` → HTTP `429`). Create `.auth_secret` atomically (`os.open(..., 0o600)` on a sibling temp file + `os.replace()`).
4. **CSP & Fonts:** Self-host `IBM Plex Sans` and `IBM Plex Mono` WOFF2 (latin subset, weights 400/500/600/700) in `src/ipcamera/delivery/static/fonts/` with `@font-face` (`font-display: swap`) in `styles.css`. Remove `fonts.googleapis.com` and `fonts.gstatic.com` links from all 5 HTML pages so CSP stays strictly `'self'` with zero external requests.

---

## 2. Architecture & Component Design

### 2.1 Perimeter, Proxy & Static Boundary (`src/ipcamera/delivery/app.py`)

- **Close Critical HLS proxy path traversal (`/api/hls/hls/{subpath:path}`):**
  - Match `subpath` strictly against `^[a-zA-Z0-9][a-zA-Z0-9_-]*\.(?:m3u8|ts|mp4|m4s)$`; reject everything else (slashes, `..`, percent-encoded traversal, API paths like `config` or `streams`) with HTTP `400`.
  - Allowlist forwarded query parameters to `{"id", "n", "m", "mp4"}`; drop all others.
- **Generic upstream error responses:**
  - On `/api/webrtc/{camera_id}`, `/api/stream/{camera_id}`, `/api/hls/stream.m3u8`, and `/api/hls/hls/{subpath}`, log `httpx.HTTPError` internally (type + context, never secrets) and return HTTP `502` with generic detail `"Upstream stream error"`.
- **Static HTML auth boundary (`auth_middleware`):**
  - When `auth_enabled=True` and unauthenticated, allow `/static/offline.html` (required for service worker precaching from `/login`) and non-HTML static assets (`.js`, `.css`, `.svg`, `.png`, `.woff2`, `.ico`, `.webmanifest`), but redirect direct unauthenticated requests to `/static/*.html` (such as `/static/index.html`, `/static/settings.html`, `/static/recordings.html`, `/static/info.html`) to `/login` (`303`).
- **Query & cache bounds:**
  - `GET /api/clips`: change `limit` to `int = Query(default=200, ge=1, le=2000)`.
  - Bound `clip_codec_cache` to max `1000` entries using FIFO eviction (pop oldest key on insert when full).
  - Guard `POST /api/setup/cameras/{camera_id}/test` with `asyncio.Semaphore(2)` so concurrent probe requests cannot spawn unbounded `ffprobe` processes.

### 2.2 Delivery Security Module (`src/ipcamera/delivery/security.py`)

A pure, small delivery-layer module with no database or network dependencies:

- **Security headers helper (`apply_security_headers(response, path)`):**
  - `X-Content-Type-Options: nosniff`
  - `X-Frame-Options: DENY`
  - `Referrer-Policy: no-referrer`
  - `Permissions-Policy: camera=(), microphone=(), geolocation=()`
  - `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self' ws: wss:; font-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'`
    - `style-src 'unsafe-inline'` is retained intentionally for dynamic inline meter widths/positions and `offline.html`.
    - `script-src 'self'` blocks all inline scripts and event-handler attributes.
  - `Cache-Control: no-store` on `/api/*` and authenticated HTML routes (`/`, `/recordings`, `/settings`, `/info`) when the caller has not already set a `Cache-Control` header.
- **CSRF / Origin validation (`is_same_origin_request(headers, fallback_host)`):**
  - Applied to all `POST`, `PUT`, `PATCH`, and `DELETE` requests via HTTP middleware (returns HTTP `403` on mismatch).
  - Effective host+port comes from the first entry of `X-Forwarded-Host` if present, otherwise `Host`, falling back to `fallback_host`. Default ports (`:80` for `http`, `:443` for `https`) are normalized for comparison.
  - If `Sec-Fetch-Site` is present: accept only `"same-origin"` (or `"none"` on `POST /login`); reject `"cross-site"` and `"same-site"` (closes cross-port CSRF on the same Pi host).
  - If `Origin` is present: require `urlsplit(origin).netloc` (normalized) to match the effective host+port.
  - Else if `Referer` is present: require `urlsplit(referer).netloc` (normalized) to match the effective host+port.
  - If none of `Sec-Fetch-Site`, `Origin`, or `Referer` are present (non-browser API clients and FastAPI `TestClient`): allow.
- **WebSocket Origin check (`is_ws_origin_allowed(websocket)`):**
  - Called **before** `websocket.accept()` on `/ws/audio-levels` and `/ws/stream/{camera_id}`.
  - If `Origin` header is present, require normalized host+port match with effective host; otherwise close with code `1008`.
- **Login rate limiter (`LoginRateLimiter`):**
  - In-memory sliding window per client IP: default `max_failures=5`, `window_seconds=300.0`, `max_tracked_ips=4096` (evicting oldest entries when full to bound memory).
  - Injectable `clock: Callable[[], float] = time.monotonic` for deterministic tests.
  - Methods: `is_blocked(client_ip) -> bool`, `record_failure(client_ip) -> None`, `reset(client_ip) -> None`.
  - When blocked on `POST /login`, log `WARNING` and return HTTP `429` (`Too Many Requests`, with `Retry-After` header).
- **Body size limit helper (`read_limited_body(request, max_bytes)`):**
  - Streams `request.stream()` accumulating up to `max_bytes + 1` bytes; raises `PayloadTooLargeError` (mapped to HTTP `413`) as soon as `max_bytes` is exceeded (also rejects oversized `Content-Length` upfront).
  - Enforced at `8192` bytes on `POST /login` and `65536` bytes on `POST /api/webrtc/{camera_id}`.
- **Endpoint identity helpers (secret-reuse defense):**
  - `same_camera_endpoint(existing_url: str, host: str, port: int, username: str) -> bool`
  - `same_http_origin(existing_url: str, new_url: str) -> bool`
  - `same_smtp_endpoint(existing_host: str, existing_port: int, existing_username: str, host: str, port: int, username: str) -> bool`
  - Used in `app.py` before reusing a stored secret when an incoming secret field is `None` or `""`. Changing target host, port, scheme, or username clears/ignores the stored secret instead of sending it to the new host.

### 2.3 Authentication & Revocable Sessions (`delivery/auth.py`, `infrastructure/settings.py`, `infrastructure/sqlite_repo.py`)

- **`delivery/auth.py`:**
  - `derive_signing_key(secret: str, password: str) -> bytes`: `hmac.new(secret.encode("utf-8"), password.encode("utf-8"), hashlib.sha256).digest()`.
  - `sign_session(username: str, secret: str, *, password: str, epoch: int = 0, now: int | None = None) -> str`: creates `f"{username}:{epoch}:{expires}:{sig}"`.
  - `verify_session(token: str | None, secret: str, *, password: str, expected_epoch: int = 0, now: int | None = None) -> str | None`: strictly requires 4 colon-separated parts (`rsplit(":", 3)`), checks integer `epoch == expected_epoch`, integer `expires >= current_ts`, and constant-time HMAC signature against `derive_signing_key(secret, password)`.
- **`infrastructure/sqlite_repo.py`:**
  - `load_session_epoch(self) -> int` (reads `app_settings` key `'session_epoch'`, defaults to `0`).
  - `bump_session_epoch(self) -> int` (atomically increments and persists `'session_epoch'`, returns new value).
  - In `_init_schema()`, apply `os.chmod(self._db_path, 0o600)` (ignoring `OSError` only if unsupported filesystem) so database secrets are owner-readable only.
- **`infrastructure/settings.py`:**
  - Add `allowed_loopback_ports: str = ""` (`IPCAM_ALLOWED_LOOPBACK_PORTS`).
  - Add `parsed_allowed_loopback_ports(self) -> frozenset[int]` parsing comma-separated integers in `1..65535` and explicitly discarding `{1984, 8554}`.
  - Validator `_validate_auth_password`: if `self.auth_enabled` and `not self.auth_password.strip()`, raise `ValueError("IPCAM_AUTH_PASSWORD must not be empty when auth is enabled")`. If `self.auth_password in {"ipcamera", "changeme"}`, log a clear `WARNING`.
  - Validator `_ensure_persisted_auth_secret`: create a sibling temp file with `os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)`, write the 256-bit hex secret, and commit via `os.replace(tmp_path, secret_file)`. If an existing `.auth_secret` is readable, ensure its mode is `0o600`.
- **`delivery/app.py`:**
  - Pass `password=cfg.auth_password` and `expected_epoch=epoch` (loaded via `storage.load_session_epoch()`) in `auth_middleware`, `/login`, `/logout`, `/ws/audio-levels`, and `/ws/stream/{camera_id}`.
  - On `POST /logout`, call `await asyncio.to_thread(storage.bump_session_epoch)` before deleting the browser cookie.
  - Keep a lightweight in-memory cache of `session_epoch` synced on load/bump (or read from SQLite; reading one PK row is microseconds). Using a tiny local holder updated on `bump_session_epoch()` avoids blocking the event loop on every static/API request while `storage.load_session_epoch()` initializes it at startup.
  - Log `WARNING` on failed logins (client IP + username truncated, never password).

### 2.4 Input Validation & Outbound SSRF Guard

- **`src/ipcamera/domain/models.py`:**
  - Tighten `Camera.id` pattern to `^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$` (disallows leading `-` and caps length at 64).
  - Add field validator on `Camera.rtsp_url` and `Camera.sub_rtsp_url` requiring `rtsp://` or `rtsps://` prefix (case-insensitive) and rejecting whitespace or ASCII control characters (`< 0x20` or `0x7f`).
- **`src/ipcamera/delivery/schemas.py`:**
  - Add strict validators and `max_length` constraints:
    - `host`: non-empty, `max_length=253`, reject `@`, `/`, `?`, `#`, whitespace, control chars.
    - `path` / `sub_path`: `max_length=512`, reject whitespace and control chars.
    - `id` (`SetupCameraCreateIn`): pattern `^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$`.
    - `name`, `title`, `vendor`, `model`, `username`, `password`: sensible `max_length` caps (`128` for names/vendor/model, `256` for credentials).
    - `ntfy_url`, `webhook_url`, `public_base_url`: when non-empty, require `http://` or `https://` scheme and valid hostname (`max_length=512`).
    - `ntfy_topic`, `telegram_bot_token`, `telegram_chat_id`, `smtp_host`, `smtp_username`, `smtp_password`, `smtp_from`, `smtp_to`, `webhook_secret`: `max_length` caps (`256`–`512`).
  - Update `build_rtsp_url()` to bracket literal IPv6 hosts (`[{host}]`) when `:` is present and not already bracketed.
- **`src/ipcamera/infrastructure/network_guard.py`:**
  - `class OutboundTargetError(ValueError):`
  - Pure `is_ip_allowed(ip: ipaddress.IPv4Address | ipaddress.IPv6Address, port: int, allowed_loopback_ports: frozenset[int] = frozenset()) -> bool`:
    - Unwrap `ip.ipv4_mapped` if `isinstance(ip, ipaddress.IPv6Address)` and `ip.ipv4_mapped is not None`.
    - Reject if `ip.is_unspecified`, `ip.is_link_local`, or `ip.is_multicast`.
    - If `ip.is_loopback`: allow **only** when `port in allowed_loopback_ports` AND `port not in {1984, 8554}`.
    - Otherwise allow (explicitly allows RFC 1918 LAN, Tailscale `100.64.0.0/10`, public IPs, and RFC 5737 test ranges — do **not** check `is_private` or `is_reserved`).
  - `async def validate_outbound_host(host: str, port: int, *, allowed_loopback_ports: frozenset[int] = frozenset(), resolver: HostResolver | None = None) -> None`
    - Strips surrounding `[` `]` for IPv6 literals. If `host` is a literal IP, checks `is_ip_allowed` directly.
    - Otherwise resolves via `resolver` (default: `loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)`) and validates every returned IP; rejects empty resolution or any blocked IP.
  - `async def validate_outbound_url(url: str, *, allowed_loopback_ports: frozenset[int] = frozenset(), resolver: HostResolver | None = None) -> None`
    - Requires `scheme in {"http", "https"}` and non-empty `hostname`, derives port (`80` / `443` default), delegates to `validate_outbound_host`.
  - Wire into:
    - `app.py`: `create_setup_camera`, `update_setup_camera`, `test_setup_camera`, `update_notification_settings`, `test_notification_settings` (return HTTP `400` on `OutboundTargetError`).
    - `rtsp_probe.py`: optional `allowed_loopback_ports: frozenset[int] = frozenset()` parameter on `probe_rtsp_stream`; validates parsed host/port before spawning `ffprobe` and broadens `_RTSP_CRED_RE = re.compile(r"rtsps?://[^\s/]+@", re.IGNORECASE)`.
    - `notifier.py`: optional `allowed_loopback_ports: frozenset[int] = frozenset()` and `resolver` constructor arguments; validates `ntfy_url`, `smtp_host`/`smtp_port`, and `webhook_url` before sending; uses `follow_redirects=False` on `httpx.AsyncClient`; uses `smtp.starttls(context=ssl.create_default_context())`; catches `httpx.HTTPError` in `_send_telegram` and raises `RuntimeError(f"Telegram transport error: {type(exc).__name__}")` so the bot token URL never leaks into error details or logs.

### 2.5 Emergency Low-Disk Safety Floor (`src/ipcamera/application/maintenance.py`)

- Define `_EMERGENCY_FREE_DISK_PCT = 3.0`.
- In `_enforce_disk_space_sync()`:
  - If `usage.free_pct < _EMERGENCY_FREE_DISK_PCT` (even when `settings.min_free_disk_pct == 0` or `settings.protect_manual_recordings == True`), clear compat cache and delete oldest non-active clips (`exclude_ids=protected_clip_ids`, **`protect_manual=False`**) until free space reaches at least `min(90.0, max(target_free_pct, _EMERGENCY_FREE_DISK_PCT + 2.0))` (i.e., ≥5.0% floor recovery).
  - Log a prominent `WARNING` whenever emergency mode triggers.
  - Note: active recordings (`protected_clip_ids`) remain protected; if `disk_usage_for` is `None` or `root_available()` is `False`, behavior stays unchanged.

### 2.6 WebSocket Broadcaster Cap (`src/ipcamera/delivery/broadcaster.py`)

- Add `MAX_CLIENTS = 32` (configurable via `__init__(self, max_clients: int = 32)`).
- Return `bool` from `connect(websocket)`: if `len(self._clients) >= self._max_clients`, close the socket with code `1013` and return `False`.

### 2.7 Frontend XSS Prevention, CSP Compliance & Local IBM Plex Fonts (`src/ipcamera/delivery/static/`)

- **`camera-identity.js`:** Export `window.escapeHtml = escapeText` (reuse the existing escaping function — no duplication).
- **`app.js`:** Escape every interpolated dynamic value inside `innerHTML` (`displayTitle`, `cam.name`, `cam.id`, `formatAudioSummary`/`formatVisionSummary`, `a.text`, `a.href`, `a.actionLabel`, `a.severity`, `camLabel`, `reason`, `dur`, mini-clip rows).
- **`recordings.js`:** Escape every interpolated dynamic value inside `innerHTML` (`camLabel`, `triggerInfo.label`, `triggerInfo.kind`, `group.label`, `day.label`, `subParts`, `peakPill`, `proxyPill`).
- **Inline script removal (for `script-src 'self'`):**
  - `login.html`: move inline error-banner script to `static/login.js?v=1`.
  - `offline.html`: replace `onclick="location.reload()"` and inline `<script>` with `static/offline.js?v=1` (`#retry-btn` click handler + `online` listener).
  - `sw.js`: add `"/static/offline.js?v=1"` to `PRECACHE_URLS` and bump `CACHE_NAME` from `"ipcamera-shell-v1"` to `"ipcamera-shell-v2"`.
- **Self-hosted IBM Plex fonts (`static/fonts/`):**
  - Add latin-subset WOFF2 files for `IBM Plex Sans` (400, 500, 600, 700) and `IBM Plex Mono` (400, 500, 600, 700) in `src/ipcamera/delivery/static/fonts/`.
  - Add `@font-face` declarations with `font-display: swap` at the top of `styles.css`.
  - Remove `fonts.googleapis.com` and `fonts.gstatic.com` `<link>` tags from `index.html`, `recordings.html`, `settings.html`, `info.html`, and `login.html`.
  - Bump `?v=` query parameters on modified assets (`styles.css?v=64`, `camera-identity.js?v=3`, `app.js?v=69`, `recordings.js?v=32`) and update `tests/delivery/test_api.py:670`.

### 2.8 Supply Chain, File Permissions, Docker Hardening & CI

- **Pinned SHA-256 model & binary downloads:**
  - `scripts/install_yamnet.sh`: pin `tensorflow/models` CSV URL to an immutable commit SHA and verify SHA-256 checksums for both `yamnet.onnx` (`97e095701a0d7849a087f7d6b70820f086eac2c353df3ca341722cfa2d5d16e5`) and `yamnet_class_map.csv` (`cdf24d193e196d9e95912a2667051ae203e92a2ba09449218ccb40ef787c6df2`).
  - `scripts/install_yolo.sh`: pin `aaurelions/yolo11n.onnx` URL to the exact commit SHA matching current `models/yolo11n.onnx` (`5ad2aa77f7f678c06880f024444cb02f5eb53f991b4a64c819805c6c701fc9b8`) and verify SHA-256 checksum. (Switching to a 320×320 model is intentionally deferred to Track B.)
  - `scripts/dev.sh`: pin `GO2RTC_VERSION=1.9.15` (matching `deploy/Dockerfile`) and verify SHA-256 of the downloaded macOS `.zip` using `shasum -a 256 -c` (with official release checksums fetched during implementation).
  - Add a portable helper pattern supporting both `sha256sum` (Linux/Docker) and `shasum -a 256` (macOS).
- **File permissions & atomic config write:**
  - `deploy/entrypoint.sh`: add `umask 077` right after `set -euo pipefail`, before `touch "$CONFIG_FILE"`.
  - `infrastructure/go2rtc.py`: write `go2rtc.yaml` atomically to a sibling temp file with `0o600` (`os.open(..., 0o600)` + `os.replace()`).
  - `infrastructure/sqlite_repo.py`: `chmod(0o600)` on `self._db_path` inside `_init_schema()`.
- **Docker Compose hardening (`deploy/docker-compose.yml`):**
  - Add `cap_drop: [ALL]`, `security_opt: [no-new-privileges:true]`, `read_only: true`, `tmpfs: [/tmp, /home/ipcam/.cache]`, `pids_limit: 256`, `mem_limit: 2g`, and environment `PYTHONDONTWRITEBYTECODE: "1"`.
  - Note: keep `network_mode: host` and existing volume mounts (`../src:/app/src:ro`, `../cameras.yaml:/app/cameras.yaml:ro`, `../recordings:/app/recordings`, `../data:/app/data`).
- **CI (`.github/workflows/ci.yml`):**
  - Add top-level `permissions: contents: read`.
  - Add `node --check src/ipcamera/delivery/static/*.js` step.
  - Add dependency vulnerability check (`uvx pip-audit --strict` or non-blocking note — start with `uvx pip-audit` on exported locked requirements so known CVEs are caught).

---

## 3. Explicitly Out of Scope (Tracks B–D)

- Replacing 640×640 `yolo11n.onnx` with 320×320 / INT8, `clip_transcoder` HLS semaphore & `nice`/`ionice`, shared `httpx.AsyncClient`, `-allowed_media_types audio`, ORT tuning, and flash write-amplification fixes → **Track B (Pi 5 Performance)**.
- Browser MSE/HLS negotiation, iOS fullscreen/notch/download UX, transcode loading overlay contrast, Firefox ESR `:has()` → **Track C (Cross-Browser & PWA)**.
- Splitting `app.py` / `ffmpeg_recorder.py`, SQLite connection closing (`contextlib.closing`), graceful shutdown, `go2rtc` cold-start retry, and Docker log rotation → **Track D (24/7 Reliability & Modularity)**.

---

## 4. Verification Criteria

- **Automated:**
  - `make check` (`uv run ruff check src tests`, `uv run mypy src`, `uv run pytest`) passes with zero errors and new regression tests covering every finding above.
  - `node --check src/ipcamera/delivery/static/*.js` passes with exit code `0`.
  - Static HTML audit confirms zero inline `<script>` blocks, zero `on*=` attributes, and zero `fonts.googleapis.com` / `fonts.gstatic.com` references across `src/ipcamera/delivery/static/*.html`.
- **Manual / Live (explicitly deferred until Pi 5 / browser test):**
  - Running the hardened Docker container (`read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`, `umask 077`) on Raspberry Pi 5 (`make deploy-pi`) and checking `docker ps` health + recordings/go2rtc writes.
  - Opening the UI in a browser and confirming IBM Plex loads locally from `/static/fonts/` with zero CSP violations in DevTools Console.
