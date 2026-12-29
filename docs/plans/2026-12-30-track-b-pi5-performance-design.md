# Track B — Raspberry Pi 5 Performance & Flash-Wear Optimization Design

**Date:** 2026-12-30  
**Status:** Approved for planning (no code modified yet)  
**Scope:** Backend media pipeline, AI inference, event loop / WebSocket throughput, SQLite persistence, `/dev/shm` clip assembly, Docker layer caching, and documentation sync.  
**Execution policy:** Inline execution in T3 Code; no autonomous `git commit` or `git push`.

---

## 1. Goals & Expected Impact

Optimize IPCamera to run comfortably and reliably on a **Raspberry Pi 5 (ARM64, 4× Cortex-A76, no hardware H.264 encoder, SD/eMMC/NVMe storage)** without sacrificing playback compatibility, recording integrity, or the Track A security posture.

### Locked-in Design Approach

**Approach 1 — Full Raspberry Pi 5 Performance & Flash-Wear Optimization (with SHA-256-pinned `yolo11n_416.onnx`).**

| Metric | Current baseline | Expected after Track B |
| --- | --- | --- |
| Concurrent active HEVC + vision cameras on Pi 5 | ~2–3 before CPU/thermal throttling | ~6–8 (dependent on bitrate, motion rate, and active viewers) |
| Background `libx264` CPU spikes | Unbounded auto-warm after every clip + startup, `Semaphore(2)` on MP4/stream, unthrottled HLS | Zero idle transcoding by default (`IPCAM_AUTO_WARM_PROXIES=false`), max 1 `libx264` job (`Semaphore(1)`), `-threads 2`, `nice -n 10` (+ `ionice -c 3`), AAC audio stream copy |
| Loopback RTSP traffic for audio-only monitors | Full 4–8 Mbps video + audio decoded per camera even with `-vn` | Audio elementary stream only (`-allowed_media_types audio`); zero stream when `audio_mode == "off"` |
| YOLO11n inference cost | `640×640` (409,600 px) | `416×416` (173,056 px, **~2.4× fewer pixels/FLOPs**) + DCT-prescaled JPEG decode + ORT graph optimizations without spin-waiting |
| Flash writes during short triggered clips | `/dev/shm` segments copied to disk `.parts/`, then muxed to final MP4 (2× clip write) + compat cache inside `data/` | Zero-copy rename inside `/dev/shm` for short trigger clips (`< 60s`, `< 64 MiB`, `> 40%` free), single flash write on final mux; compat cache moved to `recordings/.compat_cache` (**~3–4× fewer flash writes** when combined with lazy proxies) |
| `go2rtc` HTTP proxy overhead | New `httpx.AsyncClient` + TLS CA bundle parse per call (~6.9 ms macOS / ~15–25 ms Pi 5) | Single pooled `httpx.AsyncClient` inside `Go2RtcClient` reused across API, WebRTC, snapshots, and HLS proxy |
| Event loop & storage I/O | `rglob("*.mp4")` on every `/api/storage` poll, sync `clip_repo.save()` in async monitors, unthrottled 10 Hz WS fan-out, background tab polling | SQLite `SUM(file_size_bytes)` + composite index, `asyncio.to_thread` for DB/FS calls, 5 Hz per-camera throttled parallel WS broadcast with `2.0s` send timeout, pause 30s polls when `document.hidden` |

### Out of Scope for Track B

- Live browser compatibility workarounds (iOS/Android/Linux codec UI matrix) — reserved for Track C.
- Camera offline notification / broader reliability refactors — reserved for Track D.
- Removing `transcode_h264` field or changing authenticated proxy boundaries established in Track A.
- Running live `git commit` or `git push`.

---

## 2. Locked-in User Decisions

1. **HEVC → H.264 proxies:** Lazy / on-demand by default (`IPCAM_AUTO_WARM_PROXIES=false`). Move default compat cache out of `data/compat_cache` to `recordings/.compat_cache` (configurable via `IPCAM_COMPAT_CACHE_DIR`). Enforce a single shared `asyncio.Semaphore(1)` across MP4 transcode, fragmented streaming, and HLS transcode; add `-threads 2`, `nice -n 10` (+ `ionice -c 3` when available on Linux), `-c:a copy` when source audio is already AAC, and 5-minute (`300.0s`) idle-TTL eviction for HLS sessions.
2. **Vision AI (`YOLO11n`):** Switch `scripts/install_yolo.sh` from `aaurelions/yolo11n.onnx` (640×640, commit `f46d9b72aa9a0f02bc00484446e2310b1a549bce`) to `vitorsalomao/yolo11n-onnx` commit `f6e6632dd00304494343d672b093bd0e9ee99a47` / `yolo11n_416.onnx` (`size=10644299`, LFS SHA-256 `5c1693d60aa16efe327e134301005fb3f01d8aea2e45e00fe34ba347df691d4c`). Note: no public 320×320 YOLO11n ONNX artifact is published on HuggingFace. Tensor shapes (`[1, 3, 416, 416]` input, `[1, 84, N]` output) must be verified with `onnxruntime` during implementation before finalizing the script swap.
3. **Zero-copy `/dev/shm` clip parts:** Keep short trigger clip segments in `/dev/shm` (`preroll_dir / f".parts_{clip_id}"`) via atomic rename when `segment_seconds is None`, free space on `preroll_dir` exceeds `40%`, elapsed duration `< 60s`, and accumulated parts `< 64 MiB`. Automatically spill existing and subsequent parts to `disk_parts_dir` (`recordings/<camera_id>/.<clip_id>_parts/`) whenever any threshold is crossed or a manual/chunked holder joins.
4. **SQLite & Docker:** Close every SQLite connection explicitly via `contextlib.closing`, apply per-connection `PRAGMA busy_timeout=10000`, `PRAGMA synchronous=NORMAL`, `PRAGMA temp_store=MEMORY`, add `idx_clips_camera_started`, persist `file_size_bytes` with backfill, remove the accidental `_on_clip_saved(clip)` call in `SqliteStorage.delete()`, and move ONNX model downloads in `deploy/Dockerfile` above `COPY --from=builder /app/src /app/src`.

---

## 3. Component Design

### 3.1 Transcoding & Compat Cache (`settings.py`, `clip_transcoder.py`, `app.py`)

- **Configuration (`src/ipcamera/infrastructure/settings.py`):**
  - `auto_warm_proxies: bool = False` (`IPCAM_AUTO_WARM_PROXIES`).
  - `compat_cache_dir: Path | None = None` (`IPCAM_COMPAT_CACHE_DIR`); resolved in `create_app()` as `cfg.compat_cache_dir or (cfg.recordings_dir / ".compat_cache")`.
  - `RecordingsJanitor._camera_dirs()` already skips dot-prefixed directories, so `recordings/.compat_cache` is never scanned as a camera folder.
- **Lazy pre-warming (`src/ipcamera/delivery/app.py`):**
  - In `_schedule_post_clip_work(...)`, call `clip_transcoder.schedule_warm(...)` only when `cfg.auto_warm_proxies` is `True`; always keep scheduling `maint.enforce_disk_space()`.
  - In `lifespan`, launch `_warm_recent_hevc()` only when `cfg.auto_warm_proxies` is `True`.
- **Single-slot CPU-governed `ClipTranscoder` (`src/ipcamera/infrastructure/clip_transcoder.py`):**
  - Change default `max_concurrent: int = 1` so `self._slots = asyncio.Semaphore(1)` caps total concurrent `libx264` processes across `ensure_h264`, `stream_h264`, and `ensure_hls_playlist`.
  - Default `threads` to `_BACKGROUND_THREADS` (`"2"`) whenever `threads is None` in `ensure_h264`, `stream_h264`, and `ensure_hls_playlist`.
  - Extract `_low_priority_prefix(low_priority: bool) -> list[str]`: prepends `["ionice", "-c", "3"]` when `ionice` exists (Linux) and `["nice", "-n", "10"]` when `nice` exists, before `"ffmpeg"`. Apply in `_transcode`, `stream_h264`, and `ensure_hls_playlist` (default `low_priority=True` on streaming/HLS).
  - Extract `async def _audio_transcode_args(source: Path) -> list[str]`: probes `_, audio_codec = await probe_media_codecs(source)` and returns `["-c:a", "copy"]` when `audio_codec == "aac"`, otherwise `["-c:a", "aac", "-b:a", "96k"]`.
  - **HLS slot lifetime & idle-TTL eviction:**
    - Track `slot_released: bool` and `wait_task: asyncio.Task[None] | None` on `_HlsSession`.
    - Acquire `self._slots` before spawning the HLS FFmpeg subprocess; start a waiter task that awaits `proc.wait()` and releases `self._slots` immediately upon process exit (so replay of already-generated `.ts` segments does not block subsequent transcodes). If startup fails or the session is stopped while running, `_stop_hls_session()` kills the process and ensures the slot is released exactly once.
    - Add `_HLS_IDLE_TTL_SECONDS = 300.0` and `async def prune_idle_hls(self, *, now: float | None = None) -> int` plus a lightweight background reaper task (`_hls_reaper_loop`) that wakes every `60.0s` only while `_hls_sessions` is non-empty (cancelled cleanly in `close()`). Calling `prune_idle_hls()` directly in `ensure_hls_playlist()` also guarantees immediate reclamation under load and deterministic unit testing.

### 3.2 Streaming Relay, Loopback Audio & HW Encoder Verification (`ffmpeg_audio.py`, `monitor.py`, `go2rtc.py`, `hw_encoders.py`, `app.py`)

- **Audio-only loopback demux (`src/ipcamera/infrastructure/ffmpeg_audio.py`):**
  - Insert `"-allowed_media_types", "audio"` immediately **before** `"-i"` in `build_pcm_ffmpeg_command()` (without mutating `rtsp_input_args()`, since the recorder still needs video + audio).
  - Stops FFmpeg from pulling and discarding 4–8 Mbps video packets over loopback TCP per audio monitor.
- **Skip `stream_pcm` when `camera.audio_mode == "off"` (`src/ipcamera/application/monitor.py`, `src/ipcamera/delivery/app.py`):**
  - In `AudioMonitorService._run_camera_loop()`, keep `await self._recorder.start_buffer(...)` running (so manual and vision clips still get pre-roll), then check `cam = self._cameras.get(camera_id)`: if `cam is not None and cam.audio_mode == "off"`, wait on an `asyncio.Event().wait()` until cancelled instead of spawning FFmpeg audio.
  - In `quick_update_setup_camera()` (`src/ipcamera/delivery/app.py`), restart `monitor` when `updated.audio_mode != cam.audio_mode` (matching `update_setup_camera()`), so changing `audio_mode` in `/settings` takes effect immediately.
- **Pooled `Go2RtcClient` & `go2rtc.yaml` relay cleanup (`src/ipcamera/infrastructure/go2rtc.py`, `src/ipcamera/delivery/app.py`):**
  - Maintain one reusable `httpx.AsyncClient` inside `Go2RtcClient` created lazily via `_get_client()` with `httpx.Limits(max_keepalive_connections=16, max_connections=32)` and base URL `self._base_url`. Add `async def close(self) -> None` that closes and clears `self._client`, called in `lifespan`'s `finally:` block.
  - Reuse the pooled client in `sync_streams()`, `webrtc_offer()`, `fetch_snapshot()`, and two new methods `hls_master(stream_name: str)` and `hls_segment(subpath: str, params: dict[str, str])` (with `timeout=35.0` per request). Route `/api/hls/stream.m3u8` and `/api/hls/hls/{subpath:path}` through `go2rtc` instead of constructing per-request `httpx.AsyncClient` objects.
  - Note: `/api/stream/{camera_id}` keeps its dedicated `timeout=None` streaming client or per-stream `send(..., stream=True)` to avoid blocking keep-alive pool slots with indefinite live fMP4 viewers.
  - In `_camera_streams()`, point `main_sources` sub-stream fallback to `f"rtsp://127.0.0.1:{rtsp_port}/{sub_name}"` instead of duplicating `cam.sub_rtsp_url`, preventing a second RTSP connection to the IP camera.
  - In `build_go2rtc_config_yaml()`, add:
    ```yaml
    ffmpeg:
      h264: "-codec:v libx264 -g:v 30 -preset:v ultrafast -tune:v zerolatency -threads 2"
    ```
- **Real 1-frame HW encoder probe (`src/ipcamera/infrastructure/hw_encoders.py`):**
  - Extract `find_usable_hw_encoder(encoders_output: str, platform: str, device_exists: Callable[[str], bool]) -> str | None`; keep `has_usable_hw_encoder(...)` as a thin `is not None` wrapper.
  - When a candidate encoder matches platform and device node, verify it with a 1-frame FFmpeg null encode (`timeout=5.0`):
    - Base args: `ffmpeg -hide_banner -loglevel error -f lavfi -i color=c=black:s=160x120:d=0.1 -frames:v 1 -c:v <encoder> -f null -`.
    - For `h264_vaapi`: insert `-vaapi_device /dev/dri/renderD128` before `-i` and `-vf format=nv12,hwupload` before `-c:v`.
  - Eliminates false positives on Raspberry Pi 5 (VideoCore VII exposes render nodes without an H.264 encoder).

### 3.3 Vision AI, Audio DSP, Event Loop & WebSockets (`yolo_vision.py`, `yamnet.py`, `audio_math.py`, `broadcaster.py`, `monitor.py`, `vision_monitor.py`, `app.js`, `install_yolo.sh`)

- **ORT tuning & shared locking (`src/ipcamera/infrastructure/yolo_vision.py`, `src/ipcamera/infrastructure/yamnet.py`, `src/ipcamera/delivery/app.py`):**
  - Configure `SessionOptions` on both `YoloOnnxDetector` and `YamnetOnnxClassifier`:
    - `opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL`
    - `opts.intra_op_num_threads = 2`
    - `opts.inter_op_num_threads = 1`
    - `opts.add_session_config_entry("session.intra_op.allow_spinning", "0")` (prevents busy-wait threads from burning CPU between frames on Pi 5).
  - Add `self._init_lock = threading.Lock()` around lazy initialization in `is_ready()` on both adapters (double-checked locking).
  - Accept optional `inference_lock: threading.Lock | None = None` in both constructors; create one shared `ai_inference_lock = threading.Lock()` in `create_app()` and pass it to both `YamnetOnnxClassifier` and `YoloOnnxDetector` so simultaneous YAMNet + YOLO runs do not oversubscribe 4 Cortex-A76 cores.
- **Fast JPEG decoding (`src/ipcamera/infrastructure/yolo_vision.py`):**
  - In `decode_gray_thumb()`: call `img.draft("L", (_MOTION_THUMB_SIZE, _MOTION_THUMB_SIZE))` before `convert("L").resize(...)` so Pillow decodes at reduced DCT resolution.
  - Add `decode_rgb_tensor(jpeg_bytes: bytes, input_size: int = _DEFAULT_INPUT_SIZE) -> npt.NDArray[np.float32]` using `img.draft("RGB", (input_size, input_size))` and skip building the redundant 64×64 grayscale thumbnail. Call `decode_rgb_tensor()` from `detect_jpeg()`.
  - Keep `decode_jpeg_for_vision()` intact for backwards compatibility and existing unit tests.
- **YOLO11n 416×416 model pin (`scripts/install_yolo.sh`, `src/ipcamera/infrastructure/yolo_vision.py`):**
  - Set `_DEFAULT_INPUT_SIZE = 416` (note: `is_ready()` already overrides `self._input_size` from `session.get_inputs()[0].shape[2]` dynamically when loaded).
  - Update `scripts/install_yolo.sh` to:
    - URL: `https://huggingface.co/vitorsalomao/yolo11n-onnx/resolve/f6e6632dd00304494343d672b093bd0e9ee99a47/yolo11n_416.onnx`
    - SHA-256: `5c1693d60aa16efe327e134301005fb3f01d8aea2e45e00fe34ba347df691d4c`
    - Output filename: `$MODELS_DIR/yolo11n.onnx` (keeps model discovery unchanged).
  - Gate during implementation: verify downloaded file tensor shapes (`input [1, 3, 416, 416]`, `output [1, 84, N]`) with `onnxruntime` before declaring Task 3 done.
- **Vectorized DSP (`src/ipcamera/application/audio_math.py`, `src/ipcamera/infrastructure/yamnet.py`):**
  - Replace the Python `array.array("h")` loop in `pcm16_to_dbfs()` with NumPy (`samples = np.frombuffer(pcm_bytes[:usable_len], dtype="<i2").astype(np.float64)`).
  - Replace fancy-index frame copying in `waveform_to_log_mel_patch()` with zero-copy `np.lib.stride_tricks.sliding_window_view(waveform, _FRAME_LEN)[::_HOP_LEN][:_NUM_FRAMES]`.
- **Throttled, leak-free, parallel WS broadcaster (`src/ipcamera/delivery/broadcaster.py`):**
  - Track background send tasks in `self._tasks: set[asyncio.Task[None]]` with `task.add_done_callback(self._tasks.discard)` (prevents GC of fire-and-forget tasks).
  - Throttle routine `publish(AudioStatusEvent)` frames to `5 Hz` (`min_audio_interval_seconds: float = 0.2`, injectable `clock: Callable[[], float] = time.monotonic`) per `camera_id`, while bypassing the throttle immediately whenever `(state, trigger_enabled, trigger_mode, manual_recording, trigger_reason, ai_label)` changes for that camera.
  - Send to all connected clients in parallel inside `_broadcast()` via `asyncio.gather(*(asyncio.wait_for(ws.send_text(payload), timeout=2.0) for ws in clients), return_exceptions=True)` and discard any client whose send timed out or raised.
- **Non-blocking clip saves (`src/ipcamera/application/monitor.py`, `src/ipcamera/application/vision_monitor.py`):**
  - Wrap `self._clip_repo.save(clip)` in `await asyncio.to_thread(self._clip_repo.save, clip)` inside both `_finalize_recording()` methods (matching `manual_recording` saves).
- **Pause hidden-tab polling (`src/ipcamera/delivery/static/app.js`):**
  - Guard the `30000 ms` interval for `loadStorageSummary()` and `loadRecentActivity()` with `if (document.hidden) return;`.
  - In `checkAllStreamsAndWakeLock()` (already bound to `visibilitychange`), refresh both summaries once when transitioning back to visible.

### 3.4 SQLite, Flash Wear, `/dev/shm` Clip Parts & Docker Cache (`sqlite_repo.py`, `segment_clips.py`, `ffmpeg_recorder.py`, `recordings_janitor.py`, `app.py`, `deploy/Dockerfile`)

- **SQLite lifecycle, PRAGMAs, index & `file_size_bytes` (`src/ipcamera/infrastructure/sqlite_repo.py`, `src/ipcamera/delivery/app.py`):**
  - Convert `_connect()` to a `@contextlib.contextmanager` wrapping `contextlib.closing(sqlite3.connect(self._db_path, timeout=10.0))` and setting `PRAGMA busy_timeout=10000;`, `PRAGMA synchronous=NORMAL;`, and `PRAGMA temp_store=MEMORY;` on every connection, committing/rolling back cleanly via `with conn:`.
  - Add index `CREATE INDEX IF NOT EXISTS idx_clips_camera_started ON clips (camera_id, started_at DESC);`.
  - Add `file_size_bytes INTEGER NOT NULL DEFAULT 0` via `PRAGMA table_info(clips)` check + `ALTER TABLE clips ADD COLUMN file_size_bytes INTEGER NOT NULL DEFAULT 0` migration in `_init_schema()`. Run a one-time backfill for rows where `file_size_bytes = 0` whose file exists on disk with size `> 0`.
  - Populate `file_size_bytes` on `save(clip)`.
  - Add `get_total_recordings_bytes(self) -> int` returning `SELECT COALESCE(SUM(file_size_bytes), 0) FROM clips`.
  - Use `file_size_bytes` directly inside `expired_clip_ids()` and `oldest_clip_ids_for_bytes()`, and replace `rec_dir.rglob("*.mp4")` in `/api/storage` with `storage.get_total_recordings_bytes()`.
  - Remove the accidental `if self._on_clip_saved is not None: self._on_clip_saved(clip)` call inside `delete()`.
- **Bounded ring buffer & zero-copy `/dev/shm` short clip parts (`src/ipcamera/infrastructure/segment_clips.py`, `src/ipcamera/infrastructure/ffmpeg_recorder.py`):**
  - Extend `prune_segments(buffer_dir: Path, keep_completed: int, *, max_bytes: int | None = DEFAULT_BUFFER_MAX_BYTES) -> None` with `DEFAULT_BUFFER_MAX_BYTES = 64 * 1024 * 1024`. Always retain at least `2` completed segments (when ≥2 exist) plus the in-progress segment.
  - Extend `BufferedRecording` with:
    - `disk_parts_dir: Path | None = None`
    - `max_shm_bytes: int = 0` (`64 * 1024 * 1024` for short clips)
    - `max_shm_seconds: float = 0.0` (`60.0` for short clips)
    - `spilled_to_disk: bool = False`
    - `shm_bytes_used: int = 0`
  - In `_start_from_buffer()`, when `segment_seconds is None` and `shutil.disk_usage(self._preroll_dir)` shows `free / total > 0.40`, allocate `parts_dir = self._preroll_dir / f".parts_{clip_id}"` and store `disk_parts_dir = cam_dir / f".{clip_id}_parts"`. Otherwise allocate `parts_dir = cam_dir / f".{clip_id}_parts"` directly.
  - In `harvest_segments(..., elapsed_seconds: float | None = None)`:
    - Before moving each finished segment, if not yet spilled and `disk_parts_dir` is set and any spill condition triggers (`segment_seconds is not None`, `shm_bytes_used + part_size > max_shm_bytes`, or `elapsed_seconds is not None and elapsed_seconds > max_shm_seconds`), spill all existing parts to `disk_parts_dir`, remove empty `/dev/shm` parts dir, switch `recording.parts_dir = recording.disk_parts_dir`, and set `recording.spilled_to_disk = True`.
    - Move via zero-copy `path.replace(dst)` when staying on `/dev/shm` (fallback to `shutil.move` on `OSError`), tracking `shm_bytes_used += part_size`.
  - In `_stop_from_buffer()`, clean up both `recording.parts_dir` and `recording.disk_parts_dir` (when set and distinct) via `await asyncio.to_thread(shutil.rmtree, ..., True)`.
  - Offload sync `shutil.rmtree`, `mkdir`, and `preroll_start_index` calls inside `start_buffer`, `stop_buffer`, and `_start_from_buffer` to `asyncio.to_thread`.
- **Startup orphan `/dev/shm` cleanup (`src/ipcamera/infrastructure/recordings_janitor.py`, `src/ipcamera/delivery/app.py`):**
  - Add `purge_orphan_preroll_dirs(self, active_camera_ids: set[str]) -> int` (age `0h`): deletes any subdirectory in `self._preroll_dir` not in `active_camera_ids` (covers crashed `.parts_<clip_id>` dirs and removed camera dirs).
  - Call once on `lifespan` startup via `await asyncio.to_thread(janitor.purge_orphan_preroll_dirs, set())` before `monitor.start_camera(cam)`.
- **Docker build layer cache (`deploy/Dockerfile`):**
  - Move `COPY scripts/install_yamnet.sh scripts/install_yolo.sh /app/scripts/` and the `RUN ... install_yamnet.sh && install_yolo.sh` step **above** `COPY --from=builder /app/src /app/src` so source-code edits do not re-download ONNX models.

---

## 4. Verification Criteria

### Automated (local, required before declaring Track B complete)

- `make check` (`uv run ruff check src tests`, `uv run mypy src`, `uv run pytest`) passes completely with zero regressions.
- `node --check src/ipcamera/delivery/static/app.js` exits `0`.
- `bash -n scripts/install_yolo.sh` exits `0`.
- `onnxruntime` smoke check confirms downloaded `yolo11n_416.onnx` input shape `[1, 3, 416, 416]` and output shape `[1, 84, N]`.
- `git status --short` shows only intended Track B edits; no commits or pushes performed.

### Live Pi 5 Verification (manual, reported explicitly as unverified until run on hardware)

- Container build caches model layers across a `src/` change.
- Idle CPU / `htop` / `vcgencmd measure_temp` / `iostat -x` with configured cameras (`audio_mode="off"` vs active, lazy proxies disabled, no background `libx264`).
- Real `hw_encoders` 1-frame probe logs `"no"` on Pi 5 VideoCore VII (no false positive).
- Triggered short clip writes to `/dev/shm/.parts_<clip_id>` first and leaves zero orphan dirs after restart.
- Memory footprint and `/dev/shm` usage stay well within tmpfs limits under multi-camera load.
- Browser live view + recordings playback + visibility-change poll pause in DevTools Network tab.
