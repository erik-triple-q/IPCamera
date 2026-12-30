# Track C — Cross-Browser, iOS, Android, macOS & Linux Compatibility Design

**Date:** 2026-12-30  
**Status:** Approved for planning (no Track C code modified yet)  
**Scope:** Shared zero-build codec/fallback helper (`playback-compat.js`), live adaptive MSE/H.264/HLS/fMP4 transport, recordings decode-error retry, CSP-clean Multi-PiP Web Worker, mobile snapshot sharing via `toBlob`, 35 MB recording share guard via `ClipOut.file_size_bytes`, iOS fullscreen resume & background WebSocket pause, CSS/PWA parity, `node --test` + `pytest` + Makefile/CI checks.  
**Execution policy:** Inline execution in T3 Code; no autonomous `git commit` or `git push`.

---

## 1. Locked-in User Decisions

| Decision | Choice | Summary |
| --- | --- | --- |
| Architecture | **Approach 1** | Shared pure-JS zero-build module `src/ipcamera/delivery/static/playback-compat.js` (IIFE exposing `window.PlaybackCompat` + `module.exports` guard for `node --test`), loaded before `app.js` and `recordings.js`. |
| Q1 — Live & recordings codec fallback | **Option A** | Adaptive MSE/H.264 fallback (strip `hvc1`/`hev1` on decode error or repeated timeout); native HLS only on Apple WebKit, fMP4 (`/api/stream/{id}`) on non-WebKit; automatic one-shot `?compat=1` retry on failed direct recordings (or HLS on Apple WebKit for long clips). **No WebRTC** added to the frontend. |
| Q2 — Mobile, iOS PWA, PiP & background behavior | **Option 1** | Static `/static/pip-worker.js` with `worker-src 'self'` (no `blob:` CSP relaxation); async `canvas.toBlob` snapshots (share-sheet on mobile/iOS PWA, blob URL download on desktop); 35 MB file-share limit backed by `ClipOut.file_size_bytes`; iOS `webkitendfullscreen` resume + `webkitDisplayingFullscreen`; pause `recordings.js` WS while `document.hidden` with exponential backoff. |
| Q3 — CSS/PWA parity & testing | **Option 1** | `-webkit-backdrop-filter` + `100dvh` fallbacks in `styles.css`; `sw.js` bump to `ipcamera-shell-v3`; HTML `?v=...` bumps; zero-dependency `node --test tests/frontend/*.mjs` + `pytest` + Makefile/CI integration. |

### Out of Scope for Track C

- WebRTC live playback in the browser (reserved outside Track C due to NAT/ICE/Tailscale complexity).
- Camera offline notification / broader reliability refactors (Track D).
- Weakening Track A CSP (`script-src 'self'` stays strict; no `blob:` workers or inline scripts).
- Committing or pushing changes (separate from the uncommitted LAN-login `Referrer-Policy: same-origin` hotfix).

---

## 2. Architecture & Component Design

### 2.1 Shared Pure-JS Helper (`src/ipcamera/delivery/static/playback-compat.js`)

Zero-build IIFE matching `audio-sensitivity.js`, exporting `window.PlaybackCompat` in browsers and `module.exports` in Node.js:

| Export | Purpose |
| --- | --- |
| `MAX_SHARE_FILE_BYTES` | `35 * 1024 * 1024` (35 MiB cap before fetching an MP4 blob for `navigator.share({ files })`). |
| `LONG_CLIP_STREAM_SECONDS` | `120` (threshold above which Apple WebKit switches compat playback to HLS). |
| `isAppleWebKit(ua, platform, maxTouchPoints)` | Returns `true` only for real Safari / iOS / iPadOS WebKit (excludes Chrome, Edge, Firefox, CriOS, FxiOS, EdgiOS, Android). |
| `isMobileDevice({ ua, platform, maxTouchPoints, userAgentDataMobile, coarsePointer })` | Shared mobile/touch detection used by both `app.js` and `recordings.js`. |
| `filterMseCodecs(supportedCodecs, { allowHevc })` | Strips `hvc1.*` and `hev1.*` codecs when `allowHevc === false`, preserving H.264, AAC, and Opus. |
| `nextLiveFallback({ transport, allowHevc, hasH264Mse, isAppleWebKit })` | Computes the next live transport step (see matrix below). |
| `nextRecordingFallback({ currentUrl, clip, canPlayHevc, forceH264, isAppleWebKit, retriedCompat })` | Computes a single automatic retry URL on recording playback errors without infinite loops. |
| `canShareClipFile(fileSizeBytes, maxBytes)` | Returns `true` iff `Number.isFinite(size) && size > 0 && size <= maxBytes`. |

#### Live Transport Fallback Matrix

| Current state | Error / trigger | Browser / OS | Next state |
| --- | --- | --- | --- |
| `mse` (`allowHevc: true`) | `MEDIA_ERR_DECODE`, `addSourceBuffer` failure, or `2` consecutive startup timeouts | Any browser with H.264 MSE | `mse` (`allowHevc: false` — requests H.264 only from `go2rtc`) |
| `mse` (`allowHevc: false`) or no MSE | Decode/buffer error, repeated timeout, or zero MSE codecs | Apple WebKit (Safari macOS/iOS/iPadOS) | `hls` (`/api/hls/stream.m3u8?src=...&quality=...`) |
| `mse` (`allowHevc: false`) or no MSE | Decode/buffer error, repeated timeout, or zero MSE codecs | Non-WebKit (Chrome/Edge/Firefox on Linux/Android/macOS/Windows) | `fmp4` (`/api/stream/{id}?quality=...`) |
| Manual Reload button | User click | Any | Reset `cameraCompatState` to `{ allowHevc: true, transport: "mse", consecutiveTimeouts: 0 }` and retry MSE |

#### Recording Playback Fallback Matrix

| Current source | Condition | Browser / OS | Next action |
| --- | --- | --- | --- |
| Direct `/api/clips/{id}/video` (no `?compat=1`) | `error` event and `!retriedCompat` and duration `<= 120s` (or non-WebKit) | Chrome, Firefox, Edge, Safari | Reload once with `/api/clips/{id}/video?compat=1` (`"Opname omzetten naar H.264…"`) |
| Direct `/api/clips/{id}/video` (no `?compat=1`) | `error` event and `!retriedCompat` and duration `> 120s` | Apple WebKit | Reload once with `/api/clips/{id}/hls/index.m3u8` |
| `/api/clips/{id}/hls/index.m3u8` | `error` event | Apple WebKit | Fallback to `/api/clips/{id}/video?compat=1` when `!canPlayHevc || forceH264 || retriedCompat`, else direct video |
| Already retried `?compat=1` | `error` event | Any | Stop spinner (no retry loop) |

### 2.2 Backend Support (`models.py`, `sqlite_repo.py`, `schemas.py`, `security.py`, `pip-worker.js`)

- **`RecordingClip` (`src/ipcamera/domain/models.py`):** add `file_size_bytes: int = 0` (default `0` preserves full backwards compatibility with all existing tests and constructors).
- **`SqliteStorage._row_to_clip()` (`src/ipcamera/infrastructure/sqlite_repo.py`):** read `int(row["file_size_bytes"])` when present in `row.keys()`.
- **`ClipOut` (`src/ipcamera/delivery/schemas.py`):** expose `file_size_bytes: int = 0` in `/api/clips` responses so `recordings.js` checks the 35 MB share cap without an extra `HEAD` request.
- **`CSP_POLICY` (`src/ipcamera/delivery/security.py`):** add `worker-src 'self';` explicitly while keeping `script-src 'self'` strict and `Referrer-Policy: same-origin` intact.
- **Static worker (`src/ipcamera/delivery/static/pip-worker.js`):**
  ```javascript
  const id = setInterval(() => postMessage(0), 66);
  onmessage = () => clearInterval(id);
  ```

### 2.3 Frontend Wiring (`app.js`, `recordings.js`)

- **`app.js`:**
  - Replace local `isMobileClient` check with `PlaybackCompat.isMobileDevice(...)`; derive `isAppleWebKit` via `PlaybackCompat.isAppleWebKit(...)`.
  - Add `cameraCompatState` map (`{ allowHevc: true, transport: "mse", consecutiveTimeouts: 0 }`) keyed by `cameraId`, passed into `startMseStream()`, `startHlsStream()`, and new `startFmp4Stream()`.
  - Reset `cameraCompatState` for that camera on manual Reload click.
  - Replace `blob:` Web Worker in `startPipTicker()` with `new Worker("/static/pip-worker.js?v=1")` (keeping `window.setInterval` fallback).
  - Include `videoEl?.webkitDisplayingFullscreen` inside `isShownLarge()`, listen to `webkitfullscreenchange`, and call `videoEl.play().catch(() => {})` on `webkitendfullscreen`.
  - Convert `captureSnapshot()` to async `canvas.toBlob(..., "image/jpeg", 0.92)` with `navigator.share({ files })` on mobile/iOS PWA when `navigator.canShare({ files })` is true, falling back to `URL.createObjectURL(blob)` `<a download>` + delayed `URL.revokeObjectURL()` (and `toDataURL` only if `canvas.toBlob` is missing). Guard `snapBtn` click handler with `async` + `snapBtn.disabled`.
- **`recordings.js`:**
  - Replace local `isMobileClient` / `isAppleWebKit` regexes with `PlaybackCompat`.
  - Track `retriedCompatForClipId` across `selectClip()` / `clearPlayer()`; wire `clipPlayer` `error` handler through `PlaybackCompat.nextRecordingFallback(...)`.
  - Gate `shareActiveBtn` MP4 fetch with `PlaybackCompat.canShareClipFile(clip.file_size_bytes)` (≤ 35 MiB); share `shareUrl` directly when larger or `0`.
  - Manage a single `clipsWs` reference and `clipsWsRetryAttempt`: close WS and cancel reconnect timers on `document.hidden === true`; reconnect with exponential backoff (`3s -> 6s -> 12s -> 30s`) and refresh clips once when `document.hidden === false`.

### 2.4 CSS, PWA & CI Integration (`styles.css`, `sw.js`, `*.html`, `Makefile`, `ci.yml`)

- **`styles.css`:** add `-webkit-backdrop-filter: blur(4px);` immediately before `backdrop-filter: blur(4px);` on `.expand-backdrop`, `.vt-btn`, and `.video-status`; add `100dvh` declarations directly under `100vh` on `.recordings-layout`, `.clips-panel`, and `.player-panel`.
- **`sw.js`:** bump `CACHE_NAME` to `"ipcamera-shell-v3"`.
- **HTML pages:** bump `styles.css?v=64` → `?v=65` on all 5 pages (`index.html`, `recordings.html`, `settings.html`, `info.html`, `login.html`); add `<script src="/static/playback-compat.js?v=1" defer></script>` before `app.js?v=70` (`index.html`) and `recordings.js?v=33` (`recordings.html`).
- **`Makefile` & `.github/workflows/ci.yml`:** add `test-js` (`node --check src/ipcamera/delivery/static/*.js && node --test tests/frontend/*.mjs`) to `make check` and add `node --test tests/frontend/*.mjs` to CI.

---

## 3. Verification Criteria

### Automated

- `node --check src/ipcamera/delivery/static/*.js` exits `0`.
- `node --test tests/frontend/test_playback_compat.mjs` passes all cases.
- `make check` (`ruff`, `mypy`, `test-js`, `pytest`) passes with zero regressions.
- `yaml.safe_load` passes on `.github/workflows/ci.yml`.
- Zero inline `<script>` tags or `blob:` workers in `src/ipcamera/delivery/static/`.

### Manual Cross-Browser Verification (unverified until tested on live devices)

- **Safari iOS / iPadOS (incl. standalone PWA):** live video resumes after `webkitendfullscreen`, `isShownLarge()` switches to HD in fullscreen, snapshot opens OS share sheet, recording > 35 MB shares URL cleanly without tab reload.
- **Safari macOS:** HEVC MSE plays natively; Multi-PiP runs smoothly with zero CSP console errors; `-webkit-backdrop-filter` renders cleanly.
- **Chrome / Edge (macOS, Android, Linux, Windows):** HEVC decode failure downgrades to H.264-only MSE and then fMP4 (never stalled `.m3u8`); recordings retry once with `?compat=1`.
- **Firefox (Linux, macOS, Android):** live fallback uses fMP4 `/api/stream/{id}`; scrollbars stay styled thin; `recordings.js` pauses WS in background tabs (verify in DevTools Network tab).
