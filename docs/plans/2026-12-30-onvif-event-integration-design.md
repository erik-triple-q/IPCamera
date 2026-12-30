# ONVIF Event Integration (P3) Design

**Date:** 2026-12-30  
**Status:** Approved for planning (no implementation code modified yet)  
**Scope:** Optional per-camera ONVIF WS-BaseNotification PullPoint event integration (camera-side motion, person, pet, and vehicle events) via a zero-dependency SOAP 1.2 client over `httpx`, independent `holder="onvif"` recording integration alongside Audio and Vision, SSRF + same-host pinning, live WebSocket badges, `/settings` ONVIF tab with brand port presets and `"Test ONVIF"`, `/recordings` trigger badges, Dutch notification labels, and roadmap/changelog updates.  
**Execution policy:** Inline execution in T3 Code; no autonomous `git commit` or `git push`.

---

## 1. Locked-in User Decisions

| Decision | Choice | Summary |
| --- | --- | --- |
| Q1 — Event scope | **Option A** | Direct recording triggers for camera-side **motion** + **smart/AI events** (`motion`, `person`, `pet`, `vehicle`) via independent recorder `holder="onvif"`, running alongside existing Audio and Vision triggers. |
| Q2 — Protocol & connection | **Option A** | Zero-dependency SOAP 1.2 PullPoint client over existing `httpx`, reusing host/username/password from the camera's `rtsp_url`, with per-camera `onvif_port` (default `8000`) and a `"Test ONVIF"` button that lists discovered topics. |
| Q3 — UI & notifications | **Option A** | Dedicated **ONVIF** tab per camera in `/settings` (enable toggle, port + presets, event checkboxes, duration/extend/cooldown, `"Test ONVIF"`), live icon/event badge and `REC · beweging · Xs` status on `/`, trigger pills on `/recordings`, and alerts through the existing per-camera `notifications_enabled` toggle. |
| Architecture | **Approach A** | Standalone 3-layer PullPoint implementation mirroring `VisionMonitorService` (pure domain model/topic classifier/XML parsers + `OnvifEventSource` port + SSRF-guarded SOAP 1.2 client + `OnvifEventMonitorService`). Zero refactor of working Audio/Vision pipelines (Rule of Three). |

### Out of Scope

- ONVIF PTZ control, imaging settings, or two-way audio.
- Using ONVIF motion events as a pre-gate to wake local YOLO Vision detection.
- Separate per-camera ONVIF username/password override fields (RTSP credentials are reused).
- Push-based inbound ONVIF `Subscribe` webhooks on FastAPI.
- Refactoring `VisionMonitorService` and `OnvifEventMonitorService` into a shared timer abstraction.
- Autonomous `git commit` or `git push`.

---

## 2. Architecture & Component Design

### 2.1 Pure Domain Model, Topic Classifier & Safe XML Parsers

- **`src/ipcamera/domain/onvif_events.py` (no I/O, deterministic):**
  - `MAX_ONVIF_XML_BYTES = 512 * 1024` (512 KiB cap applied both pre-parse and while streaming HTTP responses).
  - `OnvifEventType(StrEnum)`: `MOTION = "motion"`, `PERSON = "person"`, `PET = "pet"`, `VEHICLE = "vehicle"`.
  - `OnvifConfig(BaseModel)` (`ConfigDict(strict=True, frozen=True)`):
    - `enabled: bool = False`
    - `port: int = Field(default=8000, ge=1, le=65535)`
    - `events: list[OnvifEventType] = Field(default_factory=lambda: [OnvifEventType.MOTION])` (empty list matches all recognized event types; default `[MOTION]` provides a safe first enable)
    - `record_duration_seconds: float = Field(default=30.0, gt=0.0, le=3600.0)`
    - `extend_tail_seconds: float = Field(default=15.0, ge=0.0, le=600.0)`
    - `max_duration_seconds: float = Field(default=120.0, gt=0.0, le=7200.0)` with `@model_validator` enforcing `max_duration_seconds >= record_duration_seconds`
    - `cooldown_seconds: float = Field(default=5.0, ge=0.0, le=300.0)`
    - `extend_on_retrigger: bool = True`
  - Frozen slotted dataclasses:
    - `OnvifNotificationEvent(topic: str, event_type: OnvifEventType, active: bool, property_operation: str | None = None)`
    - `OnvifProbeResult(ok: bool, detail: str, events_url: str | None = None, topics: tuple[str, ...] = (), supported_types: tuple[OnvifEventType, ...] = ())`
  - `classify_onvif_topic(topic: str) -> OnvifEventType | None`: namespace-agnostic case-insensitive matching across standard ONVIF and common vendor topics:
    - `motion`: `CellMotionDetector/Motion`, `MotionAlarm`, `MyRuleDetector/Motion`, `MotionDetection`
    - `person`: `PeopleDetect`, `PersonDetect`, `HumanDetect`, `HumanShape`
    - `pet`: `DogCatDetect`, `PetDetect`, `AnimalDetect`, `DogDetect`, `CatDetect`
    - `vehicle`: `VehicleDetect`, `CarDetect`, `VehicleDetection`
  - Safe stdlib `xml.etree.ElementTree` parsers with explicit pre-parse guard rejecting `<!DOCTYPE`, `<!ENTITY`, and payloads exceeding `MAX_ONVIF_XML_BYTES`:
    - `parse_system_utc_time(xml_bytes: bytes) -> datetime | None`
    - `extract_events_xaddr(xml_bytes: bytes) -> str | None` (handles both `GetServices` and `GetCapabilities`)
    - `extract_subscription_address(xml_bytes: bytes) -> str | None`
    - `parse_event_topics(xml_bytes: bytes) -> tuple[str, ...]` (walks `TopicSet` recursively)
    - `parse_pull_messages(xml_bytes: bytes) -> list[OnvifNotificationEvent]` (extracts `Topic`, `Message/@PropertyOperation`, and boolean `SimpleItem` values for `IsMotion`, `State`, `Value`, `IsPeople`, `IsVehicle`, `IsPet`, `Active`, `Motion`; parses `true`/`1` case-insensitively)
  - **Startup false-positive guard:** `PropertyOperation="Initialized"` messages emitted immediately after subscribing are preserved on the parsed event object but ignored as recording triggers; only `active=True` events whose `property_operation` is `"Changed"` or `None` start or extend a recording.
- **`src/ipcamera/domain/models.py`:**
  - Add `onvif: OnvifConfig = Field(default_factory=OnvifConfig)` to `Camera`. Existing `cameras.yaml` files and SQLite rows without an `onvif` key continue loading unchanged.

### 2.2 Port & Zero-Dependency SOAP 1.2 PullPoint Client

- **`src/ipcamera/application/ports.py`:**
  - Add `OnvifEventSource(Protocol)`:
    - `async def probe(self, camera: Camera, *, port_override: int | None = None) -> OnvifProbeResult`
    - `def stream_events(self, camera: Camera) -> AsyncIterator[list[OnvifNotificationEvent]]`
- **`src/ipcamera/infrastructure/onvif_client.py` (`OnvifPullPointClient`):**
  - Parses `(host, username, password)` directly from `camera.rtsp_url` using stdlib `urllib.parse.urlsplit` + `unquote` (strictly keeping `infrastructure` independent of `delivery.schemas`) and targets `http://<host>:<port>/onvif/device_service` (IPv6-safe bracket formatting).
  - **Authentication:**
    - Generates WS-Security `UsernameToken` `PasswordDigest = Base64(SHA1(nonce_bytes + created_iso_bytes + password_utf8))` using `secrets.token_bytes(16)` and UTC timestamps adjusted by the camera's clock offset.
    - Performs one unauthenticated `GetSystemDateAndTime` call (3s timeout, silent fallback to `0.0s` offset) when opening a session so cameras with skewed clocks pass digest validation.
    - On HTTP `401`, retries once with `httpx.DigestAuth(username, password)` to support cameras expecting HTTP Digest auth instead of WS-Security.
  - **Service discovery:** calls `GetServices` (`IncludeCapability=false`) first and falls back to `GetCapabilities` (`Category=Events`) when no Events XAddr is returned.
  - **`probe()` flow:** discovers `Events` XAddr, fetches `GetEventProperties` to list `topics` and unique `supported_types`, then verifies `CreatePullPointSubscription` (`PT30S`) followed immediately by best-effort `Unsubscribe` (`2s` timeout) so PullPoint support is verified end-to-end.
  - **`stream_events()` flow:** `CreatePullPointSubscription` (`PT60S`) → long-poll loop of `PullMessages` (`Timeout=PT10S`, `MessageLimit=16`, HTTP timeout `18s`) with periodic `Renew` (`PT60S`) every `30s` → best-effort `Unsubscribe` (`2s` timeout) inside `finally` so limited camera subscription slots are never leaked.
  - **SSRF & security hardening:**
    - Every outbound URL (`device_service`, `events_url`, `subscription_url`) is validated with `validate_outbound_url(..., allowed_loopback_ports=..., resolver=...)`.
    - **Same-host pinning:** camera-returned `events_url` and `subscription_url` must match the configured camera RTSP hostname (case-insensitive, stripped of brackets/trailing dot) and use `http` or `https` with no userinfo or backslashes. A camera can never redirect requests to `127.0.0.1:1984` (`go2rtc`) or another host.
    - `follow_redirects=False` on `httpx.AsyncClient`.
    - Streaming body read enforcing `MAX_ONVIF_XML_BYTES` (`512 KiB`) before parsing XML.
    - Sanitized Dutch error messages; credentials are never logged or returned.

### 2.3 Monitor Service, API, WebSocket, UI & Notifications

- **`src/ipcamera/application/onvif_monitor.py` (`OnvifEventMonitorService`):**
  - Mirrors `VisionMonitorService` lifecycle (`start_camera`, `stop_camera`, `update_camera_metadata`, `restart_camera`, `stop_all`) and uses `_RECORDER_HOLDER = "onvif"`.
  - `OnvifStatusEvent` frozen slotted dataclass: `camera_id`, `timestamp`, `event_type`, `recording`, `remaining_seconds`, `max_remaining_seconds`, `trigger_reason`.
  - Processes batches in `process_events(camera, events)`:
    - Ignores events with `property_operation == "Initialized"` or `active is False`.
    - Filters against `camera.onvif.events` (empty list matches all `OnvifEventType` values).
    - Enforces `cooldown_seconds` after the last finalized ONVIF recording ends.
    - Starts a clip via `recorder.start(camera.id, now, trigger_reason=event_type.value, holder="onvif")`. Because `AudioMonitorService` already manages the rolling pre-roll buffer for enabled cameras, ONVIF clips automatically include pre-roll footage and share active recordings cleanly with Audio and Vision.
    - Extends `recording_until` up to `started_at + max_duration_seconds` when `extend_on_retrigger` is enabled.
    - Dispatches `NotificationEvent` via `BackgroundTaskGroup` when `camera.notifications_enabled` is `True`.
  - **Exact stop timing & live countdown:** spawns a lightweight 1s `_recording_watcher(camera_id)` task only while an ONVIF recording is active; cancels it on finalize/stop. Recordings end at `min(until, hard_cap)` without waiting for the 10s `PullMessages` timeout, and idle cameras incur zero polling overhead.
  - **Reconnect backoff:** exponential backoff `3s → 6s → 12s → 30s` (resetting after a healthy event batch or sustained session) prevents log spam during camera reboots.
- **`src/ipcamera/infrastructure/notifier.py`:**
  - Add Dutch `_REASON_LABELS`: `"motion": "Beweging gedetecteerd"`, `"pet": "Dier gedetecteerd"`, `"vehicle": "Voertuig gedetecteerd"`.
- **Delivery layer (`src/ipcamera/delivery/`):**
  - `schemas.py`: expose `onvif: OnvifConfig` on `CameraOut` and `SetupCameraOut`; add `OnvifUpdateIn`, `OnvifTestIn(port: int | None = Field(default=None, ge=1, le=65535))`, and `OnvifTestOut(ok, detail, events_url, topics, supported_types)`.
  - `broadcaster.py`: add `publish_onvif(event: OnvifStatusEvent)` emitting `{type: "onvif", camera_id, timestamp, event_type, recording, remaining_seconds, max_remaining_seconds, trigger_reason}` over `/ws/audio-levels`.
  - `context.py`: store `onvif_monitor: OnvifEventMonitorService` and `onvif_client: OnvifEventSource`.
  - `routers/cameras.py`: add `PATCH /api/cameras/{camera_id}/onvif`; restart `onvif_monitor` in `toggle_camera_triggers`.
  - `routers/setup.py`: add `POST /api/setup/cameras/{camera_id}/onvif/test` (SSRF-checked with `ctx.check_host` and bounded by `ctx.probe_semaphore`); sync `onvif_monitor` on camera create/update/quick-patch (restart when `enabled` or connection URL changes, else `update_camera_metadata`).
  - `app.py`: construct `OnvifPullPointClient` and `OnvifEventMonitorService`, start in `lifespan`, and stop `onvif_monitor` alongside `vision_monitor` **before** `monitor.stop_all()`, `clip_transcoder.close()`, and `go2rtc.close()`.
- **Web UI (`src/ipcamera/delivery/static/`):**
  - `settings.js` + `styles.css`: add 4th tab **ONVIF** (`.settings-tabs` updated to 4 columns with `@container (max-width: 420px)` 2×2 fallback). Includes enable toggle, port input + quick brand presets (`8000` Reolink, `888` Foscam, `80` Hikvision, `2020` Tapo), `"Test ONVIF"` button displaying result and discovered topics/types, event pills (`Beweging`, `Persoon`, `Dier`, `Voertuig`), duration presets (`15s / 30s / 60s / 120s`), extend toggle, and advanced `<details>` (`extend_tail_seconds`, `max_duration_seconds`, `cooldown_seconds`). Also add ONVIF status to `summarizeCameraSubline()` and `summarizeOnvifShort()`.
  - `app.js` + `styles.css`: add `detect-onvif-${id}` header icon and `.onvif-tag` badge on camera cards, handle `msg.type === "onvif"` in `ws.onmessage`, show `REC · beweging · Xs` when ONVIF drives recording, and include `onvifActive` in all `"triggers uit"` checks (`renderCameraCard`, `syncCameraTriggerUi`, `ws.onmessage`).
  - `recordings.js`: map `motion` (`Beweging`, kind `onvif`), `pet` (`Dier`, kind `ai`), and `vehicle` (`Voertuig`, kind `vision`) in `formatTriggerReason`.
  - Cache-busting & Service Worker: bump `styles.css?v=67` → `?v=68` across all 5 HTML pages (and `tests/delivery/test_api.py:704`), `app.js?v=72` → `?v=73`, `settings.js?v=45` → `?v=46`, `recordings.js?v=33` → `?v=34`, and `CACHE_NAME` in `sw.js` `ipcamera-shell-v5` → `ipcamera-shell-v6`.

---

## 3. Testing & Verification Strategy

- **Domain unit tests (`tests/domain/test_onvif_events.py`):** `OnvifConfig` defaults & validation, `classify_onvif_topic` for standard/Reolink/Foscam/Hikvision/Tapo topics, XML parsers for `GetSystemDateAndTime`, `GetServices`, `GetCapabilities`, `GetEventProperties`, `CreatePullPointSubscription`, `PullMessages`, `PropertyOperation="Initialized"` parsing, and explicit rejection of `<!DOCTYPE`, `<!ENTITY`, and > 512 KiB payloads.
- **Infrastructure client tests (`tests/infrastructure/test_onvif_client.py`):** mock `httpx.MockTransport` covering WS-UsernameToken Digest generation with clock-offset sync, HTTP `401` Digest fallback, `GetServices` → `GetCapabilities` fallback, full `probe()` (topics + subscribe + unsubscribe), `stream_events()` (`PullMessages` + `Renew` + `Unsubscribe` in `finally`), SSRF blocking, same-host pinning rejection, and 512 KiB streaming response cap.
- **Application monitor tests (`tests/application/test_onvif_monitor.py`):** fake `Clock` + fake `OnvifEventSource` + fake `ClipRecorder`/`ClipRepository`/`Notifier` covering `Initialized` suppression, event-type filtering, start/extend/max-cap, exact stop via 1s watcher without waiting for next pull batch, cooldown suppression, shared recording holder behavior, notification gating by `camera.notifications_enabled`, and exponential reconnect backoff.
- **Delivery API tests (`tests/delivery/test_api.py`):** `PATCH /api/cameras/{id}/onvif`, `POST /api/setup/cameras/{id}/onvif/test`, `CameraOut`/`SetupCameraOut` serialization, `toggle_camera_triggers` sync, and updated `styles.css?v=68` assertion.
- **Full automated check:** `make check` (`ruff`, `mypy`, `pytest`, `node --check`, `node --test`).
- **Live hardware checks left for Erik on Raspberry Pi 5:** enabling ONVIF on cameras, running `"Test ONVIF"` from `/settings` on LAN/Tailscale, verifying live `motion`/`person`/`pet`/`vehicle` recordings include pre-roll footage and trigger notifications cleanly without excessive CPU or subscription leaks.
