# Track C — Cross-Browser, iOS, Android, macOS & Linux Compatibility Implementation Plan

> **For agentic workers:** Execute this plan **inline** in the active T3 Code session (per `~/.gemini/GEMINI.md` — no background subagents). Steps use checkbox (`- [ ]`) syntax for tracking. **Do NOT run `git commit` or `git push`** unless Erik explicitly asks later. Keep the existing uncommitted LAN-login hotfix untouched (do not revert it).

**Goal:** Deliver reliable live playback, recording fallback, CSP-clean Multi-PiP, mobile snapshot/clip sharing, background WebSocket pausing, and CSS/PWA parity across Chrome, Safari, Firefox, and Edge on iOS, Android, macOS, and Linux.

**Architecture:** Extract pure browser/codec/fallback decision logic into a single zero-build helper (`src/ipcamera/delivery/static/playback-compat.js`) verified with zero-dependency `node --test`, wire it into `app.js` and `recordings.js`, move the Multi-PiP ticker into `/static/pip-worker.js` under `worker-src 'self'`, and expose `file_size_bytes` on `ClipOut` from the existing Track B SQLite column.

**Tech Stack:** Vanilla ES2022 JS (zero build), Node.js 22 (`node --test`, `node --check`), CSS3, Service Worker, Python 3.14 (`uv`), FastAPI, Pydantic v2, SQLite3, `pytest`, `ruff`, `mypy`, GitHub Actions.

**Design Spec:** [`docs/plans/2026-12-30-track-c-cross-browser-compat-design.md`](2026-12-30-track-c-cross-browser-compat-design.md)

---

## Important Codebase Pitfalls (Read Before Editing)

1. **`snapBtn` click handler in `src/ipcamera/delivery/static/app.js:1381-1388`** calls `captureSnapshot(...)` synchronously. Convert it to `async () =>` with a `snapBtn.disabled` guard while `canvas.toBlob` / `navigator.share` runs.
2. **All 5 HTML pages reference `/static/styles.css?v=64`** (`index.html`, `recordings.html`, `settings.html`, `info.html`, `login.html`). Bump all 5 to `?v=65` together with `sw.js` `CACHE_NAME = "ipcamera-shell-v3"`.
3. **`tests/delivery/test_security.py:_assert_security_headers`** asserts CSP directives and `Referrer-Policy: same-origin` (from the uncommitted LAN-login hotfix). Add `worker-src 'self'` without weakening `script-src 'self'` or reverting `Referrer-Policy: same-origin`.
4. **`RecordingClip.file_size_bytes: int = 0`** must default to `0` so existing `RecordingClip(...)` test constructors and equality checks (e.g. `tests/infrastructure/test_storage_and_go2rtc.py:25-27` where `c1.mp4` does not exist on disk) remain passing unchanged.
5. **`recordings.js` reloads clips on `visibilitychange` and `pageshow (e.persisted)`** — store the active `clipsWs` handle and close any existing socket + clear the reconnect timer before opening a new connection to avoid duplicate WebSockets.

---

## File Map

| File | Action | Responsibility |
| --- | --- | --- |
| `src/ipcamera/delivery/static/playback-compat.js` | Create | Pure-JS zero-build helper (`isAppleWebKit`, `isMobileDevice`, `filterMseCodecs`, `nextLiveFallback`, `nextRecordingFallback`, `canShareClipFile`). |
| `tests/frontend/test_playback_compat.mjs` | Create | Zero-dependency `node --test` unit suite for `playback-compat.js`. |
| `src/ipcamera/delivery/static/pip-worker.js` | Create | Static 66 ms Multi-PiP ticker Web Worker compatible with `worker-src 'self'`. |
| `src/ipcamera/domain/models.py` | Modify | Add `file_size_bytes: int = 0` to `RecordingClip`. |
| `src/ipcamera/infrastructure/sqlite_repo.py` | Modify | Populate `file_size_bytes` in `_row_to_clip()` safely. |
| `src/ipcamera/delivery/schemas.py` | Modify | Add `file_size_bytes: int = 0` to `ClipOut` and `ClipOut.from_domain()`. |
| `src/ipcamera/delivery/security.py` | Modify | Add `worker-src 'self';` to `CSP_POLICY`. |
| `src/ipcamera/delivery/static/app.js` | Modify | Adaptive MSE/H.264/HLS/fMP4 live fallback, `startFmp4Stream`, static `pip-worker.js`, iOS fullscreen resume, async `toBlob` snapshots. |
| `src/ipcamera/delivery/static/recordings.js` | Modify | Use `PlaybackCompat`, one-shot `?compat=1`/HLS retry on error, 35 MB share guard, pause WS in hidden tabs with exponential backoff. |
| `src/ipcamera/delivery/static/styles.css` | Modify | Add `-webkit-backdrop-filter` and `100dvh` fallbacks on recordings layout. |
| `src/ipcamera/delivery/static/sw.js` | Modify | Bump `CACHE_NAME` to `"ipcamera-shell-v3"`. |
| `src/ipcamera/delivery/static/{index,recordings,settings,info,login}.html` | Modify | Bump `styles.css?v=65`; load `playback-compat.js?v=1` before `app.js?v=70` and `recordings.js?v=33`. |
| `Makefile` | Modify | Add `test-js` target (`node --check` + `node --test`) and include in `check`. |
| `.github/workflows/ci.yml` | Modify | Run `node --test tests/frontend/*.mjs` in CI `Run tests` step. |
| `tests/delivery/test_security.py` | Modify | Assert `worker-src 'self'` in CSP and `GET /static/pip-worker.js` returns `200`. |
| `tests/delivery/test_api.py` | Modify | Assert `/api/clips` exposes `file_size_bytes` and `/` + `/recordings` reference `playback-compat.js`. |

---

### Task 1: Shared Pure-JS `playback-compat.js` & `node --test` Suite

**Files:**
- Create: `tests/frontend/test_playback_compat.mjs`
- Create: `src/ipcamera/delivery/static/playback-compat.js`

- [ ] **Step 1: Write failing `node --test` suite `tests/frontend/test_playback_compat.mjs`**

```javascript
import assert from "node:assert/strict";
import test from "node:test";
import compat from "../../src/ipcamera/delivery/static/playback-compat.js";

const UA_IOS_SAFARI =
  "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1";
const UA_MAC_SAFARI =
  "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15";
const UA_MAC_CHROME =
  "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";
const UA_LINUX_FIREFOX =
  "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0";
const UA_ANDROID_CHROME =
  "Mozilla/5.0 (Linux; Android 15; Pixel 9) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36";
const UA_IOS_CHROME =
  "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/131.0.0.0 Mobile/15E148 Safari/604.1";

test("isAppleWebKit distinguishes Safari/iOS WebKit from Chromium/Firefox", () => {
  assert.equal(compat.isAppleWebKit(UA_IOS_SAFARI, "iPhone", 5), true);
  assert.equal(compat.isAppleWebKit(UA_MAC_CHROME, "MacIntel", 5), true); // iPadOS desktop UA
  assert.equal(compat.isAppleWebKit(UA_MAC_SAFARI, "MacIntel", 0), true);
  assert.equal(compat.isAppleWebKit(UA_MAC_CHROME, "MacIntel", 0), false);
  assert.equal(compat.isAppleWebKit(UA_IOS_CHROME, "iPhone", 5), true); // iOS WebKit engine
  assert.equal(compat.isAppleWebKit(UA_LINUX_FIREFOX, "Linux x86_64", 0), false);
  assert.equal(compat.isAppleWebKit(UA_ANDROID_CHROME, "Linux armv8l", 5), false);
});

test("isMobileDevice detects phones, iPadOS touch, and coarse pointers", () => {
  assert.equal(compat.isMobileDevice({ ua: UA_ANDROID_CHROME }), true);
  assert.equal(compat.isMobileDevice({ ua: UA_MAC_CHROME, platform: "MacIntel", maxTouchPoints: 5 }), true);
  assert.equal(compat.isMobileDevice({ ua: UA_LINUX_FIREFOX, coarsePointer: true }), true);
  assert.equal(compat.isMobileDevice({ ua: UA_LINUX_FIREFOX, userAgentDataMobile: true }), true);
  assert.equal(compat.isMobileDevice({ ua: UA_MAC_SAFARI, platform: "MacIntel", maxTouchPoints: 0 }), false);
});

test("filterMseCodecs strips HEVC codecs only when allowHevc is false", () => {
  const all = ["avc1.640029", "hvc1.1.6.L153.B0", "hev1.1.6.L153.B0", "mp4a.40.2", "opus"];
  assert.deepEqual(compat.filterMseCodecs(all, { allowHevc: true }), all);
  assert.deepEqual(compat.filterMseCodecs(all, { allowHevc: false }), [
    "avc1.640029",
    "mp4a.40.2",
    "opus",
  ]);
});

test("nextLiveFallback downgrades HEVC MSE -> H.264 MSE -> HLS (WebKit) or fMP4 (non-WebKit)", () => {
  assert.deepEqual(
    compat.nextLiveFallback({
      transport: "mse",
      allowHevc: true,
      hasH264Mse: true,
      isAppleWebKit: false,
    }),
    { transport: "mse", allowHevc: false },
  );
  assert.deepEqual(
    compat.nextLiveFallback({
      transport: "mse",
      allowHevc: false,
      hasH264Mse: true,
      isAppleWebKit: false,
    }),
    { transport: "fmp4", allowHevc: false },
  );
  assert.deepEqual(
    compat.nextLiveFallback({
      transport: "mse",
      allowHevc: false,
      hasH264Mse: true,
      isAppleWebKit: true,
    }),
    { transport: "hls", allowHevc: false },
  );
  assert.deepEqual(
    compat.nextLiveFallback({
      transport: "mse",
      allowHevc: true,
      hasH264Mse: false,
      isAppleWebKit: true,
    }),
    { transport: "hls", allowHevc: false },
  );
  assert.deepEqual(
    compat.nextLiveFallback({
      transport: "mse",
      allowHevc: true,
      hasH264Mse: false,
      isAppleWebKit: false,
    }),
    { transport: "fmp4", allowHevc: false },
  );
  assert.equal(
    compat.nextLiveFallback({
      transport: "fmp4",
      allowHevc: false,
      hasH264Mse: false,
      isAppleWebKit: false,
    }),
    null,
  );
});

test("nextRecordingFallback retries once with compat or HLS and never loops", () => {
  const shortClip = { id: "c1", video_url: "/api/clips/c1/video", duration_seconds: 30 };
  const longClip = { id: "c2", video_url: "/api/clips/c2/video", duration_seconds: 240 };

  assert.deepEqual(
    compat.nextRecordingFallback({
      currentUrl: shortClip.video_url,
      clip: shortClip,
      canPlayHevc: true,
      forceH264: false,
      isAppleWebKit: false,
      retriedCompat: false,
    }),
    { url: "/api/clips/c1/video?compat=1", retriedCompat: true, label: "Opname omzetten naar H.264…" },
  );
  assert.deepEqual(
    compat.nextRecordingFallback({
      currentUrl: longClip.video_url,
      clip: longClip,
      canPlayHevc: true,
      forceH264: false,
      isAppleWebKit: true,
      retriedCompat: false,
    }),
    { url: "/api/clips/c2/hls/index.m3u8", retriedCompat: true, label: "Opname omzetten naar H.264…" },
  );
  assert.deepEqual(
    compat.nextRecordingFallback({
      currentUrl: "/api/clips/c2/hls/index.m3u8",
      clip: longClip,
      canPlayHevc: true,
      forceH264: false,
      isAppleWebKit: true,
      retriedCompat: true,
    }),
    { url: "/api/clips/c2/video?compat=1", retriedCompat: true, label: "Opname omzetten naar H.264…" },
  );
  assert.equal(
    compat.nextRecordingFallback({
      currentUrl: "/api/clips/c1/video?compat=1",
      clip: shortClip,
      canPlayHevc: false,
      forceH264: false,
      isAppleWebKit: false,
      retriedCompat: true,
    }),
    null,
  );
});

test("canShareClipFile enforces 35 MiB cap and positive finite sizes", () => {
  const cap = 35 * 1024 * 1024;
  assert.equal(compat.MAX_SHARE_FILE_BYTES, cap);
  assert.equal(compat.canShareClipFile(0), false);
  assert.equal(compat.canShareClipFile(-10), false);
  assert.equal(compat.canShareClipFile(Number.NaN), false);
  assert.equal(compat.canShareClipFile(10 * 1024 * 1024), true);
  assert.equal(compat.canShareClipFile(cap), true);
  assert.equal(compat.canShareClipFile(cap + 1), false);
});
```

- [ ] **Step 2: Run test to verify it fails**

Run: `node --test tests/frontend/test_playback_compat.mjs`
Expected: FAIL (`ERR_MODULE_NOT_FOUND`).

- [ ] **Step 3: Create `src/ipcamera/delivery/static/playback-compat.js`**

```javascript
// Pure cross-browser codec, live fallback, recording retry, and share-size helpers.
(function (root) {
  "use strict";

  const MAX_SHARE_FILE_BYTES = 35 * 1024 * 1024;
  const LONG_CLIP_STREAM_SECONDS = 120;

  function isAppleWebKit(ua, platform, maxTouchPoints) {
    const agent = String(ua || "");
    if (/iPhone|iPad|iPod/i.test(agent)) return true;
    if (platform === "MacIntel" && Number(maxTouchPoints || 0) > 1) return true;
    return /^((?!chrome|android|crios|fxios|edgios|edg).)*safari/i.test(agent);
  }

  function isMobileDevice({
    ua = "",
    platform = "",
    maxTouchPoints = 0,
    userAgentDataMobile = false,
    coarsePointer = false,
  } = {}) {
    if (userAgentDataMobile === true) return true;
    if (/Android|iPhone|iPad|iPod|Mobile/i.test(String(ua || ""))) return true;
    if (platform === "MacIntel" && Number(maxTouchPoints || 0) > 1) return true;
    return Boolean(coarsePointer);
  }

  function filterMseCodecs(supportedCodecs, { allowHevc = true } = {}) {
    const list = Array.isArray(supportedCodecs) ? supportedCodecs : [];
    if (allowHevc) return [...list];
    return list.filter((codec) => {
      const lower = String(codec || "").toLowerCase();
      return !lower.startsWith("hvc1.") && !lower.startsWith("hev1.");
    });
  }

  function nextLiveFallback({
    transport = "mse",
    allowHevc = true,
    hasH264Mse = false,
    isAppleWebKit: appleWebKit = false,
  } = {}) {
    if (transport === "mse") {
      if (allowHevc && hasH264Mse) {
        return { transport: "mse", allowHevc: false };
      }
      return { transport: appleWebKit ? "hls" : "fmp4", allowHevc: false };
    }
    return null;
  }

  function nextRecordingFallback({
    currentUrl = "",
    clip = null,
    canPlayHevc = true,
    forceH264 = false,
    isAppleWebKit: appleWebKit = false,
    retriedCompat = false,
  } = {}) {
    if (!clip || !clip.video_url) return null;
    const url = String(currentUrl || "");
    const compatUrl = `${clip.video_url}?compat=1`;
    const compatLabel = "Opname omzetten naar H.264…";

    if (url.includes("/hls/index.m3u8")) {
      const fallbackUrl = !canPlayHevc || forceH264 || retriedCompat ? compatUrl : clip.video_url;
      return { url: fallbackUrl, retriedCompat: true, label: compatLabel };
    }

    if (retriedCompat || url.includes("compat=1")) {
      return null;
    }

    if (appleWebKit && Number(clip.duration_seconds || 0) > LONG_CLIP_STREAM_SECONDS) {
      return {
        url: `/api/clips/${encodeURIComponent(clip.id)}/hls/index.m3u8`,
        retriedCompat: true,
        label: compatLabel,
      };
    }

    return { url: compatUrl, retriedCompat: true, label: compatLabel };
  }

  function canShareClipFile(fileSizeBytes, maxBytes = MAX_SHARE_FILE_BYTES) {
    const size = Number(fileSizeBytes);
    const limit = Number(maxBytes);
    return Number.isFinite(size) && Number.isFinite(limit) && size > 0 && size <= limit;
  }

  const api = {
    MAX_SHARE_FILE_BYTES,
    LONG_CLIP_STREAM_SECONDS,
    isAppleWebKit,
    isMobileDevice,
    filterMseCodecs,
    nextLiveFallback,
    nextRecordingFallback,
    canShareClipFile,
  };

  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
  if (root) {
    root.PlaybackCompat = api;
  }
})(typeof window !== "undefined" ? window : null);
```

- [ ] **Step 4: Verify Task 1**

Run: `node --check src/ipcamera/delivery/static/playback-compat.js && node --test tests/frontend/test_playback_compat.mjs`
Expected: PASS (6/6 tests passing).

---

### Task 2: Backend `ClipOut.file_size_bytes`, Static `pip-worker.js` & CSP `worker-src 'self'`

**Files:**
- Modify: `src/ipcamera/domain/models.py`
- Modify: `src/ipcamera/infrastructure/sqlite_repo.py`
- Modify: `src/ipcamera/delivery/schemas.py`
- Modify: `src/ipcamera/delivery/security.py`
- Create: `src/ipcamera/delivery/static/pip-worker.js`
- Modify: `tests/delivery/test_security.py`
- Modify: `tests/delivery/test_api.py`

- [ ] **Step 1: Add failing assertions in `tests/delivery/test_security.py` and `tests/delivery/test_api.py`**

In `tests/delivery/test_security.py`:
- Inside `_assert_security_headers`: add `assert "worker-src 'self'" in csp` (pitfall #3).
- Inside `test_security_headers_csp_and_static_html_auth_boundary`: add:
```python
        worker = client.get("/static/pip-worker.js")
        assert worker.status_code == 200
        _assert_security_headers(worker.headers)
```

In `tests/delivery/test_api.py`:
- In `test_list_clips_returns_all_clips_when_limit_omitted` (or `test_api_exposes_proxy_status_on_clips_and_cache_summary_on_info`): assert `before[0]["file_size_bytes"] == (tmp_path / "recordings" / "cam_front" / "hevc_proxy.mp4").stat().st_size` (check exact path created by `_clip_with_video` first).

- [ ] **Step 2: Run targeted tests to verify failure**

Run: `uv run pytest tests/delivery/test_security.py -k "security_headers" -v`
Expected: FAIL (`worker-src 'self'` not in CSP).

- [ ] **Step 3: Implement backend updates & create `pip-worker.js`**

1. **`src/ipcamera/domain/models.py`**: add `file_size_bytes: int = 0` to `RecordingClip`:
```python
@dataclass(frozen=True, slots=True)
class RecordingClip:
    """Metadata for a recorded audio-triggered video clip."""

    id: str
    camera_id: str
    started_at: datetime
    duration_seconds: float
    peak_dbfs: float
    file_path: Path
    trigger_reason: str = "audio"
    file_size_bytes: int = 0
```
2. **`src/ipcamera/infrastructure/sqlite_repo.py`**: update `_row_to_clip()`:
```python
    @staticmethod
    def _row_to_clip(row: sqlite3.Row) -> RecordingClip:
        size = int(row["file_size_bytes"]) if "file_size_bytes" in row.keys() else 0
        return RecordingClip(
            id=str(row["id"]),
            camera_id=str(row["camera_id"]),
            started_at=datetime.fromisoformat(str(row["started_at"])),
            duration_seconds=float(row["duration_seconds"]),
            peak_dbfs=float(row["peak_dbfs"]),
            file_path=Path(str(row["file_path"])),
            trigger_reason=str(row["trigger_reason"]),
            file_size_bytes=size,
        )
```
3. **`src/ipcamera/delivery/schemas.py`**: add `file_size_bytes: int = 0` to `ClipOut` and pass `file_size_bytes=clip.file_size_bytes` in `ClipOut.from_domain()`.
4. **`src/ipcamera/delivery/security.py`**: add `"worker-src 'self'; "` to `CSP_POLICY`:
```python
CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "worker-src 'self'; "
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
```
5. **Create `src/ipcamera/delivery/static/pip-worker.js`**:
```javascript
/* Static Multi-PiP canvas refresh ticker (avoids blob: workers under strict CSP). */
const tickerId = setInterval(() => postMessage(0), 66);
onmessage = () => clearInterval(tickerId);
```

- [ ] **Step 4: Verify Task 2**

Run: `node --check src/ipcamera/delivery/static/pip-worker.js && uv run pytest tests/delivery/test_security.py tests/delivery/test_api.py tests/infrastructure/test_storage_and_go2rtc.py -v && uv run ruff check src tests && uv run mypy src`
Expected: PASS, 0 ruff errors, 0 mypy errors.

---

### Task 3: Adaptive Live Streaming, Static PiP Worker, iOS Fullscreen & `toBlob` Snapshots (`app.js`)

**Files:**
- Modify: `src/ipcamera/delivery/static/app.js`

- [ ] **Step 1: Replace inline mobile check with `PlaybackCompat` and add `cameraCompatState`**

At top of `src/ipcamera/delivery/static/app.js`:
```javascript
const isAppleWebKit = PlaybackCompat.isAppleWebKit(
  navigator.userAgent,
  navigator.platform,
  navigator.maxTouchPoints,
);
const isMobileClient = PlaybackCompat.isMobileDevice({
  ua: navigator.userAgent,
  platform: navigator.platform,
  maxTouchPoints: navigator.maxTouchPoints,
  userAgentDataMobile: navigator.userAgentData?.mobile === true,
  coarsePointer: window.matchMedia("(hover: none) and (pointer: coarse)").matches,
});
const cameraCompatState = new Map();

function getCompatState(cameraId) {
  let state = cameraCompatState.get(cameraId);
  if (!state) {
    state = { allowHevc: true, transport: "mse", consecutiveTimeouts: 0 };
    cameraCompatState.set(cameraId, state);
  }
  return state;
}

function resetCompatState(cameraId) {
  cameraCompatState.set(cameraId, { allowHevc: true, transport: "mse", consecutiveTimeouts: 0 });
}
```

- [ ] **Step 2: Use static `/static/pip-worker.js?v=1` in `startPipTicker()`**

```javascript
function startPipTicker() {
  if (pipWorker || pipFallbackTimer) return;
  try {
    pipWorker = new Worker("/static/pip-worker.js?v=1");
    pipWorker.onmessage = drawPipComposite;
  } catch {
    pipFallbackTimer = window.setInterval(drawPipComposite, 66);
  }
}
```

- [ ] **Step 3: Add `startFmp4Stream` and adaptive MSE fallback using `PlaybackCompat.nextLiveFallback`**

1. Update `supportedMseCodecs(allowHevc = true)`:
```javascript
function supportedMseCodecs(allowHevc = true) {
  const MS = mediaSourceImpl();
  if (!MS) return [];
  const supported = MSE_CODECS.filter(
    (c) =>
      MS.isTypeSupported(`video/mp4; codecs="${c}"`) ||
      MS.isTypeSupported(`audio/mp4; codecs="${c}"`),
  );
  return PlaybackCompat.filterMseCodecs(supported, { allowHevc });
}
```
2. Add `startFmp4Stream(cameraId, videoEl, statusEl, attempt = 0)`:
```javascript
function startFmp4Stream(cameraId, videoEl, statusEl, attempt = 0) {
  const prev = activeStreams.get(cameraId);
  if (prev) prev.stop();

  let closed = false;
  let startupTimer = null;

  const stop = () => {
    closed = true;
    clearTimeout(startupTimer);
    videoEl.removeEventListener("playing", onPlaying);
    videoEl.removeEventListener("loadeddata", onPlaying);
    videoEl.removeEventListener("error", onError);
  };

  const scheduleRetry = (reason) => {
    if (closed) return;
    stop();
    scheduleStreamRestart(cameraId, statusEl, reason, attempt + 1, (next) =>
      startFmp4Stream(cameraId, videoEl, statusEl, next),
    );
  };

  const onPlaying = () => {
    clearTimeout(startupTimer);
    attempt = 0;
    streamHealthMap.set(cameraId, "live");
    const target = streamTargets.get(cameraId);
    if (target) target.proto = "MP4";
    updateLiveStatusBadge(cameraId, "MP4", videoEl, statusEl);
    renderDashboardAlerts();
  };

  const onError = () => scheduleRetry("Herverbinden");

  activeStreams.set(cameraId, {
    stop,
    checkHealth: () => {
      if (closed) return;
      if (videoEl.error || videoEl.ended) {
        scheduleRetry("Herverbinden");
      } else if (videoEl.paused) {
        videoEl.play().catch(() => scheduleRetry("Herverbinden"));
      }
    },
  });

  if (!isStreamProbe(cameraId, attempt)) {
    statusEl.textContent = "Verbinden (MP4)…";
  }
  muteVideoElement(videoEl);
  videoEl.addEventListener("playing", onPlaying);
  videoEl.addEventListener("loadeddata", onPlaying);
  videoEl.addEventListener("error", onError);
  videoEl.srcObject = null;
  videoEl.src = `/api/stream/${encodeURIComponent(cameraId)}?quality=${qualityFor(cameraId)}&_t=${Date.now()}`;
  videoEl.play().catch(() => {});

  startupTimer = setTimeout(() => {
    if (!closed && videoEl.readyState < 2 && videoEl.videoWidth === 0) {
      scheduleRetry("Geen beeld, opnieuw");
    }
  }, STREAM_STARTUP_TIMEOUT_MS);
}
```
3. Add helper `startFallbackTransport(cameraId, videoEl, statusEl, nextState, attempt = 0)`:
```javascript
function startFallbackTransport(cameraId, videoEl, statusEl, nextState, attempt = 0) {
  cameraCompatState.set(cameraId, { ...nextState, consecutiveTimeouts: 0 });
  if (nextState.transport === "mse") {
    startMseStream(cameraId, videoEl, statusEl, attempt);
  } else if (nextState.transport === "hls") {
    startHlsStream(cameraId, videoEl, statusEl, attempt);
  } else {
    startFmp4Stream(cameraId, videoEl, statusEl, attempt);
  }
}
```
4. Inside `startMseStream`:
   - Read `compat = getCompatState(cameraId)`. If `compat.transport !== "mse"`, dispatch directly to `startHlsStream` / `startFmp4Stream`.
   - Compute `codecs = supportedMseCodecs(compat.allowHevc)` and `hasH264Mse = supportedMseCodecs(false).some((c) => c.startsWith("avc1."))`.
   - When `codecs.length === 0`, use `PlaybackCompat.nextLiveFallback({ transport: "mse", allowHevc: compat.allowHevc, hasH264Mse, isAppleWebKit })` and call `startFallbackTransport(...)`.
   - On `markLive()`: reset `compat.consecutiveTimeouts = 0`.
   - On `onVideoError()`: if `videoEl.error?.code === MediaError.MEDIA_ERR_DECODE`, ask `PlaybackCompat.nextLiveFallback(...)`; if non-null, call `stop(); startFallbackTransport(...)`.
   - On `addSourceBuffer` catch: ask `PlaybackCompat.nextLiveFallback(...)` and switch instead of blindly starting HLS.
   - On `startupTimer`: increment `compat.consecutiveTimeouts += 1`; when `>= 2`, ask `PlaybackCompat.nextLiveFallback(...)` and switch via `stop(); startFallbackTransport(...)`.
   - On manual Reload click (`reloadBtn`): call `resetCompatState(cam.id)` before `startMseStream(cam.id, videoEl, statusEl, 0)`.

- [ ] **Step 4: Fix iOS fullscreen detection/resume and async `toBlob` snapshots**

1. Update `isShownLarge(cameraId)`:
```javascript
function isShownLarge(cameraId) {
  const card = document.querySelector(`.camera-card[data-camera-id="${CSS.escape(cameraId)}"]`);
  const videoEl = document.getElementById(`video-${cameraId}`);
  const fsEl = document.fullscreenElement;
  return Boolean(
    card &&
      (card.classList.contains("expanded") ||
        (fsEl && card.contains(fsEl)) ||
        videoEl?.webkitDisplayingFullscreen),
  );
}
```
2. Add `document.addEventListener("webkitfullscreenchange", syncStreamQualities);` next to `fullscreenchange`.
3. In `videoEl.addEventListener("webkitendfullscreen", ...)`: call `videoEl.play().catch(() => {});` after syncing quality.
4. Replace `captureSnapshot(...)` with async `canvas.toBlob` implementation:
```javascript
function downloadBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 15000);
}

async function captureSnapshot(cameraId, videoEl, title) {
  if (!videoEl || videoEl.readyState < 2 || videoEl.videoWidth === 0 || videoEl.videoHeight === 0) {
    return false;
  }
  const canvas = document.createElement("canvas");
  canvas.width = videoEl.videoWidth;
  canvas.height = videoEl.videoHeight;
  const ctx = canvas.getContext("2d");
  if (!ctx) return false;
  ctx.drawImage(videoEl, 0, 0, canvas.width, canvas.height);

  const now = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  const stamp = `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}-${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}`;
  const slug =
    String(title || cameraId)
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "") || cameraId;
  const filename = `${slug}-${stamp}.jpg`;

  if (typeof canvas.toBlob !== "function") {
    const link = document.createElement("a");
    link.href = canvas.toDataURL("image/jpeg", 0.92);
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    return true;
  }

  const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.92));
  if (!blob) return false;
  if (isMobileClient && typeof navigator.canShare === "function" && typeof navigator.share === "function") {
    const file = new File([blob], filename, { type: "image/jpeg" });
    if (navigator.canShare({ files: [file] })) {
      try {
        await navigator.share({ title: `${title || cameraId} snapshot`, files: [file] });
        return true;
      } catch (err) {
        if (err?.name === "AbortError") return false;
      }
    }
  }
  downloadBlob(blob, filename);
  return true;
}
```
5. Update `snapBtn` handler (pitfall #1):
```javascript
  if (snapBtn) {
    snapBtn.addEventListener("click", async () => {
      triggerHaptic(12);
      snapBtn.disabled = true;
      try {
        if (await captureSnapshot(cam.id, videoEl, displayTitle)) {
          snapBtn.classList.add("is-done");
          setTimeout(() => snapBtn.classList.remove("is-done"), 700);
        }
      } finally {
        snapBtn.disabled = false;
      }
    });
  }
```
6. Also clear `cameraCompatState.delete(cameraId)` when a camera is removed inside `loadCameras()`.

- [ ] **Step 5: Verify Task 3**

Run: `node --check src/ipcamera/delivery/static/app.js`
Expected: exit `0`.

---

### Task 4: Recordings `?compat=1`/HLS Retry, 35 MB Share Guard & Hidden-Tab WS Pause (`recordings.js`)

**Files:**
- Modify: `src/ipcamera/delivery/static/recordings.js`

- [ ] **Step 1: Replace inline mobile / WebKit checks with `PlaybackCompat`**

```javascript
const isMobileClient = PlaybackCompat.isMobileDevice({
  ua: navigator.userAgent,
  platform: navigator.platform,
  maxTouchPoints: navigator.maxTouchPoints,
  userAgentDataMobile: navigator.userAgentData?.mobile === true,
  coarsePointer: window.matchMedia("(hover: none) and (pointer: coarse)").matches,
});
const isAppleWebKit = PlaybackCompat.isAppleWebKit(
  navigator.userAgent,
  navigator.platform,
  navigator.maxTouchPoints,
);
const useNativeHls =
  isAppleWebKit && Boolean(clipPlayer?.canPlayType("application/vnd.apple.mpegurl"));
const LONG_CLIP_STREAM_SECONDS = PlaybackCompat.LONG_CLIP_STREAM_SECONDS;
```

- [ ] **Step 2: Add one-shot decode-error fallback via `PlaybackCompat.nextRecordingFallback`**

1. Track `let retriedCompatForClipId = null;`. Reset to `null` inside `clearPlayer()` and when `selectClip()` switches to a different `clip.id`.
2. Replace `clipPlayer`'s `error` handler:
```javascript
  clipPlayer.addEventListener("error", () => {
    const currentSrc = clipPlayer.getAttribute("src") || "";
    const clip = activeClipId ? loadedClips.find((c) => c.id === activeClipId) : null;
    const next = PlaybackCompat.nextRecordingFallback({
      currentUrl: currentSrc,
      clip,
      canPlayHevc,
      forceH264: clip ? Boolean(cameraForcesH264.get(clip.camera_id)) : false,
      isAppleWebKit,
      retriedCompat: Boolean(clip && retriedCompatForClipId === clip.id),
    });
    if (next && clip) {
      if (next.retriedCompat) retriedCompatForClipId = clip.id;
      setPlayerLoading(true, next.label);
      clipPlayer.src = next.url;
      clipPlayer.play().catch(() => setPlayerLoading(false));
      return;
    }
    setPlayerLoading(false);
  });
```

- [ ] **Step 3: Guard `shareActiveBtn` with `PlaybackCompat.canShareClipFile(clip.file_size_bytes)`**

```javascript
      if (
        PlaybackCompat.canShareClipFile(clip.file_size_bytes) &&
        typeof navigator.canShare === "function"
      ) {
        const res = await fetch(clip.video_url);
        if (res.ok) {
          const blob = await res.blob();
          const file = new File([blob], filename, { type: "video/mp4" });
          if (navigator.canShare({ files: [file] })) {
            await navigator.share({ title: `${camLabel} opname`, files: [file] });
            return;
          }
        }
      }
      await navigator.share({ title: `${camLabel} opname`, url: shareUrl });
```

- [ ] **Step 4: Pause `clipsWs` when `document.hidden` with exponential backoff (pitfall #5)**

```javascript
let clipsRefreshTimer = null;
let clipsWs = null;
let clipsWsReconnectTimer = null;
let clipsWsRetryDelayMs = 3000;
const CLIPS_WS_MAX_RETRY_MS = 30000;

function closeClipsWs() {
  clearTimeout(clipsWsReconnectTimer);
  clipsWsReconnectTimer = null;
  if (clipsWs) {
    const socket = clipsWs;
    clipsWs = null;
    socket.onclose = null;
    socket.onmessage = null;
    if (socket.readyState < WebSocket.CLOSING) {
      socket.close();
    }
  }
}

function connectClipsWs() {
  if (document.hidden) return;
  closeClipsWs();
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const socket = new WebSocket(`${proto}://${location.host}/ws/audio-levels`);
  clipsWs = socket;
  socket.onopen = () => {
    clipsWsRetryDelayMs = 3000;
  };
  socket.onmessage = (event) => {
    let msg;
    try {
      msg = JSON.parse(event.data);
    } catch {
      return;
    }
    if (msg.type === "clips_changed") {
      clearTimeout(clipsRefreshTimer);
      clipsRefreshTimer = setTimeout(() => {
        loadClips().catch(() => {});
      }, 250);
    }
  };
  socket.onclose = () => {
    if (clipsWs === socket) clipsWs = null;
    if (document.hidden) return;
    const delay = clipsWsRetryDelayMs;
    clipsWsRetryDelayMs = Math.min(CLIPS_WS_MAX_RETRY_MS, clipsWsRetryDelayMs * 2);
    clipsWsReconnectTimer = setTimeout(connectClipsWs, delay);
  };
}

document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    closeClipsWs();
  } else {
    clipsWsRetryDelayMs = 3000;
    connectClipsWs();
    loadClips().catch(() => {});
  }
});
```

- [ ] **Step 5: Verify Task 4**

Run: `node --check src/ipcamera/delivery/static/recordings.js`
Expected: exit `0`.

---

### Task 5: CSS/PWA Parity, HTML Script Tags, `sw.js` Cache Bump & Makefile/CI JS Tests

**Files:**
- Modify: `src/ipcamera/delivery/static/styles.css`
- Modify: `src/ipcamera/delivery/static/sw.js`
- Modify: `src/ipcamera/delivery/static/index.html`
- Modify: `src/ipcamera/delivery/static/recordings.html`
- Modify: `src/ipcamera/delivery/static/settings.html`
- Modify: `src/ipcamera/delivery/static/info.html`
- Modify: `src/ipcamera/delivery/static/login.html`
- Modify: `Makefile`
- Modify: `.github/workflows/ci.yml`
- Modify: `tests/delivery/test_api.py`

- [ ] **Step 1: Add `-webkit-backdrop-filter` and `100dvh` in `styles.css`**

1. Insert `-webkit-backdrop-filter: blur(4px);` directly above `backdrop-filter: blur(4px);` on `.expand-backdrop`, `.vt-btn`, and `.video-status`.
2. Add `min-height: calc(100dvh - var(--topbar-h) - 1px);` beneath line 1795 (`.recordings-layout`).
3. Add `height: calc(100dvh - var(--topbar-h) - 1px - 2.5rem);` and `max-height: calc(100dvh - var(--topbar-h) - 1px - 2.5rem);` beneath lines 1819–1820 (`.clips-panel`), and `height: calc(100dvh - var(--topbar-h) - 1px - 2.5rem);` beneath line 1838 (`.player-panel`).

- [ ] **Step 2: Bump `sw.js` cache & HTML version params (pitfall #2)**

- `src/ipcamera/delivery/static/sw.js`: `const CACHE_NAME = "ipcamera-shell-v3";`
- All 5 HTML files: `styles.css?v=64` → `styles.css?v=65`.
- `index.html`: add `<script src="/static/playback-compat.js?v=1" defer></script>` before `<script src="/static/app.js?v=70" defer></script>`.
- `recordings.html`: add `<script src="/static/playback-compat.js?v=1" defer></script>` before `<script src="/static/recordings.js?v=33" defer></script>`.

- [ ] **Step 3: Wire `test-js` in `Makefile` and `.github/workflows/ci.yml`**

In `Makefile`:
```makefile
.PHONY: help install install-yamnet install-yolo test test-js lint format check run probe-audio deploy deploy-down deploy-logs sync-pi update-pi deploy-pi clean tailscale tailscale-off tailscale-status
...
test-js: ## Run JavaScript syntax checks and node --test unit tests
	node --check src/ipcamera/delivery/static/*.js
	node --test tests/frontend/*.mjs

check: lint test test-js ## Run all linters, type checks, and tests
```
In `.github/workflows/ci.yml`:
```yaml
      - name: Run tests
        run: |
          uv run pytest
          node --test tests/frontend/*.mjs
```

- [ ] **Step 4: Add HTML wiring assertion in `tests/delivery/test_api.py`**

Inside `test_index_and_recordings_serve_html`, assert:
```python
    assert "/static/playback-compat.js?v=1" in index_resp.text
    assert "/static/playback-compat.js?v=1" in rec_resp.text
```

- [ ] **Step 5: Verify Task 5**

Run: `uv run python -c "import yaml; yaml.safe_load(open('.github/workflows/ci.yml'))" && uv run pytest tests/delivery/test_api.py -k "index_and_recordings" -v`
Expected: PASS.

---

### Task 6: Final Verification (No Commit, No Push)

- [ ] **Step 1: Run full `make check`**

Run: `make check`
Expected: `ruff check src tests` clean, `mypy src` clean, `pytest` all passing, `node --check` exit `0`, `node --test tests/frontend/*.mjs` 6/6 passing.

- [ ] **Step 2: Hygiene & diff inspection**

Run: `git status --short && git diff --stat`
Expected: only the intended Track C files plus the pre-existing uncommitted LAN-login hotfix and handoff doc; zero inline `<script>` tags, zero `blob:` workers, zero commits created.

- [ ] **Step 3: Report results concisely in Dutch**

Include exact test/lint/typecheck outputs and explicitly list the unverified live cross-browser/device checks (Safari iOS/macOS fullscreen & snapshot share-sheet, Android Chrome/Firefox fMP4 fallback, Linux Firefox scrollbars & HEVC→H.264 downgrade, Multi-PiP background tab under CSP).
