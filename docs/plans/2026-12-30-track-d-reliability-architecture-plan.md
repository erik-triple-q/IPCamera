# Track D — Reliability, Architecture & Camera-Offline Notifications Implementation Plan

> **For agentic workers:** Execute this plan **inline** in the active T3 Code session (per `~/.gemini/GEMINI.md` — no background subagents). Steps use checkbox (`- [ ]`) syntax for tracking. **Do NOT run `git commit` or `git push`** unless Erik explicitly asks later.

**Goal:** Add passive-first camera-offline and recovery notifications, harden shutdown/task reliability and `/health`, split `src/ipcamera/delivery/app.py` into `AppContext` plus 5 focused `APIRouter` modules, and surface live camera health across `/settings`, `/info`, and `/`.

**Architecture:** Implement a pure domain state machine (`CameraHealthTracker`) driven by `CameraHealthMonitorService` (checking `/dev/shm` pre-roll freshness first and falling back to `go2rtc.fetch_snapshot`), track background notification tasks with `BackgroundTaskGroup`, reverse `lifespan` shutdown order with longer graceful drain timeouts, and decompose `app.py` around a typed `AppContext` dataclass while preserving all module-level test monkeypatch seams.

**Tech Stack:** Python 3.14 (`uv`), FastAPI, Pydantic v2, SQLite3, `httpx`, `websockets`, Vanilla ES2022 JS (zero build), CSS3, Service Worker, `pytest`, `ruff`, `mypy`, Node.js 22 (`node --check`, `node --test`).

**Design Spec:** [`docs/plans/2026-12-30-track-d-reliability-architecture-design.md`](2026-12-30-track-d-reliability-architecture-design.md)

---

## Important Codebase Pitfalls (Read Before Editing)

1. **Module-level test monkeypatches in `tests/delivery/test_api.py` and `tests/delivery/test_security.py`:** Tests patch `app_module.probe_rtsp_stream`, `app_module._MAX_STREAM_WS_CLIENTS`, `app_module.Go2RtcClient`, `app_module.httpx.AsyncClient`, and `app_module.websockets.connect`. `src/ipcamera/delivery/app.py` MUST keep those exact module-level names and wire `probe_rtsp` / `max_stream_ws_clients` via lambdas on `AppContext` (and `streams.py` must import `app as app_module` for `httpx.AsyncClient` and `websockets.connect`).
2. **Existing `/health` assertion (`tests/delivery/test_api.py:66`):** Asserts `health.json() == {"status": "ok", "cameras": 1}`. Update intentionally to match the expanded payload (`status`, `db_ok`, `cameras`, `online_cameras`, `offline_cameras`) and document the contract change.
3. **Existing CSS version assertion (`tests/delivery/test_api.py:676`):** Asserts `"/static/styles.css?v=65" in html` for all 5 HTML pages. Update to `?v=66` alongside all 5 HTML files and `sw.js` (`ipcamera-shell-v4`).
4. **Duplicate assignment in `src/ipcamera/application/vision_monitor.py:224-231`:** `max_remaining` is computed twice identically; remove the duplicate block in Task 2.
5. **Concurrent pre-roll pruning in `FfmpegClipRecorder.is_buffer_fresh()`:** Buffer segments in `/dev/shm` can be deleted between `list_segments()` and `stat()`. Always guard `stat()` with `try ... except OSError: return False`, and use `self._clock.now().timestamp()` for deterministic `FakeClock` testing.
6. **Camera lifecycle wiring in `src/ipcamera/delivery/routers/setup.py`:** Keep `ctx.health_monitor` synchronized on camera create (`start_camera`), full update (`restart_camera` or `update_camera`), and quick patch (`restart_camera` when `enabled` toggles, else `update_camera`). Disabled cameras must drop out of health tracking inside `stop_camera()`.
7. **`lifespan` shutdown order:** Set `ctx.app_loop = None` **before** calling `health_monitor.stop_all()`, `vision_monitor.stop_all()`, and `monitor.stop_all()` so clips finalized during shutdown cannot schedule new `disk-space-check` or `compat-warm` tasks, and close `clip_transcoder` and `go2rtc` **after** all monitors stop.
8. **Backward-compatible `NotificationSettings`:** `notify_on_camera_offline: bool = True` and `camera_offline_grace_seconds: int = Field(default=90, ge=30, le=600)` must carry defaults so existing SQLite JSON rows and existing test constructors keep working unchanged.

---

## File Map

| File | Action | Responsibility |
| --- | --- | --- |
| `src/ipcamera/domain/health.py` | Create | Pure `CameraHealthStatus`, `CameraHealthTransition`, `CameraHealthSnapshot`, `CameraHealthTracker`. |
| `src/ipcamera/domain/models.py` | Modify | Add `notify_on_camera_offline`, `camera_offline_grace_seconds` to `NotificationSettings` and `cooldown_key` to `NotificationEvent`. |
| `src/ipcamera/application/task_utils.py` | Create | Shared `BackgroundTaskGroup` for strong-ref task tracking, exception logging, and clean cancellation. |
| `src/ipcamera/application/ports.py` | Modify | Add `BufferLivenessSource` protocol. |
| `src/ipcamera/application/health_monitor.py` | Create | `CameraHealthEvent` and `CameraHealthMonitorService` (passive-first + snapshot fallback). |
| `src/ipcamera/application/monitor.py` | Modify | Track notification tasks with `BackgroundTaskGroup`. |
| `src/ipcamera/application/vision_monitor.py` | Modify | Track notification tasks with `BackgroundTaskGroup`; remove duplicate `max_remaining`. |
| `src/ipcamera/infrastructure/notifier.py` | Modify | Add `camera_offline`/`camera_recovered` labels, ntfy tags, `/info` link label, and `cooldown_key` support. |
| `src/ipcamera/infrastructure/ffmpeg_recorder.py` | Modify | Add `is_buffer_fresh(camera_id, max_age_seconds=30.0)`. |
| `src/ipcamera/infrastructure/sqlite_repo.py` | Modify | Add `ping() -> bool`. |
| `src/ipcamera/delivery/schemas.py` | Modify | Extend `CameraOut`, `NotificationSettingsOut`, `NotificationSettingsUpdateIn`. |
| `src/ipcamera/delivery/broadcaster.py` | Modify | Add `publish_camera_health()`. |
| `src/ipcamera/delivery/context.py` | Create | Typed `AppContext` dataclass and shared helpers. |
| `src/ipcamera/delivery/routers/__init__.py` | Create | Package marker for router factories. |
| `src/ipcamera/delivery/routers/pages_auth.py` | Create | Pages, auth, PWA routes, and SQLite-aware `/health`. |
| `src/ipcamera/delivery/routers/setup.py` | Create | `/api/info`, `/api/storage`, and `/api/setup/*` routes. |
| `src/ipcamera/delivery/routers/cameras.py` | Create | `/api/cameras*` routes with initial health status. |
| `src/ipcamera/delivery/routers/clips.py` | Create | `/api/clips*` routes and `_await_or_disconnect`. |
| `src/ipcamera/delivery/routers/streams.py` | Create | `/api/webrtc/*`, `/api/stream/*`, `/api/hls/*`, `/ws/*` routes. |
| `src/ipcamera/delivery/app.py` | Modify | Slim composition root, fixed `lifespan` shutdown order, `disk_check_task` done-callback, preserved test seams. |
| `deploy/entrypoint.sh` | Modify | Bump `--timeout-graceful-shutdown 2` → `10`. |
| `deploy/docker-compose.yml` | Modify | Add `stop_grace_period: 15s`. |
| `src/ipcamera/delivery/static/settings.html` | Modify | Add offline-alert checkbox and grace-period preset pills; bump `?v=` tags. |
| `src/ipcamera/delivery/static/settings.js` | Modify | Load/save/autosave `notify_on_camera_offline` and `camera_offline_grace_seconds`. |
| `src/ipcamera/delivery/static/info.js` | Modify | Render health badge and `Onbereikbaar sinds` metadata. |
| `src/ipcamera/delivery/static/app.js` | Modify | Track `serverHealthMap`, handle WS `camera_health`, merge into `renderDashboardAlerts()`. |
| `src/ipcamera/delivery/static/styles.css` | Modify | Add `.info-cam-badges` and `.state-badge.offline-cam`. |
| `src/ipcamera/delivery/static/sw.js` | Modify | Bump `CACHE_NAME` to `"ipcamera-shell-v4"`. |
| `src/ipcamera/delivery/static/{index,recordings,info,login}.html` | Modify | Bump `styles.css?v=66`, `app.js?v=71`, `info.js?v=7`. |
| `docs/ROADMAP.md` | Modify | Mark `Camera Offline Notification` as `[x]`. |
| `tests/domain/test_health.py` | Create | Unit tests for `CameraHealthTracker`. |
| `tests/application/test_task_utils.py` | Create | Unit tests for `BackgroundTaskGroup`. |
| `tests/application/test_health_monitor.py` | Create | Unit tests for `CameraHealthMonitorService`. |
| `tests/infrastructure/test_notifier.py` | Modify | Tests for health labels, tags, links, and `cooldown_key`. |
| `tests/infrastructure/test_preroll.py` | Modify | Tests for `is_buffer_fresh()`. |
| `tests/infrastructure/test_storage_and_go2rtc.py` | Modify | Tests for `SqliteStorage.ping()`. |
| `tests/delivery/test_broadcaster.py` | Modify | Test for `publish_camera_health()`. |
| `tests/delivery/test_api.py` | Modify | Tests for `/health` (`ok`/`degraded`/`503`), notification fields, camera/info health fields, shutdown order, and `?v=66`. |

---

### Task 1: Pure Domain Health State Machine & Notification Model Fields

**Files:**
- Create: `src/ipcamera/domain/health.py`
- Modify: `src/ipcamera/domain/models.py`
- Test: `tests/domain/test_health.py`

- [ ] **Step 1: Write the failing domain tests**

Create `tests/domain/test_health.py`:

```python
"""Unit tests for pure camera health tracking state machine."""

from datetime import UTC, datetime, timedelta

from ipcamera.domain.health import (
    CameraHealthStatus,
    CameraHealthTracker,
    CameraHealthTransition,
)


def _utc(seconds: int) -> datetime:
    return datetime(2026, 12, 30, 10, 0, 0, tzinfo=UTC) + timedelta(seconds=seconds)


def test_startup_grace_suppresses_initial_offline_transition() -> None:
    tracker = CameraHealthTracker(startup_grace_seconds=60.0)
    tracker.register("cam1", _utc(0))

    r1 = tracker.record("cam1", healthy=False, now=_utc(10), offline_grace_seconds=90.0)
    assert r1.transition == CameraHealthTransition.NONE
    assert r1.snapshot.status == CameraHealthStatus.CHECKING

    r2 = tracker.record("cam1", healthy=False, now=_utc(59), offline_grace_seconds=90.0)
    assert r2.transition == CameraHealthTransition.NONE
    assert r2.snapshot.status == CameraHealthStatus.CHECKING

    r3 = tracker.record("cam1", healthy=False, now=_utc(150), offline_grace_seconds=90.0)
    assert r3.transition == CameraHealthTransition.WENT_OFFLINE
    assert r3.snapshot.status == CameraHealthStatus.OFFLINE
    assert r3.snapshot.offline_since == _utc(10)


def test_online_camera_requires_full_grace_before_offline() -> None:
    tracker = CameraHealthTracker(startup_grace_seconds=60.0, recovery_checks=2)
    tracker.register("cam1", _utc(0))

    r0 = tracker.record("cam1", healthy=True, now=_utc(5), offline_grace_seconds=90.0)
    assert r0.transition == CameraHealthTransition.NONE
    assert r0.snapshot.status == CameraHealthStatus.ONLINE
    assert r0.snapshot.last_seen_at == _utc(5)

    assert tracker.record("cam1", healthy=False, now=_utc(30), offline_grace_seconds=90.0).transition == CameraHealthTransition.NONE
    assert tracker.record("cam1", healthy=False, now=_utc(90), offline_grace_seconds=90.0).transition == CameraHealthTransition.NONE

    went_off = tracker.record("cam1", healthy=False, now=_utc(120), offline_grace_seconds=90.0)
    assert went_off.transition == CameraHealthTransition.WENT_OFFLINE
    assert went_off.snapshot.status == CameraHealthStatus.OFFLINE
    assert went_off.snapshot.offline_since == _utc(30)


def test_flapping_resets_failure_and_recovery_hysteresis() -> None:
    tracker = CameraHealthTracker(startup_grace_seconds=0.0, recovery_checks=2)
    tracker.register("cam1", _utc(0))
    tracker.record("cam1", healthy=True, now=_utc(0), offline_grace_seconds=60.0)

    tracker.record("cam1", healthy=False, now=_utc(10), offline_grace_seconds=60.0)
    # Single healthy check resets pending failure window.
    tracker.record("cam1", healthy=True, now=_utc(40), offline_grace_seconds=60.0)
    assert tracker.record("cam1", healthy=False, now=_utc(80), offline_grace_seconds=60.0).transition == CameraHealthTransition.NONE

    off = tracker.record("cam1", healthy=False, now=_utc(140), offline_grace_seconds=60.0)
    assert off.transition == CameraHealthTransition.WENT_OFFLINE

    # One healthy check is not enough to recover; a subsequent failure resets the streak.
    rec1 = tracker.record("cam1", healthy=True, now=_utc(170), offline_grace_seconds=60.0)
    assert rec1.transition == CameraHealthTransition.NONE
    assert rec1.snapshot.status == CameraHealthStatus.OFFLINE
    tracker.record("cam1", healthy=False, now=_utc(200), offline_grace_seconds=60.0)
    assert tracker.record("cam1", healthy=True, now=_utc(230), offline_grace_seconds=60.0).transition == CameraHealthTransition.NONE

    rec2 = tracker.record("cam1", healthy=True, now=_utc(260), offline_grace_seconds=60.0)
    assert rec2.transition == CameraHealthTransition.RECOVERED
    assert rec2.snapshot.status == CameraHealthStatus.ONLINE
    assert rec2.snapshot.offline_since is None


def test_remove_and_counts_and_live_grace_change() -> None:
    tracker = CameraHealthTracker(startup_grace_seconds=0.0)
    tracker.register("cam1", _utc(0))
    tracker.register("cam2", _utc(0))
    tracker.record("cam1", healthy=True, now=_utc(5), offline_grace_seconds=90.0)
    tracker.record("cam2", healthy=False, now=_utc(5), offline_grace_seconds=90.0)
    assert tracker.counts(["cam1", "cam2"]) == (1, 0)

    # Lowering grace from 90s to 30s triggers offline transition on next failure.
    r = tracker.record("cam2", healthy=False, now=_utc(40), offline_grace_seconds=30.0)
    assert r.transition == CameraHealthTransition.WENT_OFFLINE
    assert tracker.counts(["cam1", "cam2"]) == (1, 1)

    tracker.remove("cam2")
    assert tracker.snapshot("cam2").status == CameraHealthStatus.CHECKING
    assert tracker.counts(["cam1"]) == (1, 0)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/domain/test_health.py -v`  
Expected: FAIL with `ModuleNotFoundError: No module named 'ipcamera.domain.health'`.

- [ ] **Step 3: Create `src/ipcamera/domain/health.py` and extend `src/ipcamera/domain/models.py`**

Create `src/ipcamera/domain/health.py`:

```python
"""Pure domain state machine for camera reachability and hysteresis tracking."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class CameraHealthStatus(StrEnum):
    """Reported reachability state for an enabled camera."""

    CHECKING = "checking"
    ONLINE = "online"
    OFFLINE = "offline"


class CameraHealthTransition(StrEnum):
    """Alert-worthy state change emitted after evaluating a health probe."""

    NONE = "none"
    WENT_OFFLINE = "went_offline"
    RECOVERED = "recovered"


@dataclass(frozen=True, slots=True)
class CameraHealthSnapshot:
    """Immutable view of a camera's current reachability state."""

    camera_id: str
    status: CameraHealthStatus
    offline_since: datetime | None = None
    last_seen_at: datetime | None = None
    checked_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class CameraHealthUpdate:
    """Outcome of recording a single camera health check."""

    snapshot: CameraHealthSnapshot
    transition: CameraHealthTransition
    status_changed: bool


@dataclass(slots=True)
class _CameraHealthState:
    registered_at: datetime
    status: CameraHealthStatus = CameraHealthStatus.CHECKING
    first_failure_at: datetime | None = None
    offline_since: datetime | None = None
    last_seen_at: datetime | None = None
    checked_at: datetime | None = None
    recovery_streak: int = 0


class CameraHealthTracker:
    """Tracks per-camera reachability with startup grace and double hysteresis."""

    def __init__(
        self,
        *,
        startup_grace_seconds: float = 60.0,
        recovery_checks: int = 2,
    ) -> None:
        self._startup_grace_seconds = max(0.0, startup_grace_seconds)
        self._recovery_checks = max(1, recovery_checks)
        self._states: dict[str, _CameraHealthState] = {}

    def register(self, camera_id: str, now: datetime) -> None:
        """Ensure tracking state exists for ``camera_id`` without resetting history."""
        if camera_id not in self._states:
            self._states[camera_id] = _CameraHealthState(registered_at=now)

    def remove(self, camera_id: str) -> None:
        """Drop tracking state for a disabled or deleted camera."""
        self._states.pop(camera_id, None)

    def snapshot(self, camera_id: str) -> CameraHealthSnapshot:
        """Return the latest known snapshot, defaulting to ``checking`` if unknown."""
        state = self._states.get(camera_id)
        if state is None:
            return CameraHealthSnapshot(
                camera_id=camera_id,
                status=CameraHealthStatus.CHECKING,
            )
        return CameraHealthSnapshot(
            camera_id=camera_id,
            status=state.status,
            offline_since=state.offline_since,
            last_seen_at=state.last_seen_at,
            checked_at=state.checked_at,
        )

    def counts(self, camera_ids: list[str]) -> tuple[int, int]:
        """Return ``(online_count, offline_count)`` for the given enabled camera IDs."""
        online = 0
        offline = 0
        for camera_id in camera_ids:
            status = self.snapshot(camera_id).status
            if status == CameraHealthStatus.ONLINE:
                online += 1
            elif status == CameraHealthStatus.OFFLINE:
                offline += 1
        return online, offline

    def record(
        self,
        camera_id: str,
        *,
        healthy: bool,
        now: datetime,
        offline_grace_seconds: float,
    ) -> CameraHealthUpdate:
        """Apply one probe result and report any status change or alert transition."""
        state = self._states.setdefault(camera_id, _CameraHealthState(registered_at=now))
        prev_status = state.status
        state.checked_at = now
        transition = CameraHealthTransition.NONE

        if healthy:
            state.last_seen_at = now
            state.first_failure_at = None
            if state.status == CameraHealthStatus.CHECKING:
                state.status = CameraHealthStatus.ONLINE
                state.offline_since = None
                state.recovery_streak = 0
            elif state.status == CameraHealthStatus.OFFLINE:
                state.recovery_streak += 1
                if state.recovery_streak >= self._recovery_checks:
                    state.status = CameraHealthStatus.ONLINE
                    state.offline_since = None
                    state.recovery_streak = 0
                    transition = CameraHealthTransition.RECOVERED
            else:
                state.recovery_streak = 0
        else:
            state.recovery_streak = 0
            if state.first_failure_at is None:
                state.first_failure_at = now
            in_startup_grace = (
                state.last_seen_at is None
                and (now - state.registered_at).total_seconds() < self._startup_grace_seconds
            )
            failure_elapsed = (now - state.first_failure_at).total_seconds()
            if (
                not in_startup_grace
                and state.status != CameraHealthStatus.OFFLINE
                and failure_elapsed >= max(0.0, offline_grace_seconds)
            ):
                state.status = CameraHealthStatus.OFFLINE
                state.offline_since = state.first_failure_at
                transition = CameraHealthTransition.WENT_OFFLINE

        return CameraHealthUpdate(
            snapshot=self.snapshot(camera_id),
            transition=transition,
            status_changed=state.status != prev_status,
        )
```

In `src/ipcamera/domain/models.py`, extend `NotificationSettings` and `NotificationEvent`:

```python
class NotificationSettings(BaseModel):
    """Global notification delivery configuration across push, email, and webhooks."""

    model_config = ConfigDict(frozen=True)

    enabled: bool = False
    public_base_url: str = ""
    cooldown_seconds: float = Field(default=60.0, ge=0.0, le=3600.0)
    include_snapshot: bool = True
    notify_on_camera_offline: bool = True
    camera_offline_grace_seconds: int = Field(default=90, ge=30, le=600)
    ntfy_enabled: bool = False
    ntfy_url: str = "https://ntfy.sh"
    ntfy_topic: str = ""
    ntfy_token: str = ""
    telegram_enabled: bool = False
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    email_enabled: bool = False
    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_to: str = ""
    smtp_use_tls: bool = True
    webhook_enabled: bool = False
    webhook_url: str = ""
    webhook_secret: str = ""


@dataclass(frozen=True, slots=True)
class NotificationEvent:
    """Trigger or system notification payload dispatched to configured channels."""

    camera_id: str
    camera_name: str
    reason: str
    timestamp: datetime
    snapshot_jpeg: bytes | None = None
    include_snapshot: bool = True
    link_path: str | None = None
    cooldown_key: str | None = None
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/domain/test_health.py -v`  
Expected: `4 passed`.

---

### Task 2: `BackgroundTaskGroup`, `BufferLivenessSource`, Notifier Health Support, `is_buffer_fresh()`, `SqliteStorage.ping()` & Monitor Tracking

**Files:**
- Create: `src/ipcamera/application/task_utils.py`
- Modify: `src/ipcamera/application/ports.py`
- Modify: `src/ipcamera/application/monitor.py`
- Modify: `src/ipcamera/application/vision_monitor.py`
- Modify: `src/ipcamera/infrastructure/notifier.py`
- Modify: `src/ipcamera/infrastructure/ffmpeg_recorder.py`
- Modify: `src/ipcamera/infrastructure/sqlite_repo.py`
- Test: `tests/application/test_task_utils.py`, `tests/infrastructure/test_notifier.py`, `tests/infrastructure/test_preroll.py`, `tests/infrastructure/test_storage_and_go2rtc.py`

- [ ] **Step 1: Write failing tests for task utils, notifier, buffer liveness, and SQLite ping**

Create `tests/application/test_task_utils.py`:

```python
"""Unit tests for BackgroundTaskGroup lifecycle and exception logging."""

import asyncio
import logging

from pytest import LogCaptureFixture

from ipcamera.application.task_utils import BackgroundTaskGroup


async def test_background_task_group_logs_failure_and_prunes(
    caplog: LogCaptureFixture,
) -> None:
    group = BackgroundTaskGroup()

    async def _boom() -> None:
        raise RuntimeError("notify exploded")

    with caplog.at_level(logging.ERROR):
        task = group.spawn(_boom(), name="notify-cam1")
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.sleep(0)

    assert len(group._tasks) == 0
    assert "notify-cam1" in caplog.text
    assert "notify exploded" in caplog.text


async def test_background_task_group_cancel_all_cancels_pending() -> None:
    group = BackgroundTaskGroup()
    cancelled = False

    async def _wait() -> None:
        nonlocal cancelled
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled = True
            raise

    group.spawn(_wait(), name="pending-task")
    await asyncio.sleep(0)
    await group.cancel_all()

    assert cancelled is True
    assert len(group._tasks) == 0
```

Append to `tests/infrastructure/test_notifier.py`:

```python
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
        NotificationEvent(camera_id="cam_front", camera_name="Voordeur", reason="person", timestamp=t0)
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
```

Append to `tests/infrastructure/test_preroll.py`:

```python
async def test_is_buffer_fresh_checks_process_and_segment_age(tmp_path: Path) -> None:
    import os

    class _FixedClock:
        def __init__(self, ts: datetime) -> None:
            self._ts = ts

        def now(self) -> datetime:
            return self._ts

    base = datetime(2026, 12, 30, 10, 0, 0, tzinfo=UTC)
    clock = _FixedClock(base)
    rec = FfmpegClipRecorder(
        recordings_dir=tmp_path / "recordings",
        clock=clock,
        preroll_dir=tmp_path / "preroll",
    )
    assert rec.is_buffer_fresh("cam1", max_age_seconds=30.0) is False

    buf_dir = tmp_path / "preroll" / "cam1"
    buf_dir.mkdir(parents=True)
    seg = buf_dir / "seg_00000001.mkv"
    seg.write_bytes(b"data")
    os.utime(seg, (base.timestamp() - 5.0, base.timestamp() - 5.0))

    live_proc = await asyncio.create_subprocess_exec("sleep", "5")
    try:
        rec._buffers["cam1"] = _PreRollBuffer(
            camera_id="cam1",
            pre_roll_seconds=5.0,
            buffer_dir=buf_dir,
            process=live_proc,
        )
        assert rec.is_buffer_fresh("cam1", max_age_seconds=30.0) is True

        os.utime(seg, (base.timestamp() - 45.0, base.timestamp() - 45.0))
        assert rec.is_buffer_fresh("cam1", max_age_seconds=30.0) is False

        seg.write_bytes(b"")
        os.utime(seg, (base.timestamp() - 2.0, base.timestamp() - 2.0))
        assert rec.is_buffer_fresh("cam1", max_age_seconds=30.0) is False
    finally:
        live_proc.terminate()
        await live_proc.wait()

    assert rec.is_buffer_fresh("cam1", max_age_seconds=30.0) is False
```

Append to `tests/infrastructure/test_storage_and_go2rtc.py`:

```python
def test_sqlite_storage_ping_returns_true_and_false_on_error(tmp_path: Path) -> None:
    import sqlite3

    store = SqliteStorage(tmp_path / "ping.db")
    assert store.ping() is True

    def _boom() -> sqlite3.Connection:
        raise sqlite3.OperationalError("disk unavailable")

    store._connect = _boom  # type: ignore[method-assign]
    assert store.ping() is False
```

- [ ] **Step 2: Run the new tests to verify they fail**

Run: `uv run pytest tests/application/test_task_utils.py tests/infrastructure/test_notifier.py::test_notifier_uses_separate_cooldown_keys_and_health_labels tests/infrastructure/test_preroll.py::test_is_buffer_fresh_checks_process_and_segment_age tests/infrastructure/test_storage_and_go2rtc.py::test_sqlite_storage_ping_returns_true_and_false_on_error -v`  
Expected: FAIL (missing `task_utils`, `cooldown_key`, `is_buffer_fresh`, and `ping`).

- [ ] **Step 3: Implement `task_utils.py`, `ports.py`, `notifier.py`, `ffmpeg_recorder.py`, `sqlite_repo.py`, `monitor.py`, and `vision_monitor.py`**

Create `src/ipcamera/application/task_utils.py`:

```python
"""Tracked asyncio background task helper with failure logging and clean shutdown."""

import asyncio
import logging
from collections.abc import Coroutine

logger = logging.getLogger(__name__)


class BackgroundTaskGroup:
    """Retains strong references to fire-and-forget tasks and logs failures."""

    def __init__(self) -> None:
        self._tasks: set[asyncio.Task[object]] = set()

    def spawn(
        self,
        coro: Coroutine[object, object, object],
        *,
        name: str | None = None,
    ) -> asyncio.Task[object]:
        """Schedule ``coro``, retain it until completion, and log unhandled errors."""
        task: asyncio.Task[object] = asyncio.create_task(coro, name=name)
        self._tasks.add(task)
        task.add_done_callback(self._on_done)
        return task

    def _on_done(self, task: asyncio.Task[object]) -> None:
        self._tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error(
                "Background task %s failed",
                task.get_name(),
                exc_info=(type(exc), exc, exc.__traceback__),
            )

    async def cancel_all(self) -> None:
        """Cancel and await all still-running tracked tasks."""
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
```

Add `BufferLivenessSource` to `src/ipcamera/application/ports.py`:

```python
class BufferLivenessSource(Protocol):
    """Reports whether a camera's rolling pre-roll buffer is actively receiving video."""

    def is_buffer_fresh(self, camera_id: str, max_age_seconds: float = 30.0) -> bool:
        """Return True when the pre-roll process is alive and its latest segment is recent."""
        ...
```

Update `src/ipcamera/infrastructure/notifier.py`:
- Add to `_REASON_LABELS`:
  ```python
  "camera_offline": "Camera onbereikbaar",
  "camera_recovered": "Camera weer online",
  ```
- Add helper `_link_label(event: NotificationEvent) -> str`:
  ```python
  def _link_label(event: NotificationEvent) -> str:
      if event.link_path == "/info":
          return "Open systeeminfo"
      if event.link_path:
          return "Open instellingen"
      return "Open camera"
  ```
- Add helper `_ntfy_tags(event: NotificationEvent) -> str`:
  ```python
  def _ntfy_tags(event: NotificationEvent) -> str:
      if event.reason == "camera_offline":
          return "warning,camera"
      if event.reason == "camera_recovered":
          return "white_check_mark,camera"
      return "camera,bell"
  ```
- Use `_link_label(event)` inside `format_notification_text`, `_send_ntfy`, and `_send_telegram`, and `_ntfy_tags(event)` for `headers["X-Tags"]`.
- In `NotificationDispatcher.notify()`:
  ```python
  cooldown_key = event.cooldown_key or event.camera_id
  last_at = self._last_sent.get(cooldown_key)
  if last_at is not None:
      elapsed = (event.timestamp - last_at).total_seconds()
      if elapsed < settings.cooldown_seconds:
          return
  self._last_sent[cooldown_key] = event.timestamp
  ```
- Forward `cooldown_key=event.cooldown_key` when constructing `enriched = NotificationEvent(...)`.

Add `is_buffer_fresh()` to `src/ipcamera/infrastructure/ffmpeg_recorder.py` right after `buffered_camera_ids`:

```python
    def is_buffer_fresh(self, camera_id: str, max_age_seconds: float = 30.0) -> bool:
        """Return True when the pre-roll process is alive and its newest segment is recent."""
        buf = self._buffers.get(camera_id)
        if buf is None or buf.process.returncode is not None:
            return False
        try:
            segments = list_segments(buf.buffer_dir)
            if not segments:
                return False
            _, newest = segments[-1]
            st = newest.stat()
        except OSError:
            return False
        if st.st_size <= 0:
            return False
        age_seconds = self._clock.now().timestamp() - st.st_mtime
        return age_seconds <= max_age_seconds
```

Add `ping()` to `src/ipcamera/infrastructure/sqlite_repo.py` right after `_connect`:

```python
    def ping(self) -> bool:
        """Return True when SQLite responds to a lightweight read probe."""
        try:
            with self._connect() as conn:
                conn.execute("SELECT 1").fetchone()
            return True
        except sqlite3.Error:
            return False
```

Update `src/ipcamera/application/monitor.py`:
- Import `BackgroundTaskGroup` from `ipcamera.application.task_utils`.
- Initialize `self._bg_tasks = BackgroundTaskGroup()` in `__init__`.
- In `stop_all()`: `await self._bg_tasks.cancel_all()` after awaiting monitor tasks.
- Replace `asyncio.create_task(self._notifier.notify(...))` with:
  ```python
  self._bg_tasks.spawn(
      self._notifier.notify(
          NotificationEvent(
              camera_id=camera_id,
              camera_name=cam.name if cam is not None else camera_id,
              reason=trigger_reason,
              timestamp=now,
          )
      ),
      name=f"notify-audio-{camera_id}",
  )
  ```

Update `src/ipcamera/application/vision_monitor.py`:
- Import `BackgroundTaskGroup` from `ipcamera.application.task_utils`.
- Initialize `self._bg_tasks = BackgroundTaskGroup()` in `__init__`.
- In `stop_all()`: `await self._bg_tasks.cancel_all()` after finalizing recordings.
- Remove the duplicate `max_remaining = (...)` block (lines 224–231).
- Replace `asyncio.create_task(self._notifier.notify(...))` with:
  ```python
  self._bg_tasks.spawn(
      self._notifier.notify(
          NotificationEvent(
              camera_id=camera.id,
              camera_name=camera.name,
              reason=reason,
              timestamp=now,
          )
      ),
      name=f"notify-vision-{camera.id}",
  )
  ```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/application/test_task_utils.py tests/application/test_monitor.py tests/application/test_vision_monitor.py tests/infrastructure/test_notifier.py tests/infrastructure/test_preroll.py tests/infrastructure/test_storage_and_go2rtc.py -v`  
Expected: All pass.

---

### Task 3: Passive-First `CameraHealthMonitorService`

**Files:**
- Create: `src/ipcamera/application/health_monitor.py`
- Test: `tests/application/test_health_monitor.py`

- [ ] **Step 1: Write the failing unit tests**

Create `tests/application/test_health_monitor.py`:

```python
"""Unit tests for passive-first CameraHealthMonitorService."""

import asyncio
from datetime import UTC, datetime, timedelta

from ipcamera.application.health_monitor import (
    CameraHealthEvent,
    CameraHealthMonitorService,
)
from ipcamera.domain.health import CameraHealthStatus
from ipcamera.domain.models import Camera, NotificationEvent, NotificationSettings


class _FakeClock:
    def __init__(self, start: datetime) -> None:
        self.current = start

    def now(self) -> datetime:
        return self.current

    def advance(self, seconds: float) -> None:
        self.current += timedelta(seconds=seconds)


class _FakeBufferLiveness:
    def __init__(self, fresh: bool = False) -> None:
        self.fresh = fresh
        self.calls: list[str] = []

    def is_buffer_fresh(self, camera_id: str, max_age_seconds: float = 30.0) -> bool:
        self.calls.append(camera_id)
        return self.fresh


class _FakeSnapshotSource:
    def __init__(self, jpeg: bytes | None = None) -> None:
        self.jpeg = jpeg
        self.calls: list[str] = []

    async def fetch_snapshot(self, stream_name: str) -> bytes | None:
        self.calls.append(stream_name)
        return self.jpeg


class _FakeNotifier:
    def __init__(self) -> None:
        self.events: list[NotificationEvent] = []

    async def notify(self, event: NotificationEvent) -> None:
        self.events.append(event)


def _camera(*, sub_url: str | None = "rtsp://192.0.2.10/sub", notifications_enabled: bool = True) -> Camera:
    return Camera(
        id="cam1",
        name="Voordeur",
        vendor="generic",
        model="Dome",
        rtsp_url="rtsp://192.0.2.10/main",
        sub_rtsp_url=sub_url,
        enabled=True,
        notifications_enabled=notifications_enabled,
    )


async def test_passive_buffer_fresh_skips_snapshot_fallback() -> None:
    clock = _FakeClock(datetime(2026, 12, 30, 10, 0, 0, tzinfo=UTC))
    liveness = _FakeBufferLiveness(fresh=True)
    snapshots = _FakeSnapshotSource(jpeg=None)
    events: list[CameraHealthEvent] = []
    svc = CameraHealthMonitorService(
        clock=clock,
        buffer_liveness=liveness,
        snapshot_source=snapshots,
        load_notification_settings=lambda: NotificationSettings(enabled=True),
        on_status=events.append,
    )
    cam = _camera()
    svc.update_camera(cam)

    await svc.check_camera(cam)
    assert liveness.calls == ["cam1"]
    assert snapshots.calls == []
    assert len(events) == 1
    assert events[0].status == CameraHealthStatus.ONLINE

    # Second identical healthy check emits no duplicate WebSocket event.
    clock.advance(30)
    await svc.check_camera(cam)
    assert len(events) == 1


async def test_offline_and_recovery_notifications_respect_settings_and_hysteresis() -> None:
    clock = _FakeClock(datetime(2026, 12, 30, 10, 0, 0, tzinfo=UTC))
    liveness = _FakeBufferLiveness(fresh=False)
    snapshots = _FakeSnapshotSource(jpeg=None)
    notifier = _FakeNotifier()
    events: list[CameraHealthEvent] = []
    settings = NotificationSettings(
        enabled=True,
        notify_on_camera_offline=True,
        camera_offline_grace_seconds=90,
    )
    svc = CameraHealthMonitorService(
        clock=clock,
        buffer_liveness=liveness,
        snapshot_source=snapshots,
        load_notification_settings=lambda: settings,
        notifier=notifier,
        on_status=events.append,
    )
    cam = _camera()
    svc.update_camera(cam)

    # First check establishes online baseline.
    liveness.fresh = True
    await svc.check_camera(cam)
    assert svc.snapshot("cam1").status == CameraHealthStatus.ONLINE

    # Failures fall back to substream snapshot and transition offline after 90s grace.
    liveness.fresh = False
    clock.advance(30)
    await svc.check_camera(cam)
    assert snapshots.calls == ["cam1_sub"]
    clock.advance(90)
    await svc.check_camera(cam)
    await asyncio.sleep(0)

    assert svc.snapshot("cam1").status == CameraHealthStatus.OFFLINE
    assert len(notifier.events) == 1
    off_ev = notifier.events[0]
    assert off_ev.reason == "camera_offline"
    assert off_ev.include_snapshot is False
    assert off_ev.link_path == "/info"
    assert off_ev.cooldown_key == "health:offline:cam1"

    # Two consecutive healthy snapshot checks trigger recovery.
    snapshots.jpeg = b"\xff\xd8jpeg"
    clock.advance(30)
    await svc.check_camera(cam)
    assert svc.snapshot("cam1").status == CameraHealthStatus.OFFLINE
    clock.advance(30)
    await svc.check_camera(cam)
    await asyncio.sleep(0)

    assert svc.snapshot("cam1").status == CameraHealthStatus.ONLINE
    assert len(notifier.events) == 2
    rec_ev = notifier.events[1]
    assert rec_ev.reason == "camera_recovered"
    assert rec_ev.include_snapshot is False
    assert rec_ev.link_path is None
    assert rec_ev.cooldown_key == "health:recovered:cam1"
    await svc.stop_all()


async def test_health_notifications_suppressed_when_disabled_and_removed_on_stop() -> None:
    clock = _FakeClock(datetime(2026, 12, 30, 10, 0, 0, tzinfo=UTC))
    liveness = _FakeBufferLiveness(fresh=False)
    snapshots = _FakeSnapshotSource(jpeg=None)
    notifier = _FakeNotifier()
    settings = NotificationSettings(
        enabled=True,
        notify_on_camera_offline=False,
        camera_offline_grace_seconds=30,
    )
    svc = CameraHealthMonitorService(
        clock=clock,
        buffer_liveness=liveness,
        snapshot_source=snapshots,
        load_notification_settings=lambda: settings,
        notifier=notifier,
    )
    cam = _camera()
    svc.update_camera(cam)
    await svc.check_camera(cam)
    clock.advance(120)
    await svc.check_camera(cam)
    await asyncio.sleep(0)
    assert svc.snapshot("cam1").status == CameraHealthStatus.OFFLINE
    assert notifier.events == []

    await svc.stop_camera("cam1")
    assert svc.snapshot("cam1").status == CameraHealthStatus.CHECKING
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/application/test_health_monitor.py -v`  
Expected: FAIL with `ModuleNotFoundError: No module named 'ipcamera.application.health_monitor'`.

- [ ] **Step 3: Create `src/ipcamera/application/health_monitor.py`**

```python
"""Passive-first camera reachability monitor with offline/recovery notifications."""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from ipcamera.application.ports import (
    BufferLivenessSource,
    Clock,
    Notifier,
    SnapshotSource,
)
from ipcamera.application.task_utils import BackgroundTaskGroup
from ipcamera.domain.health import (
    CameraHealthSnapshot,
    CameraHealthStatus,
    CameraHealthTracker,
    CameraHealthTransition,
)
from ipcamera.domain.models import Camera, NotificationEvent, NotificationSettings

logger = logging.getLogger(__name__)

POLL_INTERVAL_SECONDS = 30.0
BUFFER_FRESH_MAX_AGE_SECONDS = 30.0
STARTUP_GRACE_SECONDS = 60.0
RECOVERY_CHECKS = 2


@dataclass(frozen=True, slots=True)
class CameraHealthEvent:
    """Real-time camera reachability change published to UI subscribers."""

    camera_id: str
    status: CameraHealthStatus
    offline_since: datetime | None = None
    last_seen_at: datetime | None = None
    checked_at: datetime | None = None


class CameraHealthMonitorService:
    """Checks enabled cameras via pre-roll freshness first, then go2rtc snapshot fallback."""

    def __init__(
        self,
        clock: Clock,
        buffer_liveness: BufferLivenessSource,
        snapshot_source: SnapshotSource,
        load_notification_settings: Callable[[], NotificationSettings],
        *,
        on_status: Callable[[CameraHealthEvent], None] | None = None,
        notifier: Notifier | None = None,
        poll_interval_seconds: float = POLL_INTERVAL_SECONDS,
        buffer_max_age_seconds: float = BUFFER_FRESH_MAX_AGE_SECONDS,
        startup_grace_seconds: float = STARTUP_GRACE_SECONDS,
        recovery_checks: int = RECOVERY_CHECKS,
    ) -> None:
        self._clock = clock
        self._buffer_liveness = buffer_liveness
        self._snapshot_source = snapshot_source
        self._load_notification_settings = load_notification_settings
        self._on_status = on_status
        self._notifier = notifier
        self._poll_interval_seconds = poll_interval_seconds
        self._buffer_max_age_seconds = buffer_max_age_seconds
        self._tracker = CameraHealthTracker(
            startup_grace_seconds=startup_grace_seconds,
            recovery_checks=recovery_checks,
        )
        self._cameras: dict[str, Camera] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._bg_tasks = BackgroundTaskGroup()

    def start_camera(self, camera: Camera) -> None:
        """Start periodic health polling for an enabled camera."""
        self._cameras[camera.id] = camera
        if not camera.enabled or camera.id in self._tasks:
            return
        self._tracker.register(camera.id, self._clock.now())
        self._tasks[camera.id] = asyncio.create_task(
            self._run_camera_loop(camera.id),
            name=f"health-monitor-{camera.id}",
        )

    def update_camera(self, camera: Camera) -> None:
        """Update cached camera metadata without restarting polling."""
        self._cameras[camera.id] = camera
        if camera.enabled:
            self._tracker.register(camera.id, self._clock.now())

    async def stop_camera(self, camera_id: str) -> None:
        """Stop polling a camera and drop it from health tracking."""
        task = self._tasks.pop(camera_id, None)
        self._tracker.remove(camera_id)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def restart_camera(self, camera: Camera) -> None:
        """Restart health polling for a camera (or stop and forget it if disabled)."""
        await self.stop_camera(camera.id)
        self.start_camera(camera)

    async def stop_all(self) -> None:
        """Cancel all health polling tasks and pending notification dispatches."""
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        await self._bg_tasks.cancel_all()

    def snapshot(self, camera_id: str) -> CameraHealthSnapshot:
        """Return the latest tracked health snapshot for ``camera_id``."""
        return self._tracker.snapshot(camera_id)

    def counts(self, camera_ids: list[str]) -> tuple[int, int]:
        """Return ``(online_count, offline_count)`` for the given camera IDs."""
        return self._tracker.counts(camera_ids)

    async def check_camera(self, camera: Camera) -> CameraHealthSnapshot:
        """Run a single passive-first health probe for ``camera``."""
        healthy = self._buffer_liveness.is_buffer_fresh(
            camera.id,
            max_age_seconds=self._buffer_max_age_seconds,
        )
        if not healthy:
            stream_name = f"{camera.id}_sub" if camera.sub_rtsp_url else camera.id
            jpeg = await self._snapshot_source.fetch_snapshot(stream_name)
            healthy = bool(jpeg)

        now = self._clock.now()
        settings = self._load_notification_settings()
        update = self._tracker.record(
            camera.id,
            healthy=healthy,
            now=now,
            offline_grace_seconds=float(settings.camera_offline_grace_seconds),
        )
        if update.status_changed and self._on_status is not None:
            self._on_status(
                CameraHealthEvent(
                    camera_id=update.snapshot.camera_id,
                    status=update.snapshot.status,
                    offline_since=update.snapshot.offline_since,
                    last_seen_at=update.snapshot.last_seen_at,
                    checked_at=update.snapshot.checked_at,
                )
            )
        if (
            update.transition != CameraHealthTransition.NONE
            and self._notifier is not None
            and settings.enabled
            and settings.notify_on_camera_offline
            and camera.notifications_enabled
        ):
            is_offline = update.transition == CameraHealthTransition.WENT_OFFLINE
            reason = "camera_offline" if is_offline else "camera_recovered"
            cooldown_key = (
                f"health:offline:{camera.id}"
                if is_offline
                else f"health:recovered:{camera.id}"
            )
            logger.warning(
                "Camera %s health transition: %s",
                camera.id,
                reason,
            )
            self._bg_tasks.spawn(
                self._notifier.notify(
                    NotificationEvent(
                        camera_id=camera.id,
                        camera_name=camera.name,
                        reason=reason,
                        timestamp=now,
                        include_snapshot=False,
                        link_path="/info" if is_offline else None,
                        cooldown_key=cooldown_key,
                    )
                ),
                name=f"notify-health-{camera.id}",
            )
        return update.snapshot

    async def _run_camera_loop(self, camera_id: str) -> None:
        while True:
            camera = self._cameras.get(camera_id)
            if camera is None or not camera.enabled:
                return
            try:
                await self.check_camera(camera)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Health check failed for camera %s", camera_id)
            await asyncio.sleep(self._poll_interval_seconds)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/application/test_health_monitor.py -v`  
Expected: `3 passed`.

---

### Task 4: Delivery Schemas, Broadcaster, `AppContext`, 5 Routers, Fixed `lifespan` & Graceful Shutdown

**Files:**
- Modify: `src/ipcamera/delivery/schemas.py`
- Modify: `src/ipcamera/delivery/broadcaster.py`
- Create: `src/ipcamera/delivery/context.py`
- Create: `src/ipcamera/delivery/routers/__init__.py`
- Create: `src/ipcamera/delivery/routers/pages_auth.py`
- Create: `src/ipcamera/delivery/routers/setup.py`
- Create: `src/ipcamera/delivery/routers/cameras.py`
- Create: `src/ipcamera/delivery/routers/clips.py`
- Create: `src/ipcamera/delivery/routers/streams.py`
- Modify: `src/ipcamera/delivery/app.py`
- Modify: `deploy/entrypoint.sh`
- Modify: `deploy/docker-compose.yml`
- Test: `tests/delivery/test_broadcaster.py`, `tests/delivery/test_api.py`

- [ ] **Step 1: Add failing broadcaster test and API tests for health/notifications/shutdown**

Append to `tests/delivery/test_broadcaster.py`:

```python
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
```

- [ ] **Step 2: Run broadcaster test to verify it fails**

Run: `uv run pytest tests/delivery/test_broadcaster.py::test_broadcaster_publishes_camera_health_event -v`  
Expected: FAIL with `AttributeError: 'AudioStatusBroadcaster' object has no attribute 'publish_camera_health'`.

- [ ] **Step 3: Update `schemas.py` and `broadcaster.py`**

In `src/ipcamera/delivery/schemas.py`:
- Import `datetime` from `datetime`.
- Extend `CameraOut`:
  ```python
  class CameraOut(BaseModel):
      """Public camera representation for the web UI."""

      model_config = ConfigDict(frozen=True)

      id: str
      name: str
      title: str = ""
      vendor: str
      model: str
      enabled: bool
      triggers_enabled: bool
      audio_trigger: AudioTriggerConfig
      vision: VisionConfig
      has_sub_stream: bool = False
      health_status: str = "checking"
      offline_since: datetime | None = None

      @classmethod
      def from_domain(
          cls,
          camera: Camera,
          *,
          health_status: str = "checking",
          offline_since: datetime | None = None,
      ) -> CameraOut:
          """Convert a domain Camera entity to a safe public DTO."""
          return cls(
              id=camera.id,
              name=camera.name,
              title=camera.title,
              vendor=camera.vendor,
              model=camera.model,
              enabled=camera.enabled,
              triggers_enabled=camera.triggers_enabled,
              audio_trigger=camera.audio_trigger,
              vision=camera.vision,
              has_sub_stream=bool(camera.sub_rtsp_url),
              health_status=health_status,
              offline_since=offline_since,
          )
  ```
- Extend `NotificationSettingsOut` with `notify_on_camera_offline: bool` and `camera_offline_grace_seconds: int`, and map both in `from_domain()`.
- Extend `NotificationSettingsUpdateIn` with:
  ```python
  notify_on_camera_offline: bool = True
  camera_offline_grace_seconds: int = Field(default=90, ge=30, le=600)
  ```

In `src/ipcamera/delivery/broadcaster.py`, import `CameraHealthEvent` and add:

```python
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
```

- [ ] **Step 4: Create `src/ipcamera/delivery/context.py` and `src/ipcamera/delivery/routers/`**

Create `src/ipcamera/delivery/context.py`:

```python
"""Shared typed dependency context for FastAPI delivery routers."""

import asyncio
import hmac
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import HTTPException, Request

from ipcamera.application.health_monitor import CameraHealthMonitorService
from ipcamera.application.maintenance import MaintenanceService
from ipcamera.application.monitor import AudioMonitorService
from ipcamera.application.vision_monitor import VisionMonitorService
from ipcamera.delivery.auth import verify_session
from ipcamera.delivery.broadcaster import AudioStatusBroadcaster
from ipcamera.delivery.schemas import StorageSummaryOut
from ipcamera.delivery.security import LoginRateLimiter
from ipcamera.domain.models import RecordingAudioSettings, StorageSettings
from ipcamera.infrastructure.camera_config import YamlCameraRepository
from ipcamera.infrastructure.clip_transcoder import ClipTranscoder
from ipcamera.infrastructure.ffmpeg_recorder import FfmpegClipRecorder
from ipcamera.infrastructure.go2rtc import Go2RtcClient
from ipcamera.infrastructure.network_guard import (
    OutboundTargetError,
    validate_outbound_host,
    validate_outbound_url,
)
from ipcamera.infrastructure.notifier import NotificationDispatcher
from ipcamera.infrastructure.rtsp_probe import ProbeResult
from ipcamera.infrastructure.settings import AppSettings
from ipcamera.infrastructure.sqlite_repo import SqliteStorage

ProbeRtspFn = Callable[..., Awaitable[ProbeResult]]


@dataclass
class AppContext:
    """Mutable application state and injected services shared across routers."""

    cfg: AppSettings
    static_dir: Path
    start_monitor: bool
    allowed_loopback_ports: frozenset[int]
    probe_semaphore: asyncio.Semaphore
    storage: SqliteStorage
    camera_repo: YamlCameraRepository
    go2rtc: Go2RtcClient
    recorder: FfmpegClipRecorder
    monitor: AudioMonitorService
    vision_monitor: VisionMonitorService
    health_monitor: CameraHealthMonitorService
    maintenance: MaintenanceService
    broadcaster: AudioStatusBroadcaster
    clip_transcoder: ClipTranscoder
    notifier: NotificationDispatcher
    login_limiter: LoginRateLimiter
    probe_rtsp: ProbeRtspFn
    max_stream_ws_clients: Callable[[], int]
    session_epoch: int
    recording_audio: RecordingAudioSettings
    storage_settings: StorageSettings
    probe_cache: dict[str, ProbeResult] = field(default_factory=dict)
    clip_codec_cache: dict[str, str | None] = field(default_factory=dict)
    active_stream_ws: int = 0
    app_loop: asyncio.AbstractEventLoop | None = None
    disk_check_task: asyncio.Task[object] | None = None

    async def check_host(self, host: str, port: int, *, allow_unresolved: bool) -> None:
        """Validate outbound host/port against SSRF guardrails."""
        try:
            await validate_outbound_host(
                host,
                port,
                allowed_loopback_ports=self.allowed_loopback_ports,
                allow_unresolved=allow_unresolved,
            )
        except OutboundTargetError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    async def check_url(self, url: str, *, allow_unresolved: bool) -> None:
        """Validate outbound HTTP URL against SSRF guardrails."""
        try:
            await validate_outbound_url(
                url,
                allowed_loopback_ports=self.allowed_loopback_ports,
                allow_unresolved=allow_unresolved,
            )
        except OutboundTargetError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    def is_https(self, request: Request) -> bool:
        """Return True when the client reached the server over HTTPS."""
        return (
            request.url.scheme == "https"
            or request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower() == "https"
        )

    def is_authenticated(self, token: str | None) -> bool:
        """Return True when ``token`` matches a valid current-epoch session."""
        username = verify_session(
            token,
            self.cfg.auth_secret,
            password=self.cfg.auth_password,
            expected_epoch=self.session_epoch,
        )
        return username is not None and hmac.compare_digest(
            username.encode("utf-8"),
            self.cfg.auth_username.encode("utf-8"),
        )

    def evict_deleted_clips(self, clip_ids: list[str]) -> None:
        """Evict codec and proxy cache entries for deleted clips."""
        for cid in clip_ids:
            self.clip_codec_cache.pop(cid, None)
            self.clip_transcoder.evict(cid)

    async def collect_storage_summary(self) -> StorageSummaryOut:
        """Compute current disk and recording storage summary off the event loop."""

        def _collect() -> StorageSummaryOut:
            rec_dir = self.cfg.recordings_dir
            target = rec_dir if rec_dir.exists() else Path(".")
            usage = shutil.disk_usage(target)
            rec_bytes = self.storage.get_total_recordings_bytes()
            counts = self.storage.get_clip_counts()
            used_pct = round((usage.used / usage.total) * 100.0, 1) if usage.total > 0 else 0.0
            gib = 1024**3
            cur_storage = self.storage_settings
            return StorageSummaryOut(
                recordings_gb=round(rec_bytes / gib, 2),
                max_recordings_gb=cur_storage.max_recordings_gb,
                min_free_disk_pct=cur_storage.min_free_disk_pct,
                disk_free_gb=round(usage.free / gib, 1),
                disk_total_gb=round(usage.total / gib, 1),
                disk_used_pct=used_pct,
                total_clips=sum(counts.values()),
                clips_per_camera=counts,
            )

        return await asyncio.to_thread(_collect)
```

Create empty `src/ipcamera/delivery/routers/__init__.py`:

```python
"""FastAPI route modules grouped by delivery concern."""
```

Create `src/ipcamera/delivery/routers/pages_auth.py`:

```python
"""HTML page, authentication, PWA, and health endpoints."""

import asyncio
import logging
from urllib.parse import parse_qs

from fastapi import APIRouter, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

from ipcamera.delivery.auth import (
    SESSION_COOKIE_NAME,
    SESSION_TTL_SECONDS,
    sign_session,
    verify_credentials,
)
from ipcamera.delivery.context import AppContext
from ipcamera.delivery.security import (
    LOGIN_MAX_BODY_BYTES,
    PayloadTooLargeError,
    read_limited_body,
)

logger = logging.getLogger(__name__)


def build_router(ctx: AppContext) -> APIRouter:
    """Create routes for HTML pages, login/logout, PWA assets, and ``/health``."""
    router = APIRouter()

    @router.get("/login")
    async def login_page() -> FileResponse:
        return FileResponse(ctx.static_dir / "login.html")

    @router.post("/login")
    async def login_submit(request: Request) -> Response:
        client_ip = request.client.host if request.client else "unknown"
        if ctx.login_limiter.is_blocked(client_ip):
            logger.warning("Blocked login attempt from rate-limited IP %s", client_ip)
            return Response(
                status_code=429,
                content="Too many login attempts",
                headers={"Retry-After": "300"},
            )

        try:
            raw_body = await read_limited_body(request, LOGIN_MAX_BODY_BYTES)
        except PayloadTooLargeError:
            return Response(status_code=413, content="Payload too large")

        body = raw_body.decode("utf-8", errors="replace")
        form = parse_qs(body)
        username = form.get("username", [""])[0]
        password = form.get("password", [""])[0]
        if not verify_credentials(username, password, ctx.cfg.auth_username, ctx.cfg.auth_password):
            ctx.login_limiter.record_failure(client_ip)
            logger.warning("Failed login attempt from %s for user %r", client_ip, username[:64])
            return RedirectResponse(url="/login?error=1", status_code=303)

        ctx.login_limiter.reset(client_ip)
        resp = RedirectResponse(url="/", status_code=303)
        resp.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=sign_session(
                username,
                ctx.cfg.auth_secret,
                password=ctx.cfg.auth_password,
                epoch=ctx.session_epoch,
            ),
            httponly=True,
            secure=ctx.is_https(request),
            samesite="lax",
            max_age=SESSION_TTL_SECONDS,
        )
        return resp

    @router.post("/logout")
    async def logout(request: Request) -> RedirectResponse:
        new_epoch = await asyncio.to_thread(ctx.storage.bump_session_epoch)
        ctx.session_epoch = max(ctx.session_epoch, new_epoch)
        resp = RedirectResponse(url="/login", status_code=303)
        resp.delete_cookie(
            SESSION_COOKIE_NAME,
            httponly=True,
            secure=ctx.is_https(request),
            samesite="lax",
        )
        return resp

    @router.get("/health")
    async def health() -> JSONResponse:
        db_ok = await asyncio.to_thread(ctx.storage.ping)
        enabled_ids = [cam.id for cam in ctx.camera_repo.list_all() if cam.enabled]
        online_count, offline_count = ctx.health_monitor.counts(enabled_ids)
        if not db_ok:
            status = "error"
            http_status = 503
        elif offline_count > 0:
            status = "degraded"
            http_status = 200
        else:
            status = "ok"
            http_status = 200
        return JSONResponse(
            status_code=http_status,
            content={
                "status": status,
                "db_ok": db_ok,
                "cameras": len(enabled_ids),
                "online_cameras": online_count,
                "offline_cameras": offline_count,
            },
        )

    @router.get("/favicon.ico")
    async def favicon() -> FileResponse:
        return FileResponse(ctx.static_dir / "favicon.svg", media_type="image/svg+xml")

    @router.get("/manifest.webmanifest")
    async def web_manifest() -> FileResponse:
        return FileResponse(
            ctx.static_dir / "manifest.webmanifest",
            media_type="application/manifest+json",
        )

    @router.get("/sw.js")
    async def service_worker() -> FileResponse:
        return FileResponse(
            ctx.static_dir / "sw.js",
            media_type="application/javascript",
            headers={
                "Cache-Control": "no-cache",
                "Service-Worker-Allowed": "/",
            },
        )

    @router.get("/apple-touch-icon.png")
    @router.get("/apple-touch-icon-precomposed.png")
    async def apple_touch_icon() -> Response:
        for candidate in ("icon-180.png", "icon-192.png"):
            icon_path = ctx.static_dir / candidate
            if icon_path.exists():
                return FileResponse(icon_path, media_type="image/png")
        return Response(status_code=204)

    @router.get("/")
    async def index() -> FileResponse:
        return FileResponse(ctx.static_dir / "index.html")

    @router.get("/recordings")
    async def recordings_page() -> FileResponse:
        return FileResponse(ctx.static_dir / "recordings.html")

    @router.get("/settings")
    async def settings_page() -> FileResponse:
        return FileResponse(ctx.static_dir / "settings.html")

    @router.get("/info")
    async def info_page() -> FileResponse:
        return FileResponse(ctx.static_dir / "info.html")

    return router
```

Create `src/ipcamera/delivery/routers/cameras.py`:

```python
"""Camera listing, trigger configuration, and manual recording endpoints."""

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import ValidationError

from ipcamera.delivery.context import AppContext
from ipcamera.delivery.schemas import (
    CameraOut,
    TriggersToggleIn,
    TriggerUpdateIn,
    VisionUpdateIn,
)


def build_router(ctx: AppContext) -> APIRouter:
    """Create routes for ``/api/cameras`` operations."""
    router = APIRouter()

    @router.get("/api/cameras")
    async def list_cameras() -> list[CameraOut]:
        result: list[CameraOut] = []
        for cam in ctx.camera_repo.list_all():
            if not cam.enabled:
                continue
            snap = ctx.health_monitor.snapshot(cam.id)
            result.append(
                CameraOut.from_domain(
                    cam,
                    health_status=snap.status.value,
                    offline_since=snap.offline_since,
                )
            )
        return result

    @router.patch("/api/cameras/{camera_id}/trigger")
    async def update_trigger(camera_id: str, payload: TriggerUpdateIn) -> CameraOut:
        cam = ctx.camera_repo.get(camera_id)
        if cam is None:
            raise HTTPException(status_code=404, detail="Camera not found")

        updates = payload.model_dump(exclude_none=True)
        try:
            merged = cam.audio_trigger.model_dump() | updates
            if "mode" in updates:
                merged.pop("enabled", None)
                merged.pop("ai_enabled", None)
            elif "enabled" in updates or "ai_enabled" in updates:
                merged.pop("mode", None)
            new_trigger = type(cam.audio_trigger).model_validate(merged)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        updated_cam = cam.model_copy(update={"audio_trigger": new_trigger})
        await asyncio.to_thread(ctx.camera_repo.upsert, updated_cam)
        if ctx.start_monitor and new_trigger.speech_bandpass != cam.audio_trigger.speech_bandpass:
            await ctx.monitor.restart_camera(updated_cam)
        else:
            ctx.monitor.update_trigger_config(camera_id, new_trigger)
        snap = ctx.health_monitor.snapshot(camera_id)
        return CameraOut.from_domain(
            updated_cam,
            health_status=snap.status.value,
            offline_since=snap.offline_since,
        )

    @router.patch("/api/cameras/{camera_id}/vision", response_model=CameraOut)
    async def update_vision(camera_id: str, payload: VisionUpdateIn) -> CameraOut:
        cam = ctx.camera_repo.get(camera_id)
        if cam is None:
            raise HTTPException(status_code=404, detail="Camera not found")
        updates = payload.model_dump(exclude_none=True)
        try:
            merged = cam.vision.model_dump() | updates
            new_vision = type(cam.vision).model_validate(merged)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        updated_cam = cam.model_copy(update={"vision": new_vision})
        await asyncio.to_thread(ctx.camera_repo.upsert, updated_cam)
        if ctx.start_monitor:
            await ctx.vision_monitor.restart_camera(updated_cam)
        snap = ctx.health_monitor.snapshot(camera_id)
        return CameraOut.from_domain(
            updated_cam,
            health_status=snap.status.value,
            offline_since=snap.offline_since,
        )

    @router.patch("/api/cameras/{camera_id}/triggers", response_model=CameraOut)
    async def toggle_camera_triggers(camera_id: str, payload: TriggersToggleIn) -> CameraOut:
        cam = ctx.camera_repo.get(camera_id)
        if cam is None:
            raise HTTPException(status_code=404, detail="Camera not found")
        updated_cam = cam.model_copy(update={"triggers_enabled": payload.triggers_enabled})
        await asyncio.to_thread(ctx.camera_repo.upsert, updated_cam)
        ctx.monitor.update_camera(updated_cam)
        if ctx.start_monitor:
            await ctx.vision_monitor.restart_camera(updated_cam)
        snap = ctx.health_monitor.snapshot(camera_id)
        return CameraOut.from_domain(
            updated_cam,
            health_status=snap.status.value,
            offline_since=snap.offline_since,
        )

    @router.post("/api/cameras/{camera_id}/record/start")
    async def start_manual_record(camera_id: str) -> dict[str, bool]:
        cam = ctx.camera_repo.get(camera_id)
        if cam is None or not cam.enabled:
            raise HTTPException(status_code=404, detail="Camera not found or disabled")
        await ctx.monitor.start_manual_recording(cam)
        return {"recording": True}

    @router.post("/api/cameras/{camera_id}/record/stop")
    async def stop_manual_record(camera_id: str) -> dict[str, object]:
        cam = ctx.camera_repo.get(camera_id)
        if cam is None:
            raise HTTPException(status_code=404, detail="Camera not found")
        clip = await ctx.monitor.stop_manual_recording(camera_id)
        return {"recording": False, "clip_id": clip.id if clip is not None else None}

    return router
```

Create `src/ipcamera/delivery/routers/clips.py`:

```python
"""Recorded clip listing, playback, HLS, and deletion endpoints."""

import asyncio
import contextlib
from collections.abc import Coroutine

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, StreamingResponse

from ipcamera.delivery.context import AppContext
from ipcamera.delivery.schemas import ClipOut
from ipcamera.infrastructure.clip_transcoder import MAX_SYNC_TRANSCODE_SECONDS
from ipcamera.infrastructure.ffmpeg_process import probe_video_codec

_CLIP_CODEC_CACHE_MAX = 1000


async def _await_or_disconnect[T](
    request: Request, coro: Coroutine[object, object, T]
) -> T | None:
    """Await ``coro`` but cancel it immediately if the HTTP client disconnects."""
    work_task: asyncio.Task[T] = asyncio.create_task(coro)

    async def _watch_disconnect() -> None:
        # Starlette exposes client disconnects only via polling request.is_disconnected().
        while not await request.is_disconnected():  # noqa: ASYNC110
            await asyncio.sleep(0.15)

    watch_task = asyncio.create_task(_watch_disconnect())
    try:
        done, _ = await asyncio.wait(
            {work_task, watch_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if work_task in done:
            return work_task.result()
        work_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await work_task
        return None
    finally:
        if not watch_task.done():
            watch_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await watch_task


def build_router(ctx: AppContext) -> APIRouter:
    """Create routes for ``/api/clips`` playback and management."""
    router = APIRouter()

    @router.get("/api/clips")
    async def list_clips(
        camera_id: str | None = None,
        limit: int = Query(default=200, ge=1, le=2000),
    ) -> list[ClipOut]:
        def _load_with_proxy() -> list[ClipOut]:
            clips = ctx.storage.list_recent(camera_id=camera_id, limit=limit)
            result: list[ClipOut] = []
            for clip in clips:
                status, size_bytes = ctx.clip_transcoder.proxy_status(clip.file_path, clip.id)
                result.append(
                    ClipOut.from_domain(
                        clip,
                        proxy_status=status,
                        proxy_size_bytes=size_bytes,
                    )
                )
            return result

        return await asyncio.to_thread(_load_with_proxy)

    @router.get("/api/clips/{clip_id}/video")
    async def get_clip_video(
        clip_id: str,
        request: Request,
        compat: bool = False,
        stream: bool = False,
    ) -> Response:
        clip = await asyncio.to_thread(ctx.storage.get, clip_id)
        if clip is None or not clip.file_path.exists():
            raise HTTPException(status_code=404, detail="Clip not found")
        cam = ctx.camera_repo.get(clip.camera_id)
        force_compat = compat or (cam is not None and cam.transcode_h264)
        if force_compat:
            if clip_id not in ctx.clip_codec_cache:
                codec = await probe_video_codec(clip.file_path)
                if clip_id not in ctx.clip_codec_cache:
                    while len(ctx.clip_codec_cache) >= _CLIP_CODEC_CACHE_MAX:
                        ctx.clip_codec_cache.pop(next(iter(ctx.clip_codec_cache)))
                    ctx.clip_codec_cache[clip_id] = codec
            if ctx.clip_codec_cache[clip_id] == "hevc":
                cached = await asyncio.to_thread(
                    ctx.clip_transcoder.cached_path_if_fresh, clip.file_path, clip_id
                )
                if cached is not None:
                    return FileResponse(cached, media_type="video/mp4")
                if stream or clip.duration_seconds > MAX_SYNC_TRANSCODE_SECONDS:
                    return StreamingResponse(
                        ctx.clip_transcoder.stream_h264(clip.file_path),
                        media_type="video/mp4",
                        headers={"Cache-Control": "no-store"},
                    )
                try:
                    compat_path = await _await_or_disconnect(
                        request, ctx.clip_transcoder.ensure_h264(clip.file_path, clip_id)
                    )
                except RuntimeError as exc:
                    raise HTTPException(status_code=500, detail=str(exc)) from exc
                if compat_path is None:
                    return Response(status_code=499)
                return FileResponse(compat_path, media_type="video/mp4")
        return FileResponse(clip.file_path, media_type="video/mp4")

    @router.get("/api/clips/{clip_id}/hls/index.m3u8")
    async def get_clip_hls_playlist(clip_id: str, request: Request) -> Response:
        clip = await asyncio.to_thread(ctx.storage.get, clip_id)
        if clip is None or not clip.file_path.exists():
            raise HTTPException(status_code=404, detail="Clip not found")
        try:
            playlist_path = await _await_or_disconnect(
                request, ctx.clip_transcoder.ensure_hls_playlist(clip.file_path, clip_id)
            )
        except RuntimeError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        if playlist_path is None:
            return Response(status_code=499)
        content = await asyncio.to_thread(playlist_path.read_text, "utf-8")
        return Response(
            content=content,
            media_type="application/vnd.apple.mpegurl",
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/api/clips/{clip_id}/hls/{segment}")
    async def get_clip_hls_segment(clip_id: str, segment: str) -> Response:
        seg_path = ctx.clip_transcoder.get_hls_segment(clip_id, segment)
        if seg_path is None:
            raise HTTPException(status_code=404, detail="HLS segment not found")
        return FileResponse(seg_path, media_type="video/mp2t")

    @router.delete("/api/clips/{clip_id}", status_code=204)
    async def delete_clip(clip_id: str) -> Response:
        deleted = await asyncio.to_thread(ctx.storage.delete, clip_id)
        if deleted is None:
            raise HTTPException(status_code=404, detail="Clip not found")
        ctx.clip_codec_cache.pop(clip_id, None)
        ctx.clip_transcoder.evict(clip_id)
        return Response(status_code=204)

    return router
```

Create `src/ipcamera/delivery/routers/streams.py`:

```python
"""Live media proxy endpoints (WebRTC, fMP4, HLS) and WebSocket streams."""

import asyncio
import contextlib
import logging
import re
from collections.abc import AsyncIterator

import httpx
import websockets
from fastapi import APIRouter, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse

from ipcamera.delivery.auth import SESSION_COOKIE_NAME
from ipcamera.delivery.context import AppContext
from ipcamera.delivery.security import (
    WEBRTC_MAX_BODY_BYTES,
    PayloadTooLargeError,
    is_ws_origin_allowed,
    read_limited_body,
)
from ipcamera.infrastructure.go2rtc import StreamQuality, browser_stream_name

_GO2RTC_HLS_SUBPATH_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]*\.(?:m3u8|ts|mp4|m4s)\Z")
_GO2RTC_HLS_ALLOWED_PARAMS = frozenset({"id", "n", "m", "mp4"})
logger = logging.getLogger(__name__)


def build_router(ctx: AppContext) -> APIRouter:
    """Create routes for live video relay and telemetry/video WebSockets."""
    router = APIRouter()

    @router.post("/api/webrtc/{camera_id}")
    async def webrtc_signaling(
        camera_id: str, request: Request, quality: StreamQuality = "main"
    ) -> Response:
        cam = ctx.camera_repo.get(camera_id)
        if cam is None or not cam.enabled:
            raise HTTPException(status_code=404, detail="Camera not found or disabled")

        try:
            raw_offer = await read_limited_body(request, WEBRTC_MAX_BODY_BYTES)
        except PayloadTooLargeError:
            return Response(status_code=413, content="Payload too large")
        try:
            sdp_offer = raw_offer.decode("utf-8")
        except UnicodeDecodeError:
            return Response(status_code=400, content="Invalid SDP encoding")
        try:
            sdp_answer = await ctx.go2rtc.webrtc_offer(browser_stream_name(cam, quality), sdp_offer)
        except httpx.HTTPError as exc:
            logger.warning("go2rtc WebRTC offer failed for %s: %s", camera_id, type(exc).__name__)
            raise HTTPException(status_code=502, detail="Upstream stream error") from exc
        return Response(content=sdp_answer, media_type="application/sdp")

    @router.get("/api/stream/{camera_id}")
    async def mp4_stream(camera_id: str, quality: StreamQuality = "main") -> StreamingResponse:
        cam = ctx.camera_repo.get(camera_id)
        if cam is None or not cam.enabled:
            raise HTTPException(status_code=404, detail="Camera not found or disabled")

        client = httpx.AsyncClient(timeout=None)
        req = client.build_request("GET", ctx.go2rtc.mp4_stream_url(browser_stream_name(cam, quality)))
        try:
            upstream = await client.send(req, stream=True)
            upstream.raise_for_status()
        except httpx.HTTPError as exc:
            await client.aclose()
            logger.warning("go2rtc MP4 stream failed for %s: %s", camera_id, type(exc).__name__)
            raise HTTPException(status_code=502, detail="Upstream stream error") from exc

        async def _iter_chunks() -> AsyncIterator[bytes]:
            try:
                async for chunk in upstream.aiter_bytes(chunk_size=65536):
                    yield chunk
            except asyncio.CancelledError:
                raise
            finally:
                with contextlib.suppress(Exception):
                    await upstream.aclose()
                with contextlib.suppress(Exception):
                    await client.aclose()

        return StreamingResponse(
            _iter_chunks(),
            media_type=upstream.headers.get("content-type", "video/mp4"),
        )

    @router.get("/api/hls/stream.m3u8")
    async def hls_master(src: str, quality: StreamQuality = "main") -> Response:
        cam = ctx.camera_repo.get(src)
        if cam is None or not cam.enabled:
            raise HTTPException(status_code=404, detail="Camera not found or disabled")
        try:
            resp = await ctx.go2rtc.hls_master(browser_stream_name(cam, quality))
        except httpx.HTTPError as exc:
            logger.warning("go2rtc HLS master failed for %s: %s", src, type(exc).__name__)
            raise HTTPException(status_code=502, detail="Upstream stream error") from exc
        return Response(
            content=resp.content,
            media_type=resp.headers.get("content-type", "application/vnd.apple.mpegurl"),
        )

    @router.get("/api/hls/hls/{subpath:path}")
    async def hls_segment(subpath: str, request: Request) -> Response:
        scope_path = request.scope.get("path")
        if (
            _GO2RTC_HLS_SUBPATH_RE.fullmatch(subpath) is None
            or not isinstance(scope_path, str)
            or not scope_path.endswith(f"/api/hls/hls/{subpath}")
        ):
            raise HTTPException(status_code=400, detail="Invalid HLS segment path")
        params = {k: v for k, v in request.query_params.items() if k in _GO2RTC_HLS_ALLOWED_PARAMS}
        try:
            resp = await ctx.go2rtc.hls_segment(subpath, params)
        except httpx.HTTPStatusError as exc:
            raise HTTPException(
                status_code=exc.response.status_code,
                detail="HLS segment or session not found",
            ) from exc
        except httpx.HTTPError as exc:
            logger.warning("go2rtc HLS segment failed: %s", type(exc).__name__)
            raise HTTPException(status_code=502, detail="Upstream stream error") from exc
        return Response(
            content=resp.content,
            media_type=resp.headers.get("content-type", "application/octet-stream"),
        )

    @router.websocket("/ws/audio-levels")
    async def audio_levels_ws(websocket: WebSocket) -> None:
        if not is_ws_origin_allowed(websocket):
            await websocket.close(code=1008)
            return
        if ctx.cfg.auth_enabled:
            token = websocket.cookies.get(SESSION_COOKIE_NAME)
            if not ctx.is_authenticated(token):
                await websocket.close(code=1008)
                return
        if not await ctx.broadcaster.connect(websocket):
            return
        try:
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            ctx.broadcaster.disconnect(websocket)

    @router.websocket("/ws/stream/{camera_id}")
    async def mse_stream_ws(
        websocket: WebSocket, camera_id: str, quality: StreamQuality = "main"
    ) -> None:
        if not is_ws_origin_allowed(websocket):
            await websocket.close(code=1008)
            return
        if ctx.cfg.auth_enabled:
            token = websocket.cookies.get(SESSION_COOKIE_NAME)
            if not ctx.is_authenticated(token):
                await websocket.close(code=1008)
                return
        cam = ctx.camera_repo.get(camera_id)
        if cam is None or not cam.enabled:
            await websocket.close(code=1008)
            return

        if ctx.active_stream_ws >= ctx.max_stream_ws_clients():
            await websocket.close(code=1013)
            return
        ctx.active_stream_ws += 1
        try:
            await websocket.accept()
            ws_base = ctx.cfg.go2rtc_url.replace("http://", "ws://").replace("https://", "wss://")
            upstream_url = f"{ws_base.rstrip('/')}/api/ws?src={browser_stream_name(cam, quality)}"

            async with websockets.connect(upstream_url, open_timeout=5.0) as upstream:

                async def _client_to_upstream() -> None:
                    while True:
                        msg = await websocket.receive()
                        if msg.get("type") == "websocket.disconnect":
                            break
                        if "text" in msg and msg["text"] is not None:
                            await upstream.send(msg["text"])
                        elif "bytes" in msg and msg["bytes"] is not None:
                            await upstream.send(msg["bytes"])

                async def _upstream_to_client() -> None:
                    try:
                        async for data in upstream:
                            if isinstance(data, bytes):
                                await websocket.send_bytes(data)
                            else:
                                await websocket.send_text(data)
                    except WebSocketDisconnect:
                        return

                t1 = asyncio.create_task(_client_to_upstream())
                t2 = asyncio.create_task(_upstream_to_client())
                try:
                    await asyncio.wait(
                        {t1, t2},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                finally:
                    for task in (t1, t2):
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(t1, t2, return_exceptions=True)
        except Exception:
            with contextlib.suppress(Exception):
                await websocket.close()
        finally:
            ctx.active_stream_ws -= 1

    return router
```

Create `src/ipcamera/delivery/routers/setup.py`:

```python
"""System info, storage, camera setup, recording audio, and notification endpoints."""

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import ValidationError

from ipcamera.delivery.context import AppContext
from ipcamera.delivery.schemas import (
    NotificationSettingsOut,
    NotificationSettingsUpdateIn,
    RecordingAudioSettingsOut,
    RecordingAudioSettingsUpdateIn,
    SetupCameraCreateIn,
    SetupCameraOut,
    SetupCameraQuickPatchIn,
    SetupCameraUpdateIn,
    SetupOrderIn,
    SetupTestIn,
    SetupTestOut,
    StorageCleanupOut,
    StorageSettingsOut,
    StorageSettingsUpdateIn,
    StorageSummaryOut,
    build_rtsp_url,
    parse_rtsp_url,
)
from ipcamera.delivery.security import (
    same_camera_endpoint,
    same_http_origin,
    same_smtp_endpoint,
)
from ipcamera.domain.models import (
    Camera,
    NotificationSettings,
    RecordingAudioSettings,
    StorageSettings,
)


def build_router(ctx: AppContext) -> APIRouter:
    """Create routes for ``/api/info``, ``/api/storage``, and ``/api/setup/*``."""
    router = APIRouter()

    @router.get("/api/info")
    async def get_system_info() -> dict[str, object]:
        cams = [c for c in ctx.camera_repo.list_all() if c.enabled]
        camera_rows: list[dict[str, object]] = []
        for cam in cams:
            probed = ctx.probe_cache.get(cam.id)
            snap = ctx.health_monitor.snapshot(cam.id)
            camera_rows.append(
                {
                    "id": cam.id,
                    "name": cam.name,
                    "title": cam.title,
                    "vendor": cam.vendor,
                    "model": cam.model,
                    "video_codec": probed.video_codec if probed else None,
                    "resolution": f"{probed.width}x{probed.height}"
                    if probed and probed.width and probed.height
                    else None,
                    "fps": probed.fps if probed else None,
                    "keyframe_interval_seconds": (
                        probed.keyframe_interval_seconds if probed else None
                    ),
                    "keyframe_warning": probed.keyframe_warning if probed else None,
                    "has_sub_stream": bool(cam.sub_rtsp_url),
                    "audio_mode": cam.audio_mode,
                    "effective_audio_mode": ctx.recorder.effective_audio_mode(cam.id),
                    "probe_detail": probed.detail if probed else None,
                    "audio_codec": probed.audio_codec if probed else None,
                    "audio_sample_rate": probed.audio_sample_rate if probed else None,
                    "audio_warning": probed.audio_warning if probed else None,
                    "health_status": snap.status.value,
                    "offline_since": snap.offline_since.isoformat() if snap.offline_since else None,
                    "last_seen_at": snap.last_seen_at.isoformat() if snap.last_seen_at else None,
                }
            )
        rec_audio = ctx.recording_audio
        proxy_cache = await asyncio.to_thread(ctx.clip_transcoder.cache_summary)
        return {
            "cameras": camera_rows,
            "recording_audio": RecordingAudioSettingsOut.from_domain(rec_audio).model_dump(),
            "audio_resample_profile": (
                f"AAC {rec_audio.sample_rate // 1000} kHz mono {rec_audio.bitrate}"
            ),
            "audio_copy_profile": "copy (originele AAC stream zonder hercodering)",
            "proxy_cache": proxy_cache,
        }

    @router.get("/api/storage", response_model=StorageSummaryOut)
    async def get_storage_summary() -> StorageSummaryOut:
        return await ctx.collect_storage_summary()

    @router.get("/api/setup/cameras")
    async def list_setup_cameras() -> list[SetupCameraOut]:
        return [SetupCameraOut.from_domain(cam) for cam in ctx.camera_repo.list_all()]

    @router.put("/api/setup/order")
    async def update_setup_order(payload: SetupOrderIn) -> dict[str, bool]:
        for idx, cam_id in enumerate(payload.camera_ids, start=1):
            cam = ctx.camera_repo.get(cam_id)
            if cam is not None and cam.sort_order != idx:
                updated = cam.model_copy(update={"sort_order": idx})
                await asyncio.to_thread(ctx.camera_repo.upsert, updated)
        return {"ok": True}

    @router.put("/api/setup/cameras/{camera_id}")
    async def update_setup_camera(
        camera_id: str,
        payload: SetupCameraUpdateIn,
    ) -> SetupCameraOut:
        cam = ctx.camera_repo.get(camera_id)
        if cam is None:
            raise HTTPException(status_code=404, detail="Camera not found")

        normalized_name = payload.name.strip().lower()
        if any(
            c.id != camera_id and c.name.strip().lower() == normalized_name
            for c in ctx.camera_repo.list_all()
        ):
            raise HTTPException(status_code=409, detail="Cameranaam moet uniek zijn")

        await ctx.check_host(payload.host, payload.port, allow_unresolved=True)

        _, _, _, _, existing_pass = parse_rtsp_url(cam.rtsp_url)
        can_reuse = same_camera_endpoint(cam.rtsp_url, payload.host, payload.port, payload.username)
        password = (
            payload.password
            if payload.password not in (None, "")
            else (existing_pass if can_reuse else "")
        )
        rtsp_url = build_rtsp_url(
            payload.host,
            payload.port,
            payload.path,
            payload.username,
            password,
        )
        sub_rtsp_url = (
            build_rtsp_url(
                payload.host,
                payload.port,
                payload.sub_path,
                payload.username,
                password,
            )
            if payload.sub_path
            else None
        )
        updated = cam.model_copy(
            update={
                "name": payload.name,
                "title": payload.title.strip(),
                "vendor": payload.vendor,
                "model": payload.model,
                "enabled": payload.enabled,
                "transcode_h264": payload.transcode_h264,
                "audio_mode": payload.audio_mode,
                "sort_order": payload.sort_order,
                "notifications_enabled": payload.notifications_enabled,
                "rtsp_url": rtsp_url,
                "sub_rtsp_url": sub_rtsp_url,
            }
        )
        await asyncio.to_thread(ctx.camera_repo.upsert, updated)
        stream_changed = (
            updated.rtsp_url != cam.rtsp_url
            or updated.sub_rtsp_url != cam.sub_rtsp_url
            or updated.enabled != cam.enabled
            or updated.transcode_h264 != cam.transcode_h264
            or updated.audio_mode != cam.audio_mode
        )
        if ctx.start_monitor:
            if stream_changed:
                await ctx.go2rtc.sync_streams(ctx.camera_repo.list_all())
                await ctx.monitor.restart_camera(updated)
                await ctx.vision_monitor.restart_camera(updated)
                await ctx.health_monitor.restart_camera(updated)
            else:
                ctx.monitor.update_camera(updated)
                ctx.vision_monitor.update_camera_metadata(updated)
                ctx.health_monitor.update_camera(updated)
        return SetupCameraOut.from_domain(updated)

    @router.patch("/api/setup/cameras/{camera_id}/quick", response_model=SetupCameraOut)
    async def quick_update_setup_camera(
        camera_id: str,
        payload: SetupCameraQuickPatchIn,
    ) -> SetupCameraOut:
        cam = ctx.camera_repo.get(camera_id)
        if cam is None:
            raise HTTPException(status_code=404, detail="Camera not found")

        updates: dict[str, object] = {}
        if payload.name is not None:
            clean_name = payload.name.strip()
            if not clean_name:
                raise HTTPException(status_code=422, detail="Cameranaam mag niet leeg zijn")
            if any(
                c.id != camera_id and c.name.strip().lower() == clean_name.lower()
                for c in ctx.camera_repo.list_all()
            ):
                raise HTTPException(status_code=409, detail="Cameranaam moet uniek zijn")
            updates["name"] = clean_name
        if payload.title is not None:
            updates["title"] = payload.title.strip()
        if payload.enabled is not None:
            updates["enabled"] = payload.enabled
        if payload.notifications_enabled is not None:
            updates["notifications_enabled"] = payload.notifications_enabled
        if payload.audio_mode is not None:
            updates["audio_mode"] = payload.audio_mode

        updated = cam.model_copy(update=updates)
        await asyncio.to_thread(ctx.camera_repo.upsert, updated)
        if ctx.start_monitor:
            if updated.enabled != cam.enabled or updated.audio_mode != cam.audio_mode:
                await ctx.go2rtc.sync_streams(ctx.camera_repo.list_all())
                await ctx.monitor.restart_camera(updated)
                await ctx.vision_monitor.restart_camera(updated)
                if updated.enabled != cam.enabled:
                    await ctx.health_monitor.restart_camera(updated)
                else:
                    ctx.health_monitor.update_camera(updated)
            else:
                ctx.monitor.update_camera(updated)
                ctx.vision_monitor.update_camera_metadata(updated)
                ctx.health_monitor.update_camera(updated)
        return SetupCameraOut.from_domain(updated)

    @router.post("/api/setup/cameras", status_code=201)
    async def create_setup_camera(payload: SetupCameraCreateIn) -> SetupCameraOut:
        if ctx.camera_repo.get(payload.id) is not None:
            raise HTTPException(status_code=409, detail="Camera ID already exists")

        normalized_name = payload.name.strip().lower()
        if any(c.name.strip().lower() == normalized_name for c in ctx.camera_repo.list_all()):
            raise HTTPException(status_code=409, detail="Cameranaam moet uniek zijn")

        await ctx.check_host(payload.host, payload.port, allow_unresolved=True)

        password = payload.password or ""
        rtsp_url = build_rtsp_url(
            payload.host,
            payload.port,
            payload.path,
            payload.username,
            password,
        )
        sub_rtsp_url = (
            build_rtsp_url(
                payload.host,
                payload.port,
                payload.sub_path,
                payload.username,
                password,
            )
            if payload.sub_path
            else None
        )
        new_cam = Camera(
            id=payload.id,
            name=payload.name,
            title=payload.title.strip(),
            vendor=payload.vendor,
            model=payload.model,
            enabled=payload.enabled,
            transcode_h264=payload.transcode_h264,
            audio_mode=payload.audio_mode,
            sort_order=payload.sort_order,
            notifications_enabled=payload.notifications_enabled,
            rtsp_url=rtsp_url,
            sub_rtsp_url=sub_rtsp_url,
        )
        await asyncio.to_thread(ctx.camera_repo.upsert, new_cam)
        if ctx.start_monitor:
            await ctx.go2rtc.sync_streams(ctx.camera_repo.list_all())
            ctx.monitor.start_camera(new_cam)
            ctx.vision_monitor.start_camera(new_cam)
            ctx.health_monitor.start_camera(new_cam)
        return SetupCameraOut.from_domain(new_cam)

    @router.get("/api/setup/recording-audio", response_model=RecordingAudioSettingsOut)
    async def get_recording_audio_settings() -> RecordingAudioSettingsOut:
        return RecordingAudioSettingsOut.from_domain(ctx.recording_audio)

    @router.put("/api/setup/recording-audio", response_model=RecordingAudioSettingsOut)
    async def update_recording_audio_settings(
        payload: RecordingAudioSettingsUpdateIn,
    ) -> RecordingAudioSettingsOut:
        updated = RecordingAudioSettings(
            mode=payload.mode,
            sample_rate=payload.sample_rate,
            bitrate=payload.bitrate,
        )
        await asyncio.to_thread(ctx.storage.save_recording_audio_settings, updated)
        ctx.recording_audio = updated
        return RecordingAudioSettingsOut.from_domain(updated)

    @router.get("/api/setup/storage", response_model=StorageSettingsOut)
    async def get_storage_settings() -> StorageSettingsOut:
        return StorageSettingsOut.from_domain(ctx.storage_settings)

    @router.put("/api/setup/storage", response_model=StorageSettingsOut)
    async def update_storage_settings(
        payload: StorageSettingsUpdateIn,
    ) -> StorageSettingsOut:
        try:
            updated = StorageSettings(
                retention_days=payload.retention_days,
                max_recordings_gb=payload.max_recordings_gb,
                min_free_disk_pct=payload.min_free_disk_pct,
                free_disk_buffer_pct=payload.free_disk_buffer_pct,
                notify_on_cleanup=payload.notify_on_cleanup,
                protect_manual_recordings=payload.protect_manual_recordings,
            )
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        await asyncio.to_thread(ctx.storage.save_storage_settings, updated)
        ctx.storage_settings = updated
        return StorageSettingsOut.from_domain(updated)

    @router.post("/api/setup/storage/cleanup", response_model=StorageCleanupOut)
    async def run_storage_cleanup() -> StorageCleanupOut:
        report = await ctx.maintenance.run(notify=False)
        summary = await ctx.collect_storage_summary()
        return StorageCleanupOut(
            expired_removed=report.expired_removed,
            disk_space_removed=report.disk_space_removed,
            compat_cache_removed=report.compat_cache_removed,
            missing_removed=report.missing_removed,
            temp_files_removed=report.temp_files_removed,
            disk_free_gb=summary.disk_free_gb,
            disk_total_gb=summary.disk_total_gb,
            disk_used_pct=summary.disk_used_pct,
            recordings_gb=summary.recordings_gb,
            total_clips=summary.total_clips,
        )

    @router.get("/api/setup/notifications", response_model=NotificationSettingsOut)
    async def get_notification_settings() -> NotificationSettingsOut:
        current = await asyncio.to_thread(ctx.storage.load_notification_settings)
        return NotificationSettingsOut.from_domain(current)

    @router.put("/api/setup/notifications", response_model=NotificationSettingsOut)
    async def update_notification_settings(
        payload: NotificationSettingsUpdateIn,
    ) -> NotificationSettingsOut:
        new_ntfy_url = payload.ntfy_url.strip() or "https://ntfy.sh"
        new_webhook_url = payload.webhook_url.strip()
        new_smtp_host = payload.smtp_host.strip()
        await ctx.check_url(new_ntfy_url, allow_unresolved=True)
        if new_webhook_url:
            await ctx.check_url(new_webhook_url, allow_unresolved=True)
        if new_smtp_host:
            await ctx.check_host(new_smtp_host, payload.smtp_port, allow_unresolved=True)

        existing = await asyncio.to_thread(ctx.storage.load_notification_settings)
        can_reuse_ntfy = same_http_origin(existing.ntfy_url, new_ntfy_url)
        can_reuse_smtp = same_smtp_endpoint(
            existing.smtp_host,
            existing.smtp_port,
            existing.smtp_username,
            new_smtp_host,
            payload.smtp_port,
            payload.smtp_username,
            existing_use_tls=existing.smtp_use_tls,
            use_tls=payload.smtp_use_tls,
        )
        can_reuse_webhook = same_http_origin(existing.webhook_url, new_webhook_url)
        updated = NotificationSettings(
            enabled=payload.enabled,
            public_base_url=payload.public_base_url.strip(),
            cooldown_seconds=payload.cooldown_seconds,
            include_snapshot=payload.include_snapshot,
            notify_on_camera_offline=payload.notify_on_camera_offline,
            camera_offline_grace_seconds=payload.camera_offline_grace_seconds,
            ntfy_enabled=payload.ntfy_enabled,
            ntfy_url=new_ntfy_url,
            ntfy_topic=payload.ntfy_topic.strip(),
            ntfy_token=(
                payload.ntfy_token
                if payload.ntfy_token is not None and payload.ntfy_token != ""
                else (existing.ntfy_token if can_reuse_ntfy else "")
            ),
            telegram_enabled=payload.telegram_enabled,
            telegram_bot_token=(
                payload.telegram_bot_token
                if payload.telegram_bot_token is not None and payload.telegram_bot_token != ""
                else existing.telegram_bot_token
            ),
            telegram_chat_id=payload.telegram_chat_id.strip(),
            email_enabled=payload.email_enabled,
            smtp_host=new_smtp_host,
            smtp_port=payload.smtp_port,
            smtp_username=payload.smtp_username.strip(),
            smtp_password=(
                payload.smtp_password
                if payload.smtp_password is not None and payload.smtp_password != ""
                else (existing.smtp_password if can_reuse_smtp else "")
            ),
            smtp_from=payload.smtp_from.strip(),
            smtp_to=payload.smtp_to.strip(),
            smtp_use_tls=payload.smtp_use_tls,
            webhook_enabled=payload.webhook_enabled,
            webhook_url=new_webhook_url,
            webhook_secret=(
                payload.webhook_secret
                if payload.webhook_secret is not None and payload.webhook_secret != ""
                else (existing.webhook_secret if can_reuse_webhook else "")
            ),
        )
        await asyncio.to_thread(ctx.storage.save_notification_settings, updated)
        return NotificationSettingsOut.from_domain(updated)

    @router.post("/api/setup/notifications/test")
    async def test_notification_settings() -> dict[str, list[str]]:
        current = await asyncio.to_thread(ctx.storage.load_notification_settings)
        if current.ntfy_enabled and current.ntfy_topic.strip():
            await ctx.check_url(
                current.ntfy_url.strip() or "https://ntfy.sh",
                allow_unresolved=False,
            )
        if current.webhook_enabled and current.webhook_url.strip():
            await ctx.check_url(current.webhook_url.strip(), allow_unresolved=False)
        if current.email_enabled and current.smtp_host.strip() and current.smtp_to.strip():
            await ctx.check_host(
                current.smtp_host.strip(),
                current.smtp_port,
                allow_unresolved=False,
            )
        cams = ctx.camera_repo.list_all()
        cam_id = cams[0].id if cams else "camera"
        results = await ctx.notifier.send_test(current, cam_id)
        return {"results": results}

    @router.post("/api/setup/cameras/{camera_id}/test")
    async def test_setup_camera(camera_id: str, payload: SetupTestIn) -> SetupTestOut:
        cam = ctx.camera_repo.get(camera_id)
        if cam is None:
            raise HTTPException(status_code=404, detail="Camera not found")

        await ctx.check_host(payload.host, payload.port, allow_unresolved=True)

        _, _, _, _, existing_pass = parse_rtsp_url(cam.rtsp_url)
        can_reuse = same_camera_endpoint(cam.rtsp_url, payload.host, payload.port, payload.username)
        password = (
            payload.password
            if payload.password not in (None, "")
            else (existing_pass if can_reuse else "")
        )
        rtsp_url = build_rtsp_url(
            payload.host,
            payload.port,
            payload.path,
            payload.username,
            password,
        )
        async with ctx.probe_semaphore:
            if ctx.allowed_loopback_ports:
                result = await ctx.probe_rtsp(
                    rtsp_url,
                    allowed_loopback_ports=ctx.allowed_loopback_ports,
                )
            else:
                result = await ctx.probe_rtsp(rtsp_url)
        if result.ok:
            ctx.probe_cache[camera_id] = result
            ctx.recorder.set_video_codec(camera_id, result.video_codec)
            await ctx.recorder.apply_auto_audio_mode(camera_id, result.recommended_audio_mode)
        return SetupTestOut(
            ok=result.ok,
            detail=result.detail,
            is_hevc=result.is_hevc,
            audio_codec=result.audio_codec,
            audio_sample_rate=result.audio_sample_rate,
            audio_warning=result.audio_warning,
            recommended_audio_mode=result.recommended_audio_mode if result.ok else None,
            video_codec=result.video_codec,
            width=result.width,
            height=result.height,
            fps=result.fps,
            keyframe_interval_seconds=result.keyframe_interval_seconds,
            keyframe_warning=result.keyframe_warning,
        )

    return router
```

- [ ] **Step 5: Slim down `src/ipcamera/delivery/app.py` and fix `lifespan` shutdown order**

Replace `src/ipcamera/delivery/app.py` with the lean composition root keeping `Go2RtcClient`, `httpx`, `websockets`, `probe_rtsp_stream`, and `_MAX_STREAM_WS_CLIENTS` at module scope:

```python
"""FastAPI application factory, lifecycle management, and security middleware."""

import asyncio
import contextlib
import logging
import threading
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import websockets
from dotenv import load_dotenv
from fastapi import FastAPI, Request, Response
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from ipcamera.application.health_monitor import CameraHealthMonitorService
from ipcamera.application.maintenance import MaintenanceService
from ipcamera.application.monitor import AudioMonitorService
from ipcamera.application.vision_monitor import VisionMonitorService
from ipcamera.delivery.auth import SESSION_COOKIE_NAME
from ipcamera.delivery.broadcaster import AudioStatusBroadcaster
from ipcamera.delivery.context import AppContext
from ipcamera.delivery.routers import cameras, clips, pages_auth, setup, streams
from ipcamera.delivery.security import (
    LoginRateLimiter,
    apply_security_headers,
    is_public_static_path,
    is_same_origin_request,
    is_state_changing_method,
)
from ipcamera.domain.models import Camera, RecordingClip
from ipcamera.infrastructure.camera_config import YamlCameraRepository
from ipcamera.infrastructure.clip_transcoder import ClipTranscoder
from ipcamera.infrastructure.clock import SystemClock
from ipcamera.infrastructure.ffmpeg_audio import FfmpegAudioSource
from ipcamera.infrastructure.ffmpeg_recorder import FfmpegClipRecorder
from ipcamera.infrastructure.go2rtc import Go2RtcClient
from ipcamera.infrastructure.hw_encoders import detect_hardware_encoding
from ipcamera.infrastructure.notifier import NotificationDispatcher
from ipcamera.infrastructure.recordings_janitor import RecordingsJanitor
from ipcamera.infrastructure.rtsp_probe import (
    ProbeResult,
    probe_local_rtsp_stream,
    probe_rtsp_stream,
)
from ipcamera.infrastructure.settings import AppSettings
from ipcamera.infrastructure.sqlite_repo import SqliteStorage
from ipcamera.infrastructure.yamnet import YamnetOnnxClassifier
from ipcamera.infrastructure.yolo_vision import YoloOnnxDetector

_STATIC_DIR = Path(__file__).parent / "static"
_MAINTENANCE_INTERVAL_SECONDS = 3600.0
_MAX_STREAM_WS_CLIENTS = 32
logger = logging.getLogger(__name__)

# Re-exported module hooks for delivery tests that monkeypatch httpx/websockets/Go2RtcClient.
__all__ = [
    "Go2RtcClient",
    "_MAX_STREAM_WS_CLIENTS",
    "create_app",
    "httpx",
    "probe_rtsp_stream",
    "websockets",
]


async def _probe_cameras(
    camera_repo: YamlCameraRepository,
    recorder: FfmpegClipRecorder,
    probe_cache: dict[str, ProbeResult],
    rtsp_port: int,
    probe_semaphore: asyncio.Semaphore,
) -> None:
    """Probe enabled cameras once after startup: codec, keyframe cadence, audio mode."""
    await asyncio.sleep(2.0)

    async def _check(cam: Camera) -> None:
        async with probe_semaphore:
            res = await probe_local_rtsp_stream(rtsp_port, cam.id)
        if not res.ok:
            logger.warning("Probe failed for %s: %s", cam.id, res.detail)
            return
        probe_cache[cam.id] = res
        recorder.set_video_codec(cam.id, res.video_codec)
        await recorder.apply_auto_audio_mode(cam.id, res.recommended_audio_mode)
        logger.info("Probed %s: %s (auto audio=%s)", cam.id, res.detail, res.recommended_audio_mode)
        if res.keyframe_warning:
            logger.warning("Camera %s: %s", cam.id, res.keyframe_warning)

    await asyncio.gather(
        *(_check(c) for c in camera_repo.list_all() if c.enabled), return_exceptions=True
    )


async def _maintenance_loop(maintenance: MaintenanceService) -> None:
    """Run maintenance at startup and then hourly."""
    while True:
        try:
            await maintenance.run()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Maintenance run failed")
        await asyncio.sleep(_MAINTENANCE_INTERVAL_SECONDS)


def _log_task_failure(task: asyncio.Task[object]) -> None:
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.error(
            "Background task %s failed",
            task.get_name(),
            exc_info=(type(exc), exc, exc.__traceback__),
        )


def create_app(
    settings: AppSettings | None = None,
    *,
    start_monitor: bool = True,
) -> FastAPI:
    """Create and configure the FastAPI application."""
    load_dotenv()
    cfg = settings or AppSettings()
    allowed_loopback_ports = cfg.parsed_allowed_loopback_ports()
    probe_semaphore = asyncio.Semaphore(2)
    clock = SystemClock()
    broadcaster = AudioStatusBroadcaster()
    login_limiter = LoginRateLimiter()
    compat_cache_dir = cfg.compat_cache_dir or (cfg.recordings_dir / ".compat_cache")
    clip_transcoder = ClipTranscoder(cache_dir=compat_cache_dir)
    ctx_ref: list[AppContext] = []

    def _schedule_post_clip_work(file_path: Path, clip_id: str, duration_seconds: float) -> None:
        if not ctx_ref:
            return
        ctx = ctx_ref[0]
        if cfg.auto_warm_proxies:
            clip_transcoder.schedule_warm(file_path, clip_id, duration_seconds=duration_seconds)
        running = ctx.disk_check_task
        if running is not None and not running.done():
            return
        task: asyncio.Task[object] = asyncio.create_task(
            ctx.maintenance.enforce_disk_space(), name="disk-space-check"
        )
        task.add_done_callback(_log_task_failure)
        ctx.disk_check_task = task

    def _on_clip_saved(clip: RecordingClip) -> None:
        if not ctx_ref:
            return
        loop = ctx_ref[0].app_loop
        if start_monitor and loop is not None and not loop.is_closed() and clip.file_path.exists():
            loop.call_soon_threadsafe(
                _schedule_post_clip_work,
                clip.file_path,
                clip.id,
                clip.duration_seconds,
            )

    storage = SqliteStorage(
        cfg.data_dir / "ipcamera.db",
        on_clips_changed=broadcaster.publish_clips_changed,
        on_clip_saved=_on_clip_saved,
    )
    camera_repo = YamlCameraRepository(cfg.cameras_file, storage)
    go2rtc = Go2RtcClient(
        base_url=cfg.go2rtc_url,
        config_path=cfg.go2rtc_config_file,
        rtsp_port=cfg.go2rtc_rtsp_port,
    )
    audio_source = FfmpegAudioSource(rtsp_port=cfg.go2rtc_rtsp_port)
    recorder = FfmpegClipRecorder(
        recordings_dir=cfg.recordings_dir,
        clock=clock,
        preroll_dir=cfg.preroll_dir,
        rtsp_port=cfg.go2rtc_rtsp_port,
        audio_mode_for=lambda cid: c.audio_mode if (c := camera_repo.get(cid)) else "auto",
        recording_audio_for=lambda: ctx_ref[0].recording_audio,
    )
    ai_inference_lock = threading.Lock()
    classifier = YamnetOnnxClassifier(cfg.models_dir, inference_lock=ai_inference_lock)
    vision_detector = YoloOnnxDetector(cfg.models_dir, inference_lock=ai_inference_lock)
    notifier = NotificationDispatcher(
        load_settings=storage.load_notification_settings,
        snapshot_source=go2rtc,
        allowed_loopback_ports=allowed_loopback_ports,
    )
    monitor = AudioMonitorService(
        clock=clock,
        audio_source=audio_source,
        recorder=recorder,
        clip_repo=storage,
        on_status=broadcaster.publish,
        classifier=classifier,
        notifier=notifier,
        manual_chunk_seconds=float(cfg.manual_chunk_minutes * 60),
    )
    vision_monitor = VisionMonitorService(
        clock=clock,
        snapshot_source=go2rtc,
        detector=vision_detector,
        recorder=recorder,
        clip_repo=storage,
        on_status=broadcaster.publish_vision,
        notifier=notifier,
    )
    health_monitor = CameraHealthMonitorService(
        clock=clock,
        buffer_liveness=recorder,
        snapshot_source=go2rtc,
        load_notification_settings=storage.load_notification_settings,
        on_status=broadcaster.publish_camera_health,
        notifier=notifier,
    )
    janitor = RecordingsJanitor(cfg.recordings_dir, cfg.preroll_dir)
    maintenance = MaintenanceService(
        clock=clock,
        clip_store=storage,
        files=janitor,
        janitor=janitor,
        activity=recorder,
        storage_settings_for=lambda: ctx_ref[0].storage_settings,
        disk_usage_for=janitor.disk_usage,
        clear_compat_cache=clip_transcoder.clear_cache,
        on_clips_deleted=lambda clip_ids: ctx_ref[0].evict_deleted_clips(clip_ids),
        notifier=notifier,
    )
    ctx = AppContext(
        cfg=cfg,
        static_dir=_STATIC_DIR,
        start_monitor=start_monitor,
        allowed_loopback_ports=allowed_loopback_ports,
        probe_semaphore=probe_semaphore,
        storage=storage,
        camera_repo=camera_repo,
        go2rtc=go2rtc,
        recorder=recorder,
        monitor=monitor,
        vision_monitor=vision_monitor,
        health_monitor=health_monitor,
        maintenance=maintenance,
        broadcaster=broadcaster,
        clip_transcoder=clip_transcoder,
        notifier=notifier,
        login_limiter=login_limiter,
        probe_rtsp=lambda url, **kw: probe_rtsp_stream(url, **kw),
        max_stream_ws_clients=lambda: _MAX_STREAM_WS_CLIENTS,
        session_epoch=storage.load_session_epoch(),
        recording_audio=storage.load_recording_audio_settings(cfg.default_recording_audio_settings()),
        storage_settings=storage.load_storage_settings(cfg.default_storage_settings()),
    )
    ctx_ref.append(ctx)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        ctx.app_loop = asyncio.get_running_loop()
        cameras_list = camera_repo.list_all()
        maintenance_task: asyncio.Task[None] | None = None
        probe_task: asyncio.Task[None] | None = None
        warm_task: asyncio.Task[None] | None = None
        if start_monitor:
            go2rtc.set_hardware_encoding(await detect_hardware_encoding())
            await go2rtc.sync_streams(cameras_list)
            await asyncio.to_thread(janitor.purge_orphan_preroll_dirs, set())
            for cam in cameras_list:
                monitor.start_camera(cam)
                vision_monitor.start_camera(cam)
                health_monitor.start_camera(cam)
            maintenance_task = asyncio.create_task(
                _maintenance_loop(maintenance),
                name="maintenance",
            )
            probe_task = asyncio.create_task(
                _probe_cameras(
                    camera_repo,
                    recorder,
                    ctx.probe_cache,
                    cfg.go2rtc_rtsp_port,
                    probe_semaphore,
                ),
                name="camera-probe",
            )

            async def _warm_recent_hevc() -> None:
                await asyncio.sleep(5.0)
                recent = await asyncio.to_thread(
                    storage.list_recent, None, clip_transcoder.max_cached_clips
                )
                for recent_clip in recent:
                    task = clip_transcoder.schedule_warm(
                        recent_clip.file_path,
                        recent_clip.id,
                        duration_seconds=recent_clip.duration_seconds,
                    )
                    if task is not None:
                        await task

            if cfg.auto_warm_proxies:
                warm_task = asyncio.create_task(_warm_recent_hevc(), name="compat-warm-recent")
        try:
            yield
        finally:
            ctx.app_loop = None
            await health_monitor.stop_all()
            await vision_monitor.stop_all()
            await monitor.stop_all()
            for bg_task in (maintenance_task, probe_task, warm_task, ctx.disk_check_task):
                if bg_task is not None:
                    bg_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await bg_task
            await clip_transcoder.close()
            await go2rtc.close()

    app = FastAPI(title="IPCamera Viewer & Audio Recorder", lifespan=lifespan)

    @app.middleware("http")
    async def auth_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        if not cfg.auth_enabled:
            return await call_next(request)

        path = request.url.path
        if (
            path in {"/login", "/health", "/favicon.ico", "/manifest.webmanifest", "/sw.js"}
            or path.startswith("/apple-touch-icon")
            or is_public_static_path(path)
        ):
            return await call_next(request)

        token = request.cookies.get(SESSION_COOKIE_NAME)
        if ctx.is_authenticated(token):
            return await call_next(request)

        if path.startswith("/api/"):
            return Response(status_code=401, content="Unauthorized")
        return RedirectResponse(url="/login", status_code=303)

    # Starlette HTTP middleware runs LIFO: register after auth_middleware so CSRF runs first
    # and security headers/CSP are attached to auth 401/303 responses as well.
    @app.middleware("http")
    async def security_and_csrf_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        if is_state_changing_method(request.method) and not is_same_origin_request(
            request.headers,
            request.url.netloc,
            allow_none_fetch_site=(request.url.path == "/login"),
            fallback_scheme=request.url.scheme,
        ):
            logger.warning(
                "CSRF rejected %s %s (sec-fetch-site=%r, origin=%r, host=%r, xfp=%r)",
                request.method,
                request.url.path,
                request.headers.get("sec-fetch-site"),
                request.headers.get("origin"),
                request.headers.get("host"),
                request.headers.get("x-forwarded-proto"),
            )
            resp = Response(status_code=403, content="Forbidden")
            apply_security_headers(resp, request.url.path)
            return resp

        response = await call_next(request)
        apply_security_headers(response, request.url.path)
        return response

    if _STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=_STATIC_DIR), name="static")

    app.state.ctx = ctx
    app.include_router(pages_auth.build_router(ctx))
    app.include_router(setup.build_router(ctx))
    app.include_router(cameras.build_router(ctx))
    app.include_router(clips.build_router(ctx))
    app.include_router(streams.build_router(ctx))

    return app
```

- [ ] **Step 6: Update `deploy/entrypoint.sh` and `deploy/docker-compose.yml`**

In `deploy/entrypoint.sh`, change line 22:

```bash
  --timeout-graceful-shutdown 10
```

In `deploy/docker-compose.yml`, add under `ipcamera:`:

```yaml
    stop_grace_period: 15s
```

- [ ] **Step 7: Update `/health` assertion and add Track D API & shutdown-order tests in `tests/delivery/test_api.py`**

Update `test_index_and_recordings_serve_html` line 66 (motivated by expanded `/health` schema):

```python
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json() == {
            "status": "ok",
            "db_ok": True,
            "cameras": 1,
            "online_cameras": 0,
            "offline_cameras": 0,
        }
```

Append to `tests/delivery/test_api.py`:

```python
def test_health_reports_degraded_and_db_error(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    from ipcamera.domain.health import CameraHealthStatus

    with _make_client(tmp_path) as client:
        ctx = client.app.state.ctx  # type: ignore[attr-defined]
        now = datetime.now(UTC)
        ctx.health_monitor._tracker.register("cam_front", now - timedelta(seconds=200))
        ctx.health_monitor._tracker.record(
            "cam_front",
            healthy=False,
            now=now - timedelta(seconds=120),
            offline_grace_seconds=90.0,
        )
        ctx.health_monitor._tracker.record(
            "cam_front",
            healthy=False,
            now=now,
            offline_grace_seconds=90.0,
        )
        degraded = client.get("/health")
        assert degraded.status_code == 200
        assert degraded.json() == {
            "status": "degraded",
            "db_ok": True,
            "cameras": 1,
            "online_cameras": 0,
            "offline_cameras": 1,
        }
        cams = client.get("/api/cameras").json()
        assert cams[0]["health_status"] == CameraHealthStatus.OFFLINE.value
        assert cams[0]["offline_since"] is not None

        info = client.get("/api/info").json()
        assert info["cameras"][0]["health_status"] == "offline"
        assert info["cameras"][0]["offline_since"] is not None

        monkeypatch.setattr(ctx.storage, "ping", lambda: False)
        broken = client.get("/health")
        assert broken.status_code == 503
        assert broken.json()["status"] == "error"
        assert broken.json()["db_ok"] is False


def test_notification_settings_roundtrip_offline_fields(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        put_res = client.put(
            "/api/setup/notifications",
            json={
                "enabled": True,
                "notify_on_camera_offline": False,
                "camera_offline_grace_seconds": 180,
            },
        )
        assert put_res.status_code == 200
        body = put_res.json()
        assert body["notify_on_camera_offline"] is False
        assert body["camera_offline_grace_seconds"] == 180

        bad_res = client.put(
            "/api/setup/notifications",
            json={"camera_offline_grace_seconds": 10},
        )
        assert bad_res.status_code == 422


def test_lifespan_stops_monitors_before_closing_clients(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    calls: list[str] = []
    cameras_file = tmp_path / "cameras.yaml"
    cameras_file.write_text("cameras: []\n", encoding="utf-8")
    settings = AppSettings(
        cameras_file=cameras_file,
        recordings_dir=tmp_path / "recordings",
        data_dir=tmp_path / "data",
        go2rtc_config_file=tmp_path / "go2rtc.yaml",
    )
    app = create_app(settings=settings, start_monitor=False)
    ctx = app.state.ctx

    async def _rec(name: str) -> None:
        calls.append(name)

    monkeypatch.setattr(ctx.health_monitor, "stop_all", lambda: _rec("health"))
    monkeypatch.setattr(ctx.vision_monitor, "stop_all", lambda: _rec("vision"))
    monkeypatch.setattr(ctx.monitor, "stop_all", lambda: _rec("audio"))
    monkeypatch.setattr(ctx.clip_transcoder, "close", lambda: _rec("transcoder"))
    monkeypatch.setattr(ctx.go2rtc, "close", lambda: _rec("go2rtc"))

    with TestClient(app):
        pass

    assert calls == ["health", "vision", "audio", "transcoder", "go2rtc"]
```

- [ ] **Step 8: Run delivery test suite**

Run: `uv run pytest tests/delivery/ -v`  
Expected: All pass (including untouched `test_security.py` and existing `app_module` monkeypatch tests).

---

### Task 5: Frontend UI Visibility (`/settings`, `/info`, `/`) & Cache Busting

**Files:**
- Modify: `src/ipcamera/delivery/static/settings.html`
- Modify: `src/ipcamera/delivery/static/settings.js`
- Modify: `src/ipcamera/delivery/static/info.js`
- Modify: `src/ipcamera/delivery/static/app.js`
- Modify: `src/ipcamera/delivery/static/styles.css`
- Modify: `src/ipcamera/delivery/static/sw.js`
- Modify: `src/ipcamera/delivery/static/{index,recordings,info,login}.html`
- Modify: `tests/delivery/test_api.py`

- [ ] **Step 1: Update `settings.html` and `settings.js`**

In `src/ipcamera/delivery/static/settings.html` inside `.notif-global-grid` (right after `include_snapshot` checkbox):

```html
              <label class="checkbox-row">
                <input type="checkbox" name="notify_on_camera_offline" />
                <span>Melding sturen als camera offline gaat</span>
              </label>
              <div class="field wide">
                <label>Wachttijd voordat camera als offline wordt gemeld</label>
                <div class="preset-pills" id="notif-offline-grace-presets">
                  <button type="button" class="preset-pill" data-sec="60">1 min</button>
                  <button type="button" class="preset-pill" data-sec="90">1,5 min</button>
                  <button type="button" class="preset-pill" data-sec="180">3 min</button>
                  <button type="button" class="preset-pill" data-sec="300">5 min</button>
                </div>
                <input type="hidden" name="camera_offline_grace_seconds" value="90" />
              </div>
```

In `src/ipcamera/delivery/static/settings.js`:
- Add helper right after `syncNotifCooldownPresets(sec)`:
  ```javascript
  function syncNotifOfflineGracePresets(sec) {
    const num = Number(sec || 90);
    document.querySelectorAll("#notif-offline-grace-presets .preset-pill").forEach((btn) => {
      btn.classList.toggle("active", Number(btn.dataset.sec) === num);
    });
  }
  ```
- In `loadNotificationSettings()`:
  ```javascript
  const offlineCb = notifForm.querySelector('input[name="notify_on_camera_offline"]');
  if (offlineCb) offlineCb.checked = s.notify_on_camera_offline !== false;
  const offlineGraceInput = notifForm.querySelector('input[name="camera_offline_grace_seconds"]');
  if (offlineGraceInput) offlineGraceInput.value = s.camera_offline_grace_seconds ?? 90;
  syncNotifOfflineGracePresets(s.camera_offline_grace_seconds ?? 90);
  ```
- In `saveNotificationSettings()` payload:
  ```javascript
  notify_on_camera_offline: Boolean(notifForm.querySelector('input[name="notify_on_camera_offline"]')?.checked),
  camera_offline_grace_seconds: Number(notifForm.querySelector('input[name="camera_offline_grace_seconds"]')?.value || 90),
  ```
- Wire `#notif-offline-grace-presets .preset-pill` click handlers and add `input[name="notify_on_camera_offline"]` to the checkbox autosave selector:
  ```javascript
  document.querySelectorAll("#notif-offline-grace-presets .preset-pill").forEach((btn) => {
    btn.addEventListener("click", async () => {
      notifForm.querySelector('input[name="camera_offline_grace_seconds"]').value = btn.dataset.sec;
      syncNotifOfflineGracePresets(btn.dataset.sec);
      if (notifAutosavePill) notifAutosavePill.textContent = "Opslaan…";
      try {
        await saveNotificationSettings();
        if (notifAutosavePill) notifAutosavePill.textContent = "Opgeslagen ✓";
      } catch {
        if (notifAutosavePill) notifAutosavePill.textContent = "Fout";
      }
    });
  });
  ```
  and include `input[name="notify_on_camera_offline"]` in the existing `notifForm.querySelectorAll(...)` autosave checkbox list.

- [ ] **Step 2: Update `info.js` and `styles.css`**

In `src/ipcamera/delivery/static/styles.css`, add right after `.state-badge.active-cam`:

```css
.state-badge.offline-cam {
  background: #fef2f2;
  color: var(--danger);
  border-color: #fca5a5;
}

.info-cam-badges {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  flex-wrap: wrap;
}
```

In `src/ipcamera/delivery/static/info.js`, add helper `formatOfflineSince(iso)` and update the camera card template:

```javascript
function formatOfflineSince(iso) {
  if (!iso) return "";
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return "";
  return dt.toLocaleTimeString("nl-NL", { hour: "2-digit", minute: "2-digit" });
}

function healthBadgeHtml(cam) {
  if (cam.health_status === "online") {
    return `<span class="state-badge active-cam">Online</span>`;
  }
  if (cam.health_status === "offline") {
    return `<span class="state-badge offline-cam">Offline</span>`;
  }
  return `<span class="state-badge confirming">Controleren…</span>`;
}
```

Replace the single `<span class="state-badge active-cam">${escapeHtml(codecLabel)}</span>` with:

```html
            <div class="info-cam-badges">
              ${healthBadgeHtml(cam)}
              <span class="state-badge active-cam">${escapeHtml(codecLabel)}</span>
            </div>
```

And inside `.info-cam-meta`:

```javascript
            ${cam.health_status === "offline" && formatOfflineSince(cam.offline_since) ? `<div class="info-meta-kv"><span class="info-meta-k">Status</span><span class="mono">Onbereikbaar sinds ${escapeHtml(formatOfflineSince(cam.offline_since))}</span></div>` : ""}
```

- [ ] **Step 3: Update `app.js` with `serverHealthMap`, WS `camera_health`, and deduplicated alerts**

In `src/ipcamera/delivery/static/app.js`:
- Right after `const streamHealthMap = new Map();`, add:
  ```javascript
  const serverHealthMap = new Map();
  ```
- In `loadCameras()`, after `streamHealthMap.delete(cameraId);` add `serverHealthMap.delete(cameraId);`, and seed `serverHealthMap` for every fetched camera:
  ```javascript
  cameras.forEach((cam) => {
    serverHealthMap.set(cam.id, {
      status: cam.health_status || "checking",
      offlineSince: cam.offline_since || null,
    });
  });
  ```
- In `ws.onmessage` (right after the `if (msg.type === "clips_changed")` block):
  ```javascript
    if (msg.type === "camera_health" && msg.camera_id) {
      serverHealthMap.set(msg.camera_id, {
        status: msg.status || "checking",
        offlineSince: msg.offline_since || null,
      });
      renderDashboardAlerts();
      return;
    }
  ```
- In `renderDashboardAlerts()`, merge `serverHealthMap` and `streamHealthMap` without duplicate banners:
  ```javascript
  const offlineIds = orderedCameraIds.filter((id) => {
    const health = streamHealthMap.get(id);
    const server = serverHealthMap.get(id);
    return health === "offline" || health === "unreachable" || server?.status === "offline";
  });
  if (offlineIds.length > 0) {
    const allUnreachable = offlineIds.every((id) => {
      const health = streamHealthMap.get(id);
      const server = serverHealthMap.get(id);
      return health === "unreachable" || server?.status === "offline";
    });
    const names = offlineIds.map((id) => {
      const cam = cameraStateMap.get(id);
      return cam ? cam.title || cam.name : id;
    });
    let label;
    if (offlineIds.length === 1) {
      const onlyId = offlineIds[0];
      const server = serverHealthMap.get(onlyId);
      const sinceDt = server?.offlineSince ? new Date(server.offlineSince) : null;
      const sinceText =
        server?.status === "offline" && sinceDt && !Number.isNaN(sinceDt.getTime())
          ? ` (sinds ${sinceDt.toLocaleTimeString("nl-NL", { hour: "2-digit", minute: "2-digit" })})`
          : allUnreachable
            ? " (controleert elke minuut)"
            : " (herverbinden…)";
      label = allUnreachable
        ? `${names[0]} niet bereikbaar${sinceText}`
        : `Stream verbroken: ${names[0]}${sinceText}`;
    } else {
      label = `${offlineIds.length} camera's offline: ${names.join(", ")}`;
    }
    alerts.push({
      severity: "danger",
      text: label,
      actionType: "reconnect-offline",
      actionLabel: allUnreachable ? "Opnieuw proberen" : "Herverbinden",
    });
  }
  ```

- [ ] **Step 4: Bump asset cache-bust versions and update `test_html_pages_share_consistent_pwa_meta_tags`**

- `src/ipcamera/delivery/static/sw.js`: `CACHE_NAME = "ipcamera-shell-v4";`
- `src/ipcamera/delivery/static/{index,recordings,settings,info,login}.html`: `styles.css?v=66`
- `src/ipcamera/delivery/static/index.html`: `app.js?v=71`
- `src/ipcamera/delivery/static/settings.html`: `settings.js?v=43`
- `src/ipcamera/delivery/static/info.html`: `info.js?v=7`
- `tests/delivery/test_api.py:676`: update `"/static/styles.css?v=65"` → `"/static/styles.css?v=66"`.

- [ ] **Step 5: Verify JS and API tests**

Run: `make test-js && uv run pytest tests/delivery/test_api.py::test_html_pages_share_consistent_pwa_meta_tags -v`  
Expected: `node --check` exits `0`, `node --test` passes 6/6, pytest assertion passes.

---

### Task 6: Roadmap Update & Full Verification

**Files:**
- Modify: `docs/ROADMAP.md`

- [ ] **Step 1: Mark Camera Offline Notification as done**

In `docs/ROADMAP.md`, change:

```markdown
- [ ] `P2` **Camera Offline Notification** — Send an alert through the existing notifier when a camera stream becomes unreachable (and when it recovers).
```

to:

```markdown
- [x] `P2` **Camera Offline Notification** — Send an alert through the existing notifier when a camera stream becomes unreachable (and when it recovers).
```

- [ ] **Step 2: Run full repository check**

Run: `make check`  
Expected:
- `uv run ruff check src tests` → `All checks passed!`
- `uv run mypy src` → `Success: no issues found in 47 source files`
- `uv run pytest` → all tests pass
- `node --check src/ipcamera/delivery/static/*.js` → exit `0`
- `node --test tests/frontend/*.mjs` → `6/6` passed

- [ ] **Step 3: Check git status without committing**

Run: `git status --short`  
Expected: Only Track D files modified/created; no commits created, nothing pushed. Report unverified live hardware/Docker/browser checks explicitly.
