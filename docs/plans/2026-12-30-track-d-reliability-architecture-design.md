# Track D — Reliability, Architecture & Camera-Offline Notifications Design

**Date:** 2026-12-30  
**Status:** Approved for planning (no Track D code modified yet)  
**Scope:** Pure domain camera-health state machine and passive-first monitor, separate offline/recovery notification cooldowns, tracked background notification tasks, clean `lifespan` shutdown order, graceful uvicorn/Docker shutdown timeouts, SQLite-aware `/health` endpoint, modular split of `src/ipcamera/delivery/app.py` (1,378 lines) into `AppContext` + 5 `APIRouter` modules, live WebSocket `camera_health` push, `/settings` & `/info` visibility, and `docs/ROADMAP.md` update.  
**Execution policy:** Inline execution in T3 Code; no autonomous `git commit` or `git push`.

---

## 1. Locked-in User Decisions

| Decision | Choice | Summary |
| --- | --- | --- |
| Q1 — Scope | **Option A** | Full Track D: (1) camera-offline & recovery notifications, (2) reliability hardening (`lifespan` shutdown order, graceful shutdown timeout, tracked notification tasks, `/health` SQLite probe), (3) `app.py` refactor into `AppContext` + 5 focused routers. |
| Q2 — Detection strategy | **Option 1** | Passive-first via pre-roll buffer freshness (`is_buffer_fresh`: running FFmpeg process + newest non-empty `/dev/shm` segment `mtime <= 30s`), falling back to a single `go2rtc.fetch_snapshot(sub_or_main)` only when the buffer is absent or stale. Poll interval `30s`, startup grace `60s`, configurable offline grace `30–600s` (default `90s`), recovery after `2` consecutive healthy checks. |
| Q3 — Visibility & UI | **Option 2** | `/settings` Meldingen toggle + offline-grace presets; `/health` returning `status`, `db_ok`, `cameras`, `online_cameras`, `offline_cameras` (HTTP `200` on `ok`/`degraded`, HTTP `503` only on DB failure); `/api/info` + `/info` health badges & `offline_since`; `CameraOut` initial health + live WebSocket `camera_health` push on `/ws/audio-levels` into `/` `dashboard-alerts`; mark `Camera Offline Notification` as `[x]` in `docs/ROADMAP.md`. |
| Architecture | **Approach 1** | Pure domain `CameraHealthTracker` (`src/ipcamera/domain/health.py`) + `CameraHealthMonitorService` (`src/ipcamera/application/health_monitor.py`) + `BackgroundTaskGroup` (`src/ipcamera/application/task_utils.py`) + typed `AppContext` (`src/ipcamera/delivery/context.py`) + 5 `APIRouter` factories under `src/ipcamera/delivery/routers/` (`pages_auth.py`, `setup.py`, `cameras.py`, `clips.py`, `streams.py`), preserving all existing `app_module.*` test monkeypatch seams. |

### Out of Scope for Track D

- ONVIF motion/person event subscriptions.
- Voice Activity Detection (VAD) or 30s rolling dBFS sparkline calibration UI.
- Frontend/backend migration to a React/TypeScript SPA.
- Autonomous `git commit` or `git push`.

---

## 2. Architecture & Component Design

### 2.1 Pure Domain Health State Machine & Passive-First Monitor

- **`src/ipcamera/domain/health.py` (no I/O, deterministic with injected UTC timestamps):**
  - `CameraHealthStatus(StrEnum)`: `CHECKING = "checking"`, `ONLINE = "online"`, `OFFLINE = "offline"`.
  - `CameraHealthTransition(StrEnum)`: `NONE = "none"`, `WENT_OFFLINE = "went_offline"`, `RECOVERED = "recovered"`.
  - `CameraHealthSnapshot` (frozen slotted dataclass): `camera_id`, `status`, `offline_since`, `last_seen_at`, `checked_at`.
  - `CameraHealthTracker`: tracks per-camera `_CameraHealthState` with:
    - **Startup grace (`startup_grace_seconds = 60.0`):** while a camera has never been observed healthy, it stays `checking` (suppressing false offline alerts during boot or deploy). After the grace window elapses without a healthy check, the normal offline timer governs transitions.
    - **Offline threshold:** first failed check records `first_failure_at`; once `(now - first_failure_at) >= offline_grace_seconds` (configurable `30–600s`, default `90s`), state transitions to `offline` with `offline_since = first_failure_at` and emits `WENT_OFFLINE`.
    - **Recovery hysteresis (`recovery_checks = 2`):** from `offline`, two consecutive healthy checks (~60s stable) are required before transitioning to `online` (`offline_since = None`) and emitting `RECOVERED`. Single transient successes on flapping Wi-Fi do not spam alerts.
    - `remove(camera_id)` drops disabled or removed cameras from tracking; `snapshot(camera_id)` returns the current `CameraHealthSnapshot` (or a default `checking` snapshot for unknown IDs); `counts(camera_ids)` returns `(online_count, offline_count)`.
- **`src/ipcamera/application/ports.py`:** add narrow protocol `BufferLivenessSource` with `is_buffer_fresh(camera_id: str, max_age_seconds: float = 30.0) -> bool`.
- **`src/ipcamera/infrastructure/ffmpeg_recorder.py`:** implement `is_buffer_fresh()` on `FfmpegClipRecorder`:
  - Checks that a `_PreRollBuffer` exists for `camera_id` with `buf.process.returncode is None`.
  - Inspects the newest segment from `list_segments(buf.buffer_dir)` guarded against `OSError` (concurrent janitor pruning).
  - Returns `True` only when segment size `> 0` and `(self._clock.now().timestamp() - stat.st_mtime) <= max_age_seconds`.
- **`src/ipcamera/application/health_monitor.py` (`CameraHealthMonitorService`):**
  - Polls each enabled camera every `30.0s` (with an immediate initial check loop).
  - Passive-first check: calls `self._buffer_liveness.is_buffer_fresh(camera.id, max_age_seconds=30.0)`; if `True`, marks healthy with zero extra CPU or network traffic.
  - Fallback only when buffer is absent or stale: calls `await self._snapshot_source.fetch_snapshot(f"{camera.id}_sub" if camera.sub_rtsp_url else camera.id)` via the pooled `Go2RtcClient`.
  - Emits `CameraHealthEvent` via `on_status` **only when `status` changes** (avoiding routine WebSocket churn).
  - Dispatches notifications through `BackgroundTaskGroup` when both `settings.enabled`, `settings.notify_on_camera_offline`, and `camera.notifications_enabled` are `True`.
- **`src/ipcamera/domain/models.py` & `src/ipcamera/infrastructure/notifier.py`:**
  - `NotificationSettings` adds `notify_on_camera_offline: bool = True` and `camera_offline_grace_seconds: int = Field(default=90, ge=30, le=600)` (backward-compatible with existing SQLite JSON rows).
  - `NotificationEvent` adds `cooldown_key: str | None = None`. `NotificationDispatcher.notify()` tracks `_last_sent` under `event.cooldown_key or event.camera_id`.
  - Offline event: `reason="camera_offline"` (`"Camera onbereikbaar"`), `include_snapshot=False`, `link_path="/info"`, `cooldown_key=f"health:offline:{cam.id}"`, ntfy tags `warning,camera`, link label `"Open systeeminfo"`.
  - Recovery event: `reason="camera_recovered"` (`"Camera weer online"`), `include_snapshot=False`, `link_path=None`, `cooldown_key=f"health:recovered:{cam.id}"`, ntfy tags `white_check_mark,camera`, link label `"Open camera"`.
  - Separate cooldown namespaces guarantee motion alerts never suppress offline/recovery alerts and an offline alert never suppresses its matching recovery alert.

### 2.2 Reliability Hardening

- **`src/ipcamera/application/task_utils.py` (`BackgroundTaskGroup`):**
  - Shared helper (~35 lines, Rule of Three across `AudioMonitorService`, `VisionMonitorService`, and `CameraHealthMonitorService`).
  - `spawn(coro, *, name=None)` holds a strong reference in `set[asyncio.Task[object]]`, registers a done-callback that discards the task and logs any non-cancelled exception via `logger.exception(...)`.
  - `await cancel_all()` cancels and awaits all remaining tasks during `stop_all()`.
- **`src/ipcamera/application/monitor.py` & `src/ipcamera/application/vision_monitor.py`:**
  - Replace fire-and-forget `asyncio.create_task(self._notifier.notify(...))` with `self._bg_tasks.spawn(...)`, and call `await self._bg_tasks.cancel_all()` inside `stop_all()`.
  - Remove duplicate `max_remaining` assignment in `vision_monitor.py` (lines 224–231).
- **`lifespan` shutdown order in `src/ipcamera/delivery/app.py`:**
  1. Set `ctx.app_loop = None` so clips finalized during shutdown cannot schedule new `disk-space-check` or `compat-warm` tasks.
  2. Stop monitors while `go2rtc` is still open: `await health_monitor.stop_all()`, `await vision_monitor.stop_all()`, `await monitor.stop_all()`.
  3. Cancel and await `maintenance_task`, `probe_task`, `warm_task`, and `ctx.disk_check_task` (which also carries a done-callback logger).
  4. Close pooled clients last: `await clip_transcoder.close()` and `await go2rtc.close()`.
- **Graceful shutdown timeouts:**
  - `deploy/entrypoint.sh`: bump `--timeout-graceful-shutdown 2` → `--timeout-graceful-shutdown 10` so active FFmpeg clips (5s stop timeout) finalize cleanly on restart or `make update-pi`.
  - `deploy/docker-compose.yml`: add `stop_grace_period: 15s` so Docker waits past uvicorn's 10s drain window before `SIGKILL`.
- **SQLite-aware `/health`:**
  - Add `SqliteStorage.ping() -> bool` (`SELECT 1`, returns `False` on `sqlite3.Error`).
  - `GET /health` runs `await asyncio.to_thread(ctx.storage.ping)` and returns `{"status": ..., "db_ok": ..., "cameras": ..., "online_cameras": ..., "offline_cameras": ...}`:
    - `db_ok == False` → HTTP `503`, `status: "error"` (signals a real container failure to Docker `HEALTHCHECK`).
    - `db_ok == True` and `offline_cameras > 0` → HTTP `200`, `status: "degraded"` (a dropped Wi-Fi camera never causes a Docker restart loop).
    - `db_ok == True` and `offline_cameras == 0` → HTTP `200`, `status: "ok"`.

### 2.3 Modular Split of `app.py` (`AppContext` + 5 Routers)

- **`src/ipcamera/delivery/context.py` (`AppContext` dataclass):**
  - Bundles dependencies (`cfg`, `storage`, `camera_repo`, `go2rtc`, `recorder`, `monitor`, `vision_monitor`, `health_monitor`, `maintenance`, `broadcaster`, `clip_transcoder`, `notifier`, `login_limiter`, `probe_cache`, `probe_semaphore`, `clip_codec_cache`, `allowed_loopback_ports`, `start_monitor`, `static_dir`).
  - Replaces 1-element list closures with typed attributes: `session_epoch: int`, `recording_audio: RecordingAudioSettings`, `storage_settings: StorageSettings`, `active_stream_ws: int`, `app_loop: asyncio.AbstractEventLoop | None`, `disk_check_task: asyncio.Task[object] | None`.
  - Centralizes shared helpers: `is_https(request)`, `is_authenticated(token)`, `check_host(host, port, allow_unresolved=...)`, `check_url(url, allow_unresolved=...)`, `collect_storage_summary()`, `evict_deleted_clips(clip_ids)`.
  - Carries two dynamic callable hooks (`probe_rtsp`, `max_stream_ws_clients`) pointing to `app.py`'s module-level symbols so every existing `monkeypatch.setattr(app_module, ...)` test continues passing unchanged.
- **`src/ipcamera/delivery/routers/` (each exposes `build_router(ctx: AppContext) -> APIRouter`):**
  - `pages_auth.py` (~135 lines): `/login` (GET/POST), `/logout`, `/health`, PWA assets (`/favicon.ico`, `/manifest.webmanifest`, `/sw.js`, `/apple-touch-icon*.png`), HTML pages (`/`, `/recordings`, `/settings`, `/info`).
  - `setup.py` (~330 lines): `/api/info`, `/api/storage`, `/api/setup/cameras*` (wired to `health_monitor.start_camera`/`restart_camera`/`update_camera` alongside `monitor` and `vision_monitor`), `/api/setup/order`, `/api/setup/recording-audio`, `/api/setup/storage*`, `/api/setup/notifications*`.
  - `cameras.py` (~105 lines): `/api/cameras` (populates `health_status` and `offline_since`), trigger/vision/triggers PATCH routes, manual `record/start` and `record/stop`.
  - `clips.py` (~140 lines): `/api/clips*`, `/video`, `/hls/*`, `DELETE`, and `_await_or_disconnect`.
  - `streams.py` (~165 lines): `/api/webrtc/*`, `/api/stream/*`, `/api/hls/*`, `/ws/audio-levels`, `/ws/stream/*`.
- **`src/ipcamera/delivery/app.py` (~265 lines):**
  - Composition root (`create_app(settings=None, *, start_monitor=True)`), `_probe_cameras`, `_maintenance_loop`, `lifespan`, `auth_middleware`, `security_and_csrf_middleware`, `/static` mount, and `include_router(...)`.
  - Preserves module-level symbols `Go2RtcClient`, `httpx`, `websockets`, `probe_rtsp_stream`, and `_MAX_STREAM_WS_CLIENTS` (used by `tests/delivery/test_api.py` and `tests/delivery/test_security.py`).

### 2.4 UI, API Schemas, WebSocket & Roadmap

- **`src/ipcamera/delivery/schemas.py`:**
  - `CameraOut`: add `health_status: str = "checking"` and `offline_since: datetime | None = None` (passed via `CameraOut.from_domain(cam, health_status=..., offline_since=...)`).
  - `NotificationSettingsOut` & `NotificationSettingsUpdateIn`: add `notify_on_camera_offline: bool = True` and `camera_offline_grace_seconds: int = Field(default=90, ge=30, le=600)`.
- **`src/ipcamera/delivery/broadcaster.py`:**
  - Add `publish_camera_health(event: CameraHealthEvent) -> None`, broadcasting `{"type": "camera_health", "camera_id", "status", "offline_since", "last_seen_at", "checked_at"}` over `/ws/audio-levels`.
- **`/settings` (`settings.html`, `settings.js`):**
  - Under *Meldingen → Algemeen*: checkbox `notify_on_camera_offline` (`"Melding sturen als camera offline gaat"`) + preset buttons `#notif-offline-grace-presets` (`60`, `90`, `180`, `300` seconds) saving immediately via the existing autosave flow.
- **`/info` (`info.js`, `styles.css`):**
  - Wrap camera badges in `.info-cam-badges`; show a health badge (`Online` / `Offline` / `Controleren…`) using `.state-badge.active-cam`, `.state-badge.offline-cam`, or `.state-badge.confirming`.
  - Show `Onbereikbaar sinds HH:MM` in `.info-cam-meta` when `offline_since` is present.
- **`/` (`app.js`):**
  - Track `serverHealthMap` seeded from `GET /api/cameras` (`cam.health_status`, `cam.offline_since`) and updated on WS `msg.type === "camera_health"`.
  - Merge `streamHealthMap` and `serverHealthMap` in `renderDashboardAlerts()` without duplicate banners; show `"<name> onbereikbaar (sinds HH:MM)"` when server-side offline is reported, clearing immediately upon recovery.
- **Cache-busting & PWA:**
  - Bump `styles.css?v=66` on all 5 HTML pages (`index.html`, `recordings.html`, `settings.html`, `info.html`, `login.html`).
  - Bump `app.js?v=71`, `settings.js?v=43`, `info.js?v=7`, and `sw.js` `CACHE_NAME = "ipcamera-shell-v4"`.
- **`docs/ROADMAP.md`:** mark `Camera Offline Notification` as `[x]`.

---

## 3. Testing & Verification Plan

- **Unit & domain tests:**
  - `tests/domain/test_health.py`: startup grace, offline grace transition, flapping reset, 2-check recovery hysteresis, live grace update, removal, and counts.
  - `tests/application/test_task_utils.py`: strong task tracking, exception logging, and `cancel_all()`.
  - `tests/application/test_health_monitor.py`: passive buffer hit skips snapshot call, stale/missing buffer falls back to `go2rtc.fetch_snapshot`, status-change-only `on_status` emissions, offline/recovery notification gating (`enabled`, `notify_on_camera_offline`, `camera.notifications_enabled`), separate cooldown keys, `stop_camera()`/`stop_all()`.
  - `tests/infrastructure/test_notifier.py`: `camera_offline` / `camera_recovered` text, ntfy tags, `/info` link, independent cooldown namespaces.
  - `tests/infrastructure/test_preroll.py`: `FfmpegClipRecorder.is_buffer_fresh()` for fresh, stale, empty, exited-process, and missing-buffer cases.
  - `tests/infrastructure/test_storage_and_go2rtc.py`: `SqliteStorage.ping()` healthy and DB-failure paths.
  - `tests/delivery/test_broadcaster.py`: `publish_camera_health()` JSON payload shape.
- **Integration & API tests (`tests/delivery/test_api.py`):**
  - Updated `GET /health` assertions for `ok` (200), `degraded` (200 with offline camera), and `error` (503 on DB ping failure).
  - Updated `GET/PUT /api/setup/notifications` covering `notify_on_camera_offline` and `camera_offline_grace_seconds` (including validation bounds `30–600`).
  - `GET /api/cameras` and `GET /api/info` expose `health_status` and `offline_since`.
  - `lifespan` shutdown order test verifying monitors stop before `clip_transcoder.close()` and `go2rtc.close()`.
  - Updated HTML cache-bust assertion (`/static/styles.css?v=66`).
- **Full verification gate:** `make check` (`ruff`, `mypy`, `pytest`, `node --check`, `node --test`).
- **Unverified without live hardware/deploy (to be called out explicitly after execution):**
  - Live Pi 5 camera unplug/reconnect alert delivery via ntfy/Telegram/SMTP/webhook.
  - Live `docker compose stop` graceful shutdown timing with active FFmpeg recording and `stop_grace_period: 15s`.
  - Visual browser check of `/`, `/settings`, and `/info` badges and alert banners.
