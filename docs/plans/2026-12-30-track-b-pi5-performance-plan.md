# Track B — Raspberry Pi 5 Performance & Flash-Wear Optimization Implementation Plan

> **For agentic workers:** Execute this plan **inline** in the active T3 Code session (per user rule in `~/.gemini/GEMINI.md` — no background subagents). Steps use checkbox (`- [ ]`) syntax for tracking. **Do NOT run `git commit` or `git push`** unless Erik explicitly asks later.

**Goal:** Reduce Raspberry Pi 5 CPU, memory, loopback bandwidth, event-loop latency, and flash write wear across transcoding, `go2rtc` proxying, ONNX vision/audio inference, WebSocket fan-out, SQLite storage, `/dev/shm` clip assembly, and Docker caching.

**Architecture:** Apply Approach 1 from the approved Track B spec with 8 bite-sized, independently testable tasks (< 300 LOC each). Preserve Clean Architecture boundaries, Track A security controls, and all existing public contracts. Use strict Red → Green → Refactor where adding new logic/invariants and direct verification on wiring/docs.

**Tech Stack:** Python 3.14 (`uv`), FastAPI, SQLite3, `httpx`, NumPy, Pillow, ONNX Runtime (CPU), FFmpeg / `go2rtc`, vanilla JS (`app.js`), Docker, `pytest`, `ruff`, `mypy`.

**Design Spec:** [`docs/plans/2026-12-30-track-b-pi5-performance-design.md`](2026-12-30-track-b-pi5-performance-design.md)

---

## Important Codebase Pitfalls (Read Before Editing)

1. **`tests/delivery/test_api.py:921`** hardcodes `tmp_path / "data" / "compat_cache"` in `test_api_exposes_proxy_status_on_clips_and_cache_summary_on_info` → update to `tmp_path / "recordings" / ".compat_cache"` when moving the default cache directory.
2. **`tests/infrastructure/test_storage_and_go2rtc.py:60-115`** asserts raw `"rtsp://cam1/sub"` inside `parsed["streams"]["cam_front"]` → update to `"rtsp://127.0.0.1:8554/cam_front_sub"` and assert `parsed["ffmpeg"]["h264"]` contains `"-threads 2"`.
3. **`tests/infrastructure/test_storage_and_go2rtc.py:277-294`** (`test_sqlite_storage_notifies_on_clip_save_and_delete`) checks `on_clips_changed` (NOT `on_clip_saved`), so removing the accidental `_on_clip_saved(clip)` call inside `SqliteStorage.delete()` preserves this test untouched.
4. **`tests/delivery/test_api.py:976,1024`** monkeypatches `app_module.httpx.AsyncClient` for `test_hls_proxy_rejects_path_traversal_and_strips_extra_query_params` and `test_proxy_502_does_not_leak_internal_go2rtc_url` → when routing HLS proxy calls through `Go2RtcClient`, update those two tests to patch `Go2RtcClient.hls_master` / `Go2RtcClient.hls_segment` (matching the existing `Go2RtcClient.webrtc_offer` pattern).
5. **Verify `yolo11n_416.onnx` tensor shapes via `onnxruntime`** before finalizing `scripts/install_yolo.sh` — confirm input shape `[1, 3, 416, 416]` and output shape `[1, 84, N]`.
6. **`quick_update_setup_camera()` in `src/ipcamera/delivery/app.py:678`** only restarts `monitor` when `updated.enabled != cam.enabled`. Add `or updated.audio_mode != cam.audio_mode` so toggling `audio_mode` to/from `"off"` takes effect live without requiring a full restart.
7. **Check `tests/application/test_maintenance.py`** during Task 5: if any existing test writes or resizes a clip file *after* calling `store.save(clip)`, update that test setup (with explicit motivation) to create the file bytes before `save()`, because `expired_clip_ids()` and `oldest_clip_ids_for_bytes()` will read `file_size_bytes` directly from SQLite.

---

## File Map

| File | Action | Responsibility |
| --- | --- | --- |
| `src/ipcamera/infrastructure/settings.py` | Modify | Add `auto_warm_proxies: bool = False` and `compat_cache_dir: Path | None = None`. |
| `src/ipcamera/infrastructure/clip_transcoder.py` | Modify | Single shared `Semaphore(1)`, default `-threads 2`, `nice`/`ionice` helper, AAC `-c:a copy`, HLS slot release on exit, 300s idle-TTL eviction + reaper. |
| `src/ipcamera/infrastructure/ffmpeg_audio.py` | Modify | Insert `-allowed_media_types audio` before `-i` in `build_pcm_ffmpeg_command()`. |
| `src/ipcamera/application/monitor.py` | Modify | Skip `stream_pcm` when `camera.audio_mode == "off"`; offload `_clip_repo.save` to `asyncio.to_thread`. |
| `src/ipcamera/infrastructure/go2rtc.py` | Modify | Pooled `httpx.AsyncClient` (+ `close()`, `hls_master()`, `hls_segment()`), loopback `sub_name` fallback in `main_sources`, `ffmpeg.h264` `-threads 2`. |
| `src/ipcamera/infrastructure/hw_encoders.py` | Modify | Extract `find_usable_hw_encoder()` + real 1-frame FFmpeg null encode probe (VAAPI + generic). |
| `src/ipcamera/infrastructure/yolo_vision.py` | Modify | `_DEFAULT_INPUT_SIZE = 416`, ORT optimization + `allow_spinning="0"`, init lock, shared `inference_lock`, `img.draft`, `decode_rgb_tensor()`. |
| `src/ipcamera/infrastructure/yamnet.py` | Modify | ORT optimization + `allow_spinning="0"`, init lock, shared `inference_lock`, zero-copy `sliding_window_view`. |
| `scripts/install_yolo.sh` | Modify | Pin `vitorsalomao/yolo11n-onnx` `yolo11n_416.onnx` with verified SHA-256. |
| `src/ipcamera/application/audio_math.py` | Modify | NumPy vectorized `pcm16_to_dbfs()`. |
| `src/ipcamera/delivery/broadcaster.py` | Modify | 5 Hz per-camera throttle (immediate on state changes), strong `_tasks` set, parallel `asyncio.gather` + `2.0s` send timeout. |
| `src/ipcamera/application/vision_monitor.py` | Modify | Offload `_clip_repo.save` to `asyncio.to_thread`. |
| `src/ipcamera/delivery/static/app.js` | Modify | Skip 30s `/api/storage` & `/api/clips` polls when `document.hidden`; refresh once when tab becomes visible. |
| `src/ipcamera/infrastructure/sqlite_repo.py` | Modify | `contextlib.closing`, per-connection PRAGMAs, `idx_clips_camera_started`, `file_size_bytes` migration + backfill, `get_total_recordings_bytes()`, remove `_on_clip_saved` from `delete()`. |
| `src/ipcamera/infrastructure/segment_clips.py` | Modify | `prune_segments(..., max_bytes=64 MiB)` keeping ≥2 completed; `/dev/shm` zero-copy rename + auto spill to `disk_parts_dir`. |
| `src/ipcamera/infrastructure/ffmpeg_recorder.py` | Modify | Allocate `/dev/shm/.parts_<clip_id>` for short trigger clips when `>40%` free, pass `elapsed_seconds`, clean both dirs, offload sync FS calls via `to_thread`. |
| `src/ipcamera/infrastructure/recordings_janitor.py` | Modify | Add `purge_orphan_preroll_dirs(active_camera_ids)` (age 0h). |
| `src/ipcamera/delivery/app.py` | Modify | Wire `compat_cache_dir`, `auto_warm_proxies`, `go2rtc.close()`, pooled HLS proxy routes, `quick_update_setup_camera` `audio_mode` restart, shared `ai_inference_lock`, `/api/storage` SQLite sum, startup `purge_orphan_preroll_dirs`. |
| `deploy/Dockerfile` | Modify | Move model downloads above `COPY --from=builder /app/src /app/src`. |
| `docs/architecture.md`, `docs/configuration.md`, `.env.example` | Modify | Update YOLO size (`416×416`), document `IPCAM_AUTO_WARM_PROXIES` and `IPCAM_COMPAT_CACHE_DIR`. |
| `tests/infrastructure/test_clip_transcoder.py` | Modify | Test `Semaphore(1)`, HLS idle-TTL, `-threads 2`, `nice` prefix, AAC copy. |
| `tests/infrastructure/test_ffmpeg_audio.py` | Modify | Assert `-allowed_media_types audio` precedes `-i`. |
| `tests/application/test_monitor.py` | Modify | Test `audio_mode == "off"` keeps buffer without calling `stream_pcm`. |
| `tests/infrastructure/test_storage_and_go2rtc.py` | Modify | Update sub-stream loopback assertion, assert `ffmpeg.h264`, test SQLite `file_size_bytes`/backfill/sum/`_on_clip_saved` on delete. |
| `tests/infrastructure/test_hw_encoders.py` | Modify | Test `find_usable_hw_encoder()` and mocked 1-frame encode probe. |
| `tests/infrastructure/test_yolo_vision.py` | Modify | Test `decode_rgb_tensor()`, `416` default, `ORT` options & shared lock. |
| `tests/infrastructure/test_yamnet.py` | Modify | Verify `waveform_to_log_mel_patch` zero-copy shape/output & `ORT` options/lock. |
| `tests/application/test_audio_math.py` | Modify | Verify odd byte length, negative full-scale `-32768`, and multi-chunk RMS/peak. |
| `tests/delivery/test_broadcaster.py` | Create | Test 5 Hz throttle, immediate state-change bypass, parallel send & dead-client timeout pruning. |
| `tests/infrastructure/test_segment_clips.py` | Modify | Test `prune_segments` byte cap (min 2), `/dev/shm` zero-copy rename, spill by bytes/seconds/segmented. |
| `tests/infrastructure/test_recordings_janitor.py` | Modify | Test `purge_orphan_preroll_dirs()` removes age-0 orphans and `.parts_*`. |
| `tests/delivery/test_api.py` | Modify | Update compat cache path, update HLS monkeypatches to `Go2RtcClient`, test lazy warm default & `/api/storage` zero-`rglob`. |

---

### Task 1: Lazy `libx264` Transcoder, `Semaphore(1)`, HLS Idle-TTL, Priority & `recordings/.compat_cache`

**Files:**
- Modify: `src/ipcamera/infrastructure/settings.py`
- Modify: `src/ipcamera/infrastructure/clip_transcoder.py`
- Modify: `src/ipcamera/delivery/app.py` (cache dir, `auto_warm_proxies` gating)
- Modify: `tests/infrastructure/test_clip_transcoder.py`
- Modify: `tests/delivery/test_api.py:920-947`

- [ ] **Step 1: Add failing tests in `tests/infrastructure/test_clip_transcoder.py`**

Append these tests to `tests/infrastructure/test_clip_transcoder.py`:

```python
async def test_clip_transcoder_defaults_to_single_concurrent_slot(tmp_path: Path) -> None:
    transcoder = ClipTranscoder(cache_dir=tmp_path / "cache")
    assert transcoder._slots._value == 1
    await transcoder.close()


async def test_prune_idle_hls_evicts_expired_sessions_and_keeps_recent(tmp_path: Path) -> None:
    from ipcamera.infrastructure.clip_transcoder import _HLS_IDLE_TTL_SECONDS, _HlsSession

    transcoder = ClipTranscoder(cache_dir=tmp_path / "cache")
    old_dir = tmp_path / "cache" / "hls" / "old_clip"
    fresh_dir = tmp_path / "cache" / "hls" / "fresh_clip"
    old_dir.mkdir(parents=True)
    fresh_dir.mkdir(parents=True)

    async def _done_proc() -> asyncio.subprocess.Process:
        proc = await asyncio.create_subprocess_exec("true")
        await proc.wait()
        return proc

    class _NoopStderr:
        async def close(self) -> None:
            return None

    transcoder._hls_sessions["old_clip"] = _HlsSession(
        clip_id="old_clip",
        work_dir=old_dir,
        playlist_path=old_dir / "index.m3u8",
        process=await _done_proc(),
        stderr=_NoopStderr(),  # type: ignore[arg-type]
        last_access=100.0,
    )
    transcoder._hls_sessions["fresh_clip"] = _HlsSession(
        clip_id="fresh_clip",
        work_dir=fresh_dir,
        playlist_path=fresh_dir / "index.m3u8",
        process=await _done_proc(),
        stderr=_NoopStderr(),  # type: ignore[arg-type]
        last_access=100.0 + _HLS_IDLE_TTL_SECONDS - 10.0,
    )

    evicted = await transcoder.prune_idle_hls(now=100.0 + _HLS_IDLE_TTL_SECONDS + 1.0)

    assert evicted == 1
    assert "old_clip" not in transcoder._hls_sessions
    assert not old_dir.exists()
    assert "fresh_clip" in transcoder._hls_sessions
    assert fresh_dir.exists()
    await transcoder.close()


async def test_low_priority_prefix_uses_nice_and_ionice_when_available(
    monkeypatch: object,
) -> None:
    import pytest

    from ipcamera.infrastructure.clip_transcoder import _low_priority_prefix

    assert isinstance(monkeypatch, pytest.MonkeyPatch)
    monkeypatch.setattr(
        "ipcamera.infrastructure.clip_transcoder.shutil.which",
        lambda cmd: f"/usr/bin/{cmd}" if cmd in {"nice", "ionice"} else None,
    )
    assert _low_priority_prefix(True) == ["ionice", "-c", "3", "nice", "-n", "10", "ffmpeg"]
    assert _low_priority_prefix(False) == ["ffmpeg"]


async def test_audio_transcode_args_copies_aac_and_encodes_others(
    tmp_path: Path,
    monkeypatch: object,
) -> None:
    import pytest

    assert isinstance(monkeypatch, pytest.MonkeyPatch)

    async def _aac(_path: Path) -> tuple[str | None, str | None]:
        return ("hevc", "aac")

    async def _mulaw(_path: Path) -> tuple[str | None, str | None]:
        return ("hevc", "pcm_mulaw")

    monkeypatch.setattr("ipcamera.infrastructure.clip_transcoder.probe_media_codecs", _aac)
    assert await ClipTranscoder._audio_transcode_args(tmp_path / "a.mp4") == ["-c:a", "copy"]

    monkeypatch.setattr("ipcamera.infrastructure.clip_transcoder.probe_media_codecs", _mulaw)
    assert await ClipTranscoder._audio_transcode_args(tmp_path / "b.mp4") == [
        "-c:a",
        "aac",
        "-b:a",
        "96k",
    ]
```

- [ ] **Step 2: Run new tests to verify failure**

Run: `uv run pytest tests/infrastructure/test_clip_transcoder.py -v`
Expected: FAIL (`_slots._value == 2`, `prune_idle_hls` / `_low_priority_prefix` / `_audio_transcode_args` missing).

- [ ] **Step 3: Update `src/ipcamera/infrastructure/settings.py`**

Add two fields to `AppSettings` directly below `preroll_dir`:

```python
    compat_cache_dir: Path | None = None
    auto_warm_proxies: bool = False
```

- [ ] **Step 4: Update `src/ipcamera/infrastructure/clip_transcoder.py`**

1. Import `probe_media_codecs` alongside `probe_video_codec` and add constants:
```python
from ipcamera.infrastructure.ffmpeg_process import StderrTail, probe_media_codecs

_HLS_IDLE_TTL_SECONDS = 300.0
_HLS_REAPER_INTERVAL_SECONDS = 60.0
```
2. Add module helper `_low_priority_prefix(low_priority: bool) -> list[str]`:
```python
def _low_priority_prefix(low_priority: bool) -> list[str]:
    """Build ffmpeg command prefix with best-effort ionice/nice throttling."""
    if not low_priority:
        return ["ffmpeg"]
    prefix: list[str] = []
    if shutil.which("ionice") is not None:
        prefix.extend(["ionice", "-c", "3"])
    if shutil.which("nice") is not None:
        prefix.extend(["nice", "-n", _NICE_PRIORITY])
    prefix.append("ffmpeg")
    return prefix
```
3. Extend `_HlsSession` with `holds_slot: bool = False` and `wait_task: asyncio.Task[None] | None = None`, and initialize `self._hls_reaper_task: asyncio.Task[None] | None = None` in `ClipTranscoder.__init__(..., max_concurrent: int = 1, ...)`.
4. Add `@staticmethod async def _audio_transcode_args(source: Path) -> list[str]`:
```python
    @staticmethod
    async def _audio_transcode_args(source: Path) -> list[str]:
        _, audio_codec = await probe_media_codecs(source)
        if audio_codec == "aac":
            return ["-c:a", "copy"]
        return ["-c:a", "aac", "-b:a", "96k"]
```
5. In `ensure_h264` and `_transcode`: default `effective_threads = threads or _BACKGROUND_THREADS`, use `*_low_priority_prefix(low_priority)` and `*(await self._audio_transcode_args(source))`.
6. In `stream_h264`: use `*_low_priority_prefix(True)`, `*self._video_encode_args(threads=_BACKGROUND_THREADS)`, and `*(await self._audio_transcode_args(source))` inside `async with self._slots:`.
7. In `ensure_hls_playlist`:
   - Call `await self.prune_idle_hls()` before checking/creating sessions.
   - Before spawning FFmpeg for a new session, `await self._slots.acquire()` and mark `holds_slot = True` (release in `except BaseException:` if spawn fails).
   - Spawn with `*_low_priority_prefix(True)`, `*self._video_encode_args(threads=_BACKGROUND_THREADS)`, `*(await self._audio_transcode_args(source))`.
   - Attach `session.wait_task = asyncio.create_task(self._release_hls_slot_on_exit(session), name=f"hls-slot-{clip_id}")`:
```python
    async def _release_hls_slot_on_exit(self, session: _HlsSession) -> None:
        with contextlib.suppress(ProcessLookupError, asyncio.CancelledError):
            await session.process.wait()
        if session.holds_slot:
            session.holds_slot = False
            self._slots.release()
```
   - Ensure `_stop_hls_session()` cancels `session.wait_task` (if not current task), kills `session.process` if running, awaits `wait()`, releases `self._slots` if `session.holds_slot` is still `True` (setting it `False`), closes stderr, and removes `session.work_dir`.
   - Ensure `self._hls_reaper_task` is started lazily when creating a session (if `None` or done), loops every `_HLS_REAPER_INTERVAL_SECONDS` calling `await self.prune_idle_hls()` while `self._hls_sessions` is non-empty, and exits when empty. Cancel it in `close()`.
8. Add `async def prune_idle_hls(self, *, now: float | None = None) -> int`:
```python
    async def prune_idle_hls(self, *, now: float | None = None) -> int:
        """Stop and remove HLS sessions idle longer than ``_HLS_IDLE_TTL_SECONDS``."""
        current = time.monotonic() if now is None else now
        async with self._hls_lock:
            expired = [
                cid
                for cid, session in self._hls_sessions.items()
                if current - session.last_access >= _HLS_IDLE_TTL_SECONDS
            ]
        for cid in expired:
            await self._stop_hls_session(cid)
        return len(expired)
```

- [ ] **Step 5: Wire `compat_cache_dir` and `auto_warm_proxies` in `src/ipcamera/delivery/app.py` and update `tests/delivery/test_api.py`**

In `src/ipcamera/delivery/app.py`:
- Replace `clip_transcoder = ClipTranscoder(cache_dir=cfg.data_dir / "compat_cache")` with:
```python
    compat_cache_dir = cfg.compat_cache_dir or (cfg.recordings_dir / ".compat_cache")
    clip_transcoder = ClipTranscoder(cache_dir=compat_cache_dir)
```
- In `_schedule_post_clip_work`:
```python
    def _schedule_post_clip_work(file_path: Path, clip_id: str, duration_seconds: float) -> None:
        if cfg.auto_warm_proxies:
            clip_transcoder.schedule_warm(file_path, clip_id, duration_seconds=duration_seconds)
```
- In `lifespan`, wrap `warm_task = asyncio.create_task(_warm_recent_hevc(), ...)` in `if cfg.auto_warm_proxies:`.

In `tests/delivery/test_api.py:921`:
- Update `cache_dir = tmp_path / "data" / "compat_cache"` to `cache_dir = tmp_path / "recordings" / ".compat_cache"` (pitfall #1: default compat cache moved out of `data/`).
- Add a focused test verifying `AppSettings(auth_secret="a" * 32).auto_warm_proxies is False`.

- [ ] **Step 6: Verify Task 1**

Run: `uv run pytest tests/infrastructure/test_clip_transcoder.py tests/delivery/test_api.py -k "transcod or hls or proxy or warm" -v && uv run ruff check src tests && uv run mypy src`
Expected: PASS, 0 ruff errors, 0 mypy errors.

---

### Task 2: Loopback Audio Demux, `audio_mode=="off"` Skip, Pooled `Go2RtcClient` & Real HW Encoder Probe

**Files:**
- Modify: `src/ipcamera/infrastructure/ffmpeg_audio.py`
- Modify: `src/ipcamera/application/monitor.py`
- Modify: `src/ipcamera/infrastructure/go2rtc.py`
- Modify: `src/ipcamera/infrastructure/hw_encoders.py`
- Modify: `src/ipcamera/delivery/app.py` (pooled HLS routes, `go2rtc.close()`, `quick_update_setup_camera`)
- Modify: `tests/infrastructure/test_ffmpeg_audio.py`
- Modify: `tests/application/test_monitor.py`
- Modify: `tests/infrastructure/test_storage_and_go2rtc.py`
- Modify: `tests/infrastructure/test_hw_encoders.py`
- Modify: `tests/delivery/test_api.py:949-1035`

- [ ] **Step 1: Add failing tests**

1. In `tests/infrastructure/test_ffmpeg_audio.py`:
```python
def test_build_pcm_command_requests_only_audio_media_before_input() -> None:
    cmd = build_pcm_ffmpeg_command("rtsp://127.0.0.1:8554/cam1", speech_bandpass=False)
    media_idx = cmd.index("-allowed_media_types")
    input_idx = cmd.index("-i")
    assert cmd[media_idx + 1] == "audio"
    assert media_idx < input_idx
```
2. In `tests/application/test_monitor.py`: add test asserting that a camera with `audio_mode="off"` calls `recorder.start_buffer(...)`, does **not** call `audio_source.stream_pcm(...)`, and stops the buffer cleanly on `stop_camera(...)`.
3. In `tests/infrastructure/test_hw_encoders.py`:
```python
def test_find_usable_hw_encoder_returns_encoder_name() -> None:
    from ipcamera.infrastructure.hw_encoders import find_usable_hw_encoder

    assert (
        find_usable_hw_encoder(_ENCODERS, platform="darwin", device_exists=lambda _: False)
        == "h264_videotoolbox"
    )
    linux = "\n".join(line for line in _ENCODERS.splitlines() if "videotoolbox" not in line)
    assert (
        find_usable_hw_encoder(
            linux, platform="linux", device_exists=lambda p: p == "/dev/dri/renderD128"
        )
        == "h264_vaapi"
    )
    assert (
        find_usable_hw_encoder(linux, platform="linux", device_exists=lambda _: False) is None
    )


async def test_detect_hardware_encoding_rejects_encoder_when_null_encode_fails(
    monkeypatch: object,
) -> None:
    import pytest

    from ipcamera.infrastructure.hw_encoders import _build_probe_encode_cmd, detect_hardware_encoding

    assert isinstance(monkeypatch, pytest.MonkeyPatch)
    vaapi_cmd = _build_probe_encode_cmd("h264_vaapi")
    assert "-vaapi_device" in vaapi_cmd
    assert "/dev/dri/renderD128" in vaapi_cmd
    assert "format=nv12,hwupload" in vaapi_cmd

    calls: list[tuple[str, ...]] = []

    class _FakeProc:
        def __init__(self, rc: int, out: bytes = b"") -> None:
            self.returncode = rc
            self._out = out

        async def communicate(self) -> tuple[bytes, bytes]:
            return self._out, b""

        def kill(self) -> None:
            return None

    async def _fake_exec(*cmd: str, **_kwargs: object) -> _FakeProc:
        calls.append(cmd)
        if "-encoders" in cmd:
            return _FakeProc(0, _ENCODERS.encode())
        return _FakeProc(1, b"")

    monkeypatch.setattr("ipcamera.infrastructure.hw_encoders.asyncio.create_subprocess_exec", _fake_exec)
    monkeypatch.setattr("ipcamera.infrastructure.hw_encoders.sys.platform", "darwin")

    assert await detect_hardware_encoding() is False
    assert any("-frames:v" in c for c in calls)
```
4. In `tests/infrastructure/test_storage_and_go2rtc.py:60-115` (pitfall #2): update expected `cam_front` fallback from `"rtsp://cam1/sub"` to `"rtsp://127.0.0.1:8554/cam_front_sub"`, and assert `parsed["ffmpeg"]["h264"] == "-codec:v libx264 -g:v 30 -preset:v ultrafast -tune:v zerolatency -threads 2"`.

- [ ] **Step 2: Run targeted tests to verify failures**

Run: `uv run pytest tests/infrastructure/test_ffmpeg_audio.py tests/infrastructure/test_hw_encoders.py tests/infrastructure/test_storage_and_go2rtc.py -k "audio or hw_encoder or go2rtc" -v`
Expected: FAIL on the new assertions.

- [ ] **Step 3: Implement `ffmpeg_audio.py`, `monitor.py`, `go2rtc.py`, `hw_encoders.py`**

1. **`src/ipcamera/infrastructure/ffmpeg_audio.py`**: insert `"-allowed_media_types", "audio"` before `"-i"` in `build_pcm_ffmpeg_command()`:
```python
def build_pcm_ffmpeg_command(rtsp_url: str, *, speech_bandpass: bool = False) -> list[str]:
    """Build ffmpeg arguments to decode an RTSP audio stream to 16 kHz mono PCM16."""
    input_args = rtsp_input_args(rtsp_url)
    input_idx = input_args.index("-i")
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        *input_args[:input_idx],
        "-allowed_media_types",
        "audio",
        *input_args[input_idx:],
        "-vn",
    ]
    if speech_bandpass:
        cmd.extend(["-af", _SPEECH_BANDPASS_FILTER])
    cmd.extend(["-ac", "1", "-ar", "16000", "-f", "s16le", "pipe:1"])
    return cmd
```
2. **`src/ipcamera/application/monitor.py`**: in `_run_camera_loop()`, right after `await self._recorder.start_buffer(...)`:
```python
            cam = self._cameras.get(camera_id)
            if cam is not None and cam.audio_mode == "off":
                await asyncio.Event().wait()
                return
```
3. **`src/ipcamera/infrastructure/go2rtc.py`**:
   - Change `_camera_streams(cam: Camera, hardware_encoding: bool, rtsp_port: int = 8554)` so `main_sources` uses `f"rtsp://127.0.0.1:{rtsp_port}/{sub_name}"`.
   - Pass `rtsp_port` from `build_go2rtc_config_yaml()` and add:
```python
    payload: dict[str, Any] = {
        "api": {"listen": "127.0.0.1:1984"},
        "rtsp": {"listen": f"127.0.0.1:{rtsp_port}"},
        "webrtc": {"listen": ":8555"},
        "ffmpeg": {
            "h264": "-codec:v libx264 -g:v 30 -preset:v ultrafast -tune:v zerolatency -threads 2"
        },
        "streams": streams,
    }
```
   - Add pooled `self._client: httpx.AsyncClient | None = None`, `_get_client()`, and `async def close(self) -> None`:
```python
    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                limits=httpx.Limits(max_keepalive_connections=16, max_connections=32),
            )
        return self._client

    async def close(self) -> None:
        """Close the reusable HTTP client pool."""
        if self._client is not None:
            client, self._client = self._client, None
            if not client.is_closed:
                await client.aclose()
```
   - Reuse `self._get_client()` with explicit per-call `timeout=...` in `sync_streams` (`5.0`), `webrtc_offer` (`10.0`), `fetch_snapshot` (`3.0`), and add:
```python
    async def hls_master(self, stream_name: str) -> httpx.Response:
        """Fetch the HLS master playlist for a stream via the pooled client."""
        resp = await self._get_client().get(
            "/api/stream.m3u8",
            params={"src": stream_name},
            timeout=35.0,
        )
        resp.raise_for_status()
        return resp

    async def hls_segment(self, subpath: str, params: dict[str, str]) -> httpx.Response:
        """Fetch an HLS playlist or segment via the pooled client."""
        resp = await self._get_client().get(
            f"/api/hls/{subpath}",
            params=params,
            timeout=35.0,
        )
        resp.raise_for_status()
        return resp
```
4. **`src/ipcamera/infrastructure/hw_encoders.py`**:
```python
def find_usable_hw_encoder(
    encoders_output: str,
    platform: str,
    device_exists: Callable[[str], bool],
) -> str | None:
    """Return the first listed hardware H.264 encoder whose platform and device exist."""
    listed = {parts[1] for line in encoders_output.splitlines() if len(parts := line.split()) >= 2}
    for encoder, (required_platform, device) in _HW_ENCODERS.items():
        if encoder not in listed or not platform.startswith(required_platform):
            continue
        if device is None or device_exists(device):
            return encoder
    return None


def has_usable_hw_encoder(
    encoders_output: str,
    platform: str,
    device_exists: Callable[[str], bool],
) -> bool:
    """Return True when ffmpeg lists a hardware H.264 encoder whose device is present."""
    return find_usable_hw_encoder(encoders_output, platform, device_exists) is not None


def _build_probe_encode_cmd(encoder: str) -> list[str]:
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error"]
    if encoder == "h264_vaapi":
        cmd.extend(["-vaapi_device", "/dev/dri/renderD128"])
    cmd.extend(["-f", "lavfi", "-i", "color=c=black:s=160x120:d=0.1"])
    if encoder == "h264_vaapi":
        cmd.extend(["-vf", "format=nv12,hwupload"])
    cmd.extend(["-frames:v", "1", "-c:v", encoder, "-f", "null", "-"])
    return cmd
```
In `detect_hardware_encoding()`, look up `encoder = find_usable_hw_encoder(...)`. If `encoder is None`, return `False`. Otherwise spawn `_build_probe_encode_cmd(encoder)` with `timeout=5.0` (killing on `TimeoutError`), log the result, and return `proc.returncode == 0`.

- [ ] **Step 4: Wire `go2rtc` in `src/ipcamera/delivery/app.py` and update `tests/delivery/test_api.py`**

1. In `lifespan` `finally:`, add `await go2rtc.close()`.
2. In `quick_update_setup_camera()`, change `if updated.enabled != cam.enabled:` to `if updated.enabled != cam.enabled or updated.audio_mode != cam.audio_mode:` (pitfall #6).
3. In `hls_master()` and `hls_segment()`, replace `async with httpx.AsyncClient(...) as client:` with `resp = await go2rtc.hls_master(browser_stream_name(cam, quality))` and `resp = await go2rtc.hls_segment(subpath, params)`.
4. In `tests/delivery/test_api.py` (pitfall #4): update `test_hls_proxy_rejects_path_traversal_and_strips_extra_query_params` to monkeypatch `app_module.Go2RtcClient.hls_segment` and `test_proxy_502_does_not_leak_internal_go2rtc_url` to monkeypatch `Go2RtcClient.hls_master` and `Go2RtcClient.hls_segment` alongside `webrtc_offer` (keep `app_module.httpx.AsyncClient` patch only for `/api/stream/cam_front`).

- [ ] **Step 5: Verify Task 2**

Run: `uv run pytest tests/infrastructure/test_ffmpeg_audio.py tests/application/test_monitor.py tests/infrastructure/test_storage_and_go2rtc.py tests/infrastructure/test_hw_encoders.py tests/delivery/test_api.py -v && uv run ruff check src tests && uv run mypy src`
Expected: PASS, 0 ruff errors, 0 mypy errors.

---

### Task 3: ORT Tuning, Shared Inference Lock, DCT JPEG Decode & `yolo11n_416.onnx`

**Files:**
- Modify: `src/ipcamera/infrastructure/yolo_vision.py`
- Modify: `src/ipcamera/infrastructure/yamnet.py`
- Modify: `scripts/install_yolo.sh`
- Modify: `src/ipcamera/delivery/app.py`
- Modify: `tests/infrastructure/test_yolo_vision.py`
- Modify: `tests/infrastructure/test_yamnet.py`

- [ ] **Step 1: Add failing tests in `tests/infrastructure/test_yolo_vision.py`**

```python
def test_decode_rgb_tensor_produces_contiguous_nchw_float32() -> None:
    from ipcamera.infrastructure.yolo_vision import _DEFAULT_INPUT_SIZE, decode_rgb_tensor

    assert _DEFAULT_INPUT_SIZE == 416
    img = Image.new("RGB", (1280, 720), color=(64, 128, 192))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")

    tensor = decode_rgb_tensor(buf.getvalue(), input_size=416)
    assert tensor.shape == (1, 3, 416, 416)
    assert tensor.dtype == np.float32
    assert tensor.flags["C_CONTIGUOUS"]
    assert 0.0 <= float(tensor.min()) <= float(tensor.max()) <= 1.0


def test_ort_session_options_disable_spinning_and_enable_all_optimizations(
    tmp_path: Path,
    monkeypatch: object,
) -> None:
    import sys
    import types

    import pytest

    assert isinstance(monkeypatch, pytest.MonkeyPatch)
    model_file = tmp_path / "yolo11n.onnx"
    model_file.write_bytes(b"fake")
    captured: dict[str, object] = {}

    class _FakeGraphOpt:
        ORT_ENABLE_ALL = 99

    class _FakeOpts:
        def __init__(self) -> None:
            self.entries: dict[str, str] = {}
            captured["opts"] = self

        def add_session_config_entry(self, key: str, value: str) -> None:
            self.entries[key] = value

    class _FakeInput:
        name = "images"
        shape = [1, 3, 416, 416]

    class _FakeSession:
        def __init__(self, _path: str, sess_options: _FakeOpts, providers: list[str]) -> None:
            captured["providers"] = providers

        def get_inputs(self) -> list[_FakeInput]:
            return [_FakeInput()]

    fake_ort = types.SimpleNamespace(
        GraphOptimizationLevel=_FakeGraphOpt,
        SessionOptions=_FakeOpts,
        InferenceSession=_FakeSession,
    )
    monkeypatch.setitem(sys.modules, "onnxruntime", fake_ort)

    detector = YoloOnnxDetector(tmp_path)
    assert detector.is_ready() is True
    opts = captured["opts"]
    assert getattr(opts, "graph_optimization_level") == 99
    assert getattr(opts, "intra_op_num_threads") == 2
    assert getattr(opts, "inter_op_num_threads") == 1
    assert getattr(opts, "entries")["session.intra_op.allow_spinning"] == "0"
```

- [ ] **Step 2: Run targeted tests to verify failures**

Run: `uv run pytest tests/infrastructure/test_yolo_vision.py -v`
Expected: FAIL (`_DEFAULT_INPUT_SIZE == 320`, `decode_rgb_tensor` missing).

- [ ] **Step 3: Update `yolo_vision.py`, `yamnet.py`, and `app.py`**

1. **`src/ipcamera/infrastructure/yolo_vision.py`**:
   - Import `threading` and change `_DEFAULT_INPUT_SIZE = 416`.
   - In `decode_gray_thumb()`:
```python
def decode_gray_thumb(jpeg_bytes: bytes) -> npt.NDArray[np.uint8]:
    """Decode JPEG bytes into a 64x64 uint8 grayscale thumbnail for motion gating."""
    with Image.open(io.BytesIO(jpeg_bytes)) as img:
        img.draft("L", (_MOTION_THUMB_SIZE, _MOTION_THUMB_SIZE))
        gray = img.convert("L").resize(
            (_MOTION_THUMB_SIZE, _MOTION_THUMB_SIZE),
            Image.Resampling.BILINEAR,
        )
    return np.asarray(gray, dtype=np.uint8)


def decode_rgb_tensor(
    jpeg_bytes: bytes,
    input_size: int = _DEFAULT_INPUT_SIZE,
) -> npt.NDArray[np.float32]:
    """Decode JPEG into a contiguous (1, 3, H, W) float32 RGB tensor with DCT prescaling."""
    with Image.open(io.BytesIO(jpeg_bytes)) as img:
        img.draft("RGB", (input_size, input_size))
        resized = img.convert("RGB").resize((input_size, input_size), Image.Resampling.BILINEAR)
    arr = np.asarray(resized, dtype=np.float32) / 255.0
    tensor = np.transpose(arr, (2, 0, 1))[np.newaxis, :, :, :]
    return np.ascontiguousarray(tensor)
```
   - Keep `decode_jpeg_for_vision()` untouched.
   - In `YoloOnnxDetector.__init__(self, models_dir: Path, input_size: int = _DEFAULT_INPUT_SIZE, *, inference_lock: threading.Lock | None = None)`:
     - Add `self._init_lock = threading.Lock()` and `self._inference_lock = inference_lock`.
   - In `is_ready()`: wrap lazy session creation inside `with self._init_lock:` (re-checking `if self._session is not None: return True`), set:
```python
        opts = ort.SessionOptions()
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        opts.intra_op_num_threads = 2
        opts.inter_op_num_threads = 1
        opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
```
   - In `detect_jpeg()`: call `tensor = decode_rgb_tensor(jpeg_bytes, input_size=self._input_size)` and run `self._session.run(...)` inside `with self._inference_lock:` when `self._inference_lock is not None`.
2. **`src/ipcamera/infrastructure/yamnet.py`**:
   - Import `threading` and add `*, inference_lock: threading.Lock | None = None` to `YamnetOnnxClassifier.__init__` plus `self._init_lock = threading.Lock()`.
   - Apply identical `SessionOptions` (`ORT_ENABLE_ALL`, `intra_op_num_threads = 2`, `inter_op_num_threads = 1`, `session.intra_op.allow_spinning = "0"`) inside `with self._init_lock:` in `is_ready()`.
   - Run `self._session.run(...)` inside `with self._inference_lock:` when `self._inference_lock is not None`.
3. **`src/ipcamera/delivery/app.py`**: create `ai_inference_lock = threading.Lock()` in `create_app()` and pass `inference_lock=ai_inference_lock` to both `YamnetOnnxClassifier` and `YoloOnnxDetector`.

- [ ] **Step 4: Verify `yolo11n_416.onnx` tensor shapes BEFORE replacing `scripts/install_yolo.sh` (pitfall #5)**

Run (downloading to a temp path and removing afterward, NOT touching `models/`):
```bash
tmp_onnx="$(mktemp -t yolo416.XXXXXX.onnx)" && trap 'rm -f "$tmp_onnx"' EXIT \
  && curl -fsSL "https://huggingface.co/vitorsalomao/yolo11n-onnx/resolve/f6e6632dd00304494343d672b093bd0e9ee99a47/yolo11n_416.onnx" -o "$tmp_onnx" \
  && echo "5c1693d60aa16efe327e134301005fb3f01d8aea2e45e00fe34ba347df691d4c  $tmp_onnx" | shasum -a 256 -c - \
  && uv run python -c "import onnxruntime as ort; s = ort.InferenceSession('$tmp_onnx', providers=['CPUExecutionProvider']); print('in:', [(i.name, i.shape) for i in s.get_inputs()]); print('out:', [(o.name, o.shape) for o in s.get_outputs()])"
```
Expected: SHA-256 `OK`, input shape `[1, 3, 416, 416]`, output shape `[1, 84, N]`. (Stop and report if shape differs!)

- [ ] **Step 5: Update `scripts/install_yolo.sh`**

```bash
ONNX_URL="https://huggingface.co/vitorsalomao/yolo11n-onnx/resolve/f6e6632dd00304494343d672b093bd0e9ee99a47/yolo11n_416.onnx"
ONNX_SHA256="5c1693d60aa16efe327e134301005fb3f01d8aea2e45e00fe34ba347df691d4c"

echo "Downloading YOLO11n (416x416) ONNX model to $MODELS_DIR..."
```

- [ ] **Step 6: Verify Task 3**

Run: `bash -n scripts/install_yolo.sh && uv run pytest tests/infrastructure/test_yolo_vision.py tests/infrastructure/test_yamnet.py -v && uv run ruff check src tests && uv run mypy src`
Expected: PASS, 0 ruff errors, 0 mypy errors.

---

### Task 4: Vectorized DSP, 5 Hz Parallel WS Broadcaster, `to_thread` Saves & Hidden-Tab Polling

**Files:**
- Modify: `src/ipcamera/application/audio_math.py`
- Modify: `src/ipcamera/infrastructure/yamnet.py`
- Modify: `src/ipcamera/delivery/broadcaster.py`
- Modify: `src/ipcamera/application/monitor.py`
- Modify: `src/ipcamera/application/vision_monitor.py`
- Modify: `src/ipcamera/delivery/static/app.js`
- Modify: `tests/application/test_audio_math.py`
- Modify: `tests/infrastructure/test_yamnet.py`
- Create: `tests/delivery/test_broadcaster.py`

- [ ] **Step 1: Add failing tests (`test_audio_math.py`, `test_yamnet.py`, `test_broadcaster.py`)**

1. In `tests/application/test_audio_math.py`:
```python
def test_odd_length_and_negative_full_scale_pcm16() -> None:
    pcm = struct.pack("<2h", -32768, 0) + b"\x7f"
    rms, peak = pcm16_to_dbfs(pcm)
    assert peak == 0.0
    assert -3.1 < rms < -2.9
```
2. In `tests/infrastructure/test_yamnet.py`:
```python
def test_waveform_to_log_mel_patch_matches_reference_shape_and_values() -> None:
    from ipcamera.infrastructure.yamnet import waveform_to_log_mel_patch

    rng = np.random.default_rng(7)
    waveform = rng.uniform(-0.5, 0.5, size=15600).astype(np.float32)
    patch = waveform_to_log_mel_patch(waveform)
    assert patch.shape == (1, 1, 96, 64)
    assert patch.dtype == np.float32
    assert np.isfinite(patch).all()
```
3. Create `tests/delivery/test_broadcaster.py`:
```python
"""Tests for throttled, parallel, leak-free WebSocket broadcasting."""

import asyncio
import json
from datetime import UTC, datetime

from ipcamera.application.monitor import AudioStatusEvent
from ipcamera.delivery.broadcaster import AudioStatusBroadcaster
from ipcamera.domain.trigger import TriggerState


class _FakeWebSocket:
    def __init__(self, *, hang: bool = False) -> None:
        self.messages: list[str] = []
        self.accepted = False
        self._hang = hang

    async def accept(self) -> None:
        self.accepted = True

    async def close(self, code: int = 1000) -> None:
        return None

    async def send_text(self, payload: str) -> None:
        if self._hang:
            await asyncio.sleep(10.0)
        self.messages.append(payload)


def _event(
    ts_sec: int,
    *,
    rms: float = -40.0,
    state: TriggerState = TriggerState.IDLE,
    ai_label: str | None = None,
) -> AudioStatusEvent:
    return AudioStatusEvent(
        camera_id="cam1",
        timestamp=datetime(2026, 12, 30, 0, 0, ts_sec, tzinfo=UTC),
        rms_dbfs=rms,
        peak_dbfs=rms + 2.0,
        state=state,
        threshold_dbfs=-35.0,
        ai_label=ai_label,
    )


async def test_broadcaster_throttles_routine_audio_to_5hz_but_sends_state_changes() -> None:
    now = [10.0]
    broadcaster = AudioStatusBroadcaster(
        min_audio_interval_seconds=0.2,
        clock=lambda: now[0],
    )
    ws = _FakeWebSocket()
    await broadcaster.connect(ws)  # type: ignore[arg-type]

    broadcaster.publish(_event(0, rms=-42.0))
    now[0] = 10.05
    broadcaster.publish(_event(1, rms=-41.0))  # throttled
    now[0] = 10.10
    broadcaster.publish(_event(2, state=TriggerState.RECORDING))  # state change -> immediate
    now[0] = 10.15
    broadcaster.publish(_event(3, state=TriggerState.RECORDING, ai_label="Dog"))  # label change
    now[0] = 10.36
    broadcaster.publish(_event(4, state=TriggerState.RECORDING, ai_label="Dog"))  # >= 0.2s -> sent

    await asyncio.gather(*list(broadcaster._tasks))
    decoded = [json.loads(m) for m in ws.messages]
    assert len(decoded) == 4
    assert [d["rms_dbfs"] for d in decoded] == [-42.0, -40.0, -40.0, -40.0]
    assert decoded[2]["ai_label"] == "Dog"


async def test_broadcaster_drops_stalled_client_without_blocking_healthy_client() -> None:
    broadcaster = AudioStatusBroadcaster(send_timeout_seconds=0.05)
    slow = _FakeWebSocket(hang=True)
    fast = _FakeWebSocket(hang=False)
    await broadcaster.connect(slow)  # type: ignore[arg-type]
    await broadcaster.connect(fast)  # type: ignore[arg-type]

    broadcaster.publish(_event(0))
    await asyncio.wait_for(asyncio.gather(*list(broadcaster._tasks)), timeout=1.0)

    assert len(fast.messages) == 1
    assert slow not in broadcaster._clients  # type: ignore[comparison-overlap]
    assert fast in broadcaster._clients  # type: ignore[comparison-overlap]
```

- [ ] **Step 2: Run `test_broadcaster.py` to verify failure**

Run: `uv run pytest tests/delivery/test_broadcaster.py -v`
Expected: FAIL (`TypeError: AudioStatusBroadcaster.__init__() got an unexpected keyword argument ...`).

- [ ] **Step 3: Implement changes**

1. **`src/ipcamera/application/audio_math.py`**:
```python
"""Pure PCM16 audio level calculations in dBFS."""

import math

import numpy as np

_INT16_MAX = 32768.0
_MIN_DBFS = -90.0


def pcm16_to_dbfs(pcm_bytes: bytes) -> tuple[float, float]:
    """Compute (rms_dbfs, peak_dbfs) from signed 16-bit little-endian PCM bytes."""
    usable_len = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if usable_len == 0:
        return _MIN_DBFS, _MIN_DBFS

    samples = np.frombuffer(pcm_bytes[:usable_len], dtype="<i2").astype(np.float64)
    rms = float(np.sqrt(np.mean(samples * samples)))
    peak = float(np.max(np.abs(samples)))
    rms_dbfs = max(_MIN_DBFS, 20.0 * math.log10(rms / _INT16_MAX)) if rms > 0.0 else _MIN_DBFS
    peak_dbfs = max(_MIN_DBFS, 20.0 * math.log10(peak / _INT16_MAX)) if peak > 0.0 else _MIN_DBFS
    return round(rms_dbfs, 2), round(peak_dbfs, 2)
```
2. **`src/ipcamera/infrastructure/yamnet.py`** in `waveform_to_log_mel_patch()`:
```python
def waveform_to_log_mel_patch(waveform: npt.NDArray[np.float32]) -> npt.NDArray[np.float32]:
    """Compute a (1, 1, 96, 64) Log-Mel spectrogram patch matching YAMNet ONNX."""
    views = np.lib.stride_tricks.sliding_window_view(waveform, _FRAME_LEN)[::_HOP_LEN][:_NUM_FRAMES]
    frames = views * _HANN_WINDOW
    mag = np.abs(np.fft.rfft(frames, n=_N_FFT)).astype(np.float32)
    mel = mag @ _MEL_FILTERBANK
    log_mel = np.log(mel + _LOG_OFFSET).astype(np.float32)
    return log_mel[np.newaxis, np.newaxis, :, :]
```
3. **`src/ipcamera/delivery/broadcaster.py`**:
   - Add `min_audio_interval_seconds: float = 0.2`, `send_timeout_seconds: float = 2.0`, `clock: Callable[[], float] = time.monotonic` to `__init__`.
   - Maintain `self._tasks: set[asyncio.Task[None]] = set()`, `self._last_audio_sent: dict[str, tuple[float, tuple[object, ...]]] = {}`.
   - Extract `_spawn(self, payload: str) -> None` creating task with `task.add_done_callback(self._tasks.discard)`.
   - In `publish()`: compare signature `(event.state, event.trigger_enabled, event.trigger_mode, event.manual_recording, event.trigger_reason, event.ai_label)`; skip if signature matches previous and `now - prev_ts < self._min_audio_interval_seconds`.
   - In `_broadcast()`: send in parallel via `asyncio.gather(*(asyncio.wait_for(ws.send_text(payload), timeout=self._send_timeout_seconds) for ws in clients), return_exceptions=True)`, discarding any client whose result `isinstance(result, BaseException)`.
4. **`src/ipcamera/application/monitor.py`** and **`src/ipcamera/application/vision_monitor.py`**: in `_finalize_recording()`, replace `self._clip_repo.save(clip)` with `await asyncio.to_thread(self._clip_repo.save, clip)`.
5. **`src/ipcamera/delivery/static/app.js`**:
   - In `checkAllStreamsAndWakeLock()`: if `!document.hidden`, call `loadStorageSummary()` and `loadRecentActivity()`.
   - In the `30000` `setInterval`:
```javascript
setInterval(() => {
  if (document.hidden) return;
  loadStorageSummary();
  loadRecentActivity();
}, 30000);
```

- [ ] **Step 4: Verify Task 4**

Run: `node --check src/ipcamera/delivery/static/app.js && uv run pytest tests/application/test_audio_math.py tests/infrastructure/test_yamnet.py tests/delivery/test_broadcaster.py tests/application/test_monitor.py tests/application/test_vision_monitor.py -v && uv run ruff check src tests && uv run mypy src`
Expected: PASS, 0 syntax/ruff/mypy errors.

---

### Task 5: SQLite Lifecycle, PRAGMAs, Composite Index, `file_size_bytes` & Zero-`rglob` `/api/storage`

**Files:**
- Modify: `src/ipcamera/infrastructure/sqlite_repo.py`
- Modify: `src/ipcamera/delivery/app.py` (`/api/storage`)
- Modify: `tests/infrastructure/test_storage_and_go2rtc.py`
- Modify: `tests/application/test_maintenance.py` (only if any test writes file bytes after `save()`)

- [ ] **Step 1: Add failing tests in `tests/infrastructure/test_storage_and_go2rtc.py`**

```python
def test_sqlite_tracks_file_size_bytes_backfills_legacy_rows_and_sums_total(
    tmp_path: Path,
) -> None:
    import sqlite3

    db_path = tmp_path / "legacy.db"
    clip_file = tmp_path / "legacy.mp4"
    clip_file.write_bytes(b"a" * 4096)

    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE clips (
            id TEXT PRIMARY KEY,
            camera_id TEXT NOT NULL,
            started_at TEXT NOT NULL,
            duration_seconds REAL NOT NULL,
            peak_dbfs REAL NOT NULL,
            file_path TEXT NOT NULL,
            trigger_reason TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "INSERT INTO clips VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("leg1", "cam1", "2026-12-01T10:00:00+00:00", 12.0, -20.0, str(clip_file), "audio"),
    )
    conn.commit()
    conn.close()

    store = SqliteStorage(db_path)
    assert store.get_total_recordings_bytes() == 4096

    second = tmp_path / "second.mp4"
    second.write_bytes(b"b" * 1024)
    store.save(
        RecordingClip(
            id="c2",
            camera_id="cam1",
            started_at=datetime(2026, 12, 2, 10, 0, 0, tzinfo=UTC),
            duration_seconds=5.0,
            peak_dbfs=-18.0,
            file_path=second,
        )
    )
    assert store.get_total_recordings_bytes() == 5120


def test_sqlite_delete_does_not_invoke_on_clip_saved(tmp_path: Path) -> None:
    saved_events: list[str] = []
    store = SqliteStorage(
        tmp_path / "no_save_on_del.db",
        on_clip_saved=lambda clip: saved_events.append(clip.id),
    )
    clip_file = tmp_path / "c1.mp4"
    clip_file.write_bytes(b"mp4")
    store.save(
        RecordingClip(
            id="c1",
            camera_id="cam_front",
            started_at=datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC),
            duration_seconds=10.0,
            peak_dbfs=-20.0,
            file_path=clip_file,
        )
    )
    saved_events.clear()
    store.delete("c1")
    assert saved_events == []
```

- [ ] **Step 2: Run new tests to verify failure**

Run: `uv run pytest tests/infrastructure/test_storage_and_go2rtc.py -k "backfills or on_clip_saved" -v`
Expected: FAIL (`get_total_recordings_bytes` missing, `saved_events == ["c1"]`).

- [ ] **Step 3: Implement `sqlite_repo.py` and `/api/storage` in `app.py`**

In `src/ipcamera/infrastructure/sqlite_repo.py`:
1. Import `Iterator` from `collections.abc` and convert `_connect()`:
```python
    @contextlib.contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with contextlib.closing(sqlite3.connect(self._db_path, timeout=10.0)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout=10000;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA temp_store=MEMORY;")
            with conn:
                yield conn
```
2. In `_init_schema()`:
   - Add `file_size_bytes INTEGER NOT NULL DEFAULT 0` to `CREATE TABLE IF NOT EXISTS clips (...)` and `CREATE INDEX IF NOT EXISTS idx_clips_camera_started ON clips (camera_id, started_at DESC);`.
   - After `executescript`, migrate legacy DBs and backfill:
```python
            cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(clips)").fetchall()}
            if "file_size_bytes" not in cols:
                conn.execute(
                    "ALTER TABLE clips ADD COLUMN file_size_bytes INTEGER NOT NULL DEFAULT 0"
                )
            zero_rows = conn.execute(
                "SELECT id, file_path FROM clips WHERE file_size_bytes = 0"
            ).fetchall()
            for row in zero_rows:
                size = self._file_size(Path(str(row["file_path"])))
                if size > 0:
                    conn.execute(
                        "UPDATE clips SET file_size_bytes = ? WHERE id = ?",
                        (size, str(row["id"])),
                    )
```
3. In `save()`: compute `file_size_bytes = self._file_size(clip.file_path)` and insert it into `clips`.
4. In `delete()`: remove `if self._on_clip_saved is not None: self._on_clip_saved(clip)` (pitfall #3: `on_clips_changed` stays).
5. In `expired_clip_ids()` and `oldest_clip_ids_for_bytes()`: select `file_size_bytes` from `clips` and use `int(row["file_size_bytes"])` directly instead of calling `self._file_size(...)`.
6. Add:
```python
    def get_total_recordings_bytes(self) -> int:
        """Return total persisted clip size in bytes from SQLite without walking disk."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(file_size_bytes), 0) AS total_bytes FROM clips"
            ).fetchone()
        return int(row["total_bytes"]) if row is not None else 0
```
7. In `src/ipcamera/delivery/app.py` inside `get_storage_summary()` (`_collect`): replace the `rec_dir.rglob("*.mp4")` comprehension with `rec_bytes = storage.get_total_recordings_bytes()`.

- [ ] **Step 4: Verify Task 5**

Run: `uv run pytest tests/infrastructure/test_storage_and_go2rtc.py tests/application/test_maintenance.py tests/delivery/test_api.py -v && uv run ruff check src tests && uv run mypy src`
Expected: PASS, 0 ruff errors, 0 mypy errors. (If any `test_maintenance.py` test fails solely because it writes file bytes after `store.save()`, fix its arrange order and document explicitly per pitfall #7.)

---

### Task 6: Zero-Copy `/dev/shm` Short Clip Parts, Bounded Ring Buffer & Orphan Startup Cleanup

**Files:**
- Modify: `src/ipcamera/infrastructure/segment_clips.py`
- Modify: `src/ipcamera/infrastructure/ffmpeg_recorder.py`
- Modify: `src/ipcamera/infrastructure/recordings_janitor.py`
- Modify: `src/ipcamera/delivery/app.py` (startup orphan purge)
- Modify: `tests/infrastructure/test_segment_clips.py`
- Modify: `tests/infrastructure/test_recordings_janitor.py`

- [ ] **Step 1: Add failing tests**

1. In `tests/infrastructure/test_segment_clips.py`:
```python
def test_prune_segments_enforces_max_bytes_while_keeping_two_completed(tmp_path: Path) -> None:
    buffer_dir = tmp_path / "buf"
    buffer_dir.mkdir(parents=True)
    for idx in range(5):
        (buffer_dir / f"seg_{idx:08d}.mkv").write_bytes(b"x" * 100)

    prune_segments(buffer_dir, keep_completed=10, max_bytes=150)

    # Always keeps at least 2 completed segments (2, 3) plus in-progress (4).
    assert sorted(p.name for p in buffer_dir.iterdir()) == [
        "seg_00000002.mkv",
        "seg_00000003.mkv",
        "seg_00000004.mkv",
    ]


def test_harvest_spills_shm_parts_to_disk_when_max_bytes_exceeded(tmp_path: Path) -> None:
    buffer_dir = tmp_path / "shm" / "cam1"
    shm_parts = tmp_path / "shm" / ".parts_clip1"
    disk_parts = tmp_path / "recordings" / "cam1" / ".clip1_parts"
    buffer_dir.mkdir(parents=True)
    shm_parts.mkdir(parents=True)
    for idx in range(3):
        (buffer_dir / f"seg_{idx:08d}.mkv").write_bytes(b"x" * 60)

    recording = BufferedRecording(
        clip_id="clip1",
        started_at=datetime(2026, 12, 30, 0, 0, 0, tzinfo=UTC),
        trigger_reason="audio",
        final_path=tmp_path / "recordings" / "cam1" / "clip1.mp4",
        parts_dir=shm_parts,
        disk_parts_dir=disk_parts,
        next_index=0,
        max_shm_bytes=100,
        max_shm_seconds=60.0,
    )

    harvest_segments(buffer_dir, recording, include_newest=False, elapsed_seconds=4.0)

    assert recording.spilled_to_disk is True
    assert recording.parts_dir == disk_parts
    assert len(recording.parts) == 2
    assert all(p.parent == disk_parts and p.is_file() for p in recording.parts)
    assert not shm_parts.exists()
```
2. In `tests/infrastructure/test_recordings_janitor.py`:
```python
def test_purge_orphan_preroll_dirs_removes_age_zero_orphans_and_parts(tmp_path: Path) -> None:
    preroll = tmp_path / "preroll"
    for name in ("cam1", "removed_cam", ".parts_20261230_000000_audio_12345678"):
        (preroll / name).mkdir(parents=True)

    removed = _janitor(tmp_path).purge_orphan_preroll_dirs(active_camera_ids={"cam1"})

    assert removed == 2
    assert sorted(p.name for p in preroll.iterdir()) == ["cam1"]
```

- [ ] **Step 2: Run new tests to verify failure**

Run: `uv run pytest tests/infrastructure/test_segment_clips.py tests/infrastructure/test_recordings_janitor.py -k "max_bytes or spills or purge_orphan" -v`
Expected: FAIL.

- [ ] **Step 3: Implement `segment_clips.py`, `ffmpeg_recorder.py`, `recordings_janitor.py`, and startup call in `app.py`**

1. **`src/ipcamera/infrastructure/segment_clips.py`**:
   - Add `DEFAULT_BUFFER_MAX_BYTES = 64 * 1024 * 1024` and `DEFAULT_SHM_PARTS_MAX_BYTES = 64 * 1024 * 1024`, `DEFAULT_SHM_PARTS_MAX_SECONDS = 60.0`, `DEFAULT_SHM_MIN_FREE_RATIO = 0.40`.
   - Extend `BufferedRecording`:
```python
    disk_parts_dir: Path | None = None
    max_shm_bytes: int = 0
    max_shm_seconds: float = 0.0
    spilled_to_disk: bool = False
    shm_bytes_used: int = 0
```
   - Add helper `_spill_to_disk(recording: BufferedRecording) -> None`:
```python
def _spill_to_disk(recording: BufferedRecording) -> None:
    if recording.spilled_to_disk or recording.disk_parts_dir is None:
        return
    old_dir = recording.parts_dir
    recording.disk_parts_dir.mkdir(parents=True, exist_ok=True)
    moved: list[Path] = []
    for part in recording.parts:
        dst = recording.disk_parts_dir / part.name
        shutil.move(part, dst)
        moved.append(dst)
    recording.parts = moved
    recording.parts_dir = recording.disk_parts_dir
    recording.spilled_to_disk = True
    shutil.rmtree(old_dir, ignore_errors=True)
```
   - Update `harvest_segments(buffer_dir: Path, recording: BufferedRecording, *, include_newest: bool, elapsed_seconds: float | None = None) -> None`:
     - Before moving each non-empty segment: check `should_spill = (not recording.spilled_to_disk and recording.disk_parts_dir is not None and (recording.segment_seconds is not None or (recording.max_shm_bytes > 0 and recording.shm_bytes_used + size > recording.max_shm_bytes) or (recording.max_shm_seconds > 0 and elapsed_seconds is not None and elapsed_seconds > recording.max_shm_seconds)))`. Call `_spill_to_disk(recording)` if `should_spill`.
     - Move via `path.replace(dst)` (fallback to `shutil.move(path, dst)` on `OSError`). If `not recording.spilled_to_disk and recording.disk_parts_dir is not None`, add `size` to `recording.shm_bytes_used`.
   - Update `prune_segments(buffer_dir: Path, keep_completed: int, *, max_bytes: int | None = DEFAULT_BUFFER_MAX_BYTES) -> None`:
```python
def prune_segments(
    buffer_dir: Path,
    keep_completed: int,
    *,
    max_bytes: int | None = DEFAULT_BUFFER_MAX_BYTES,
) -> None:
    """Delete old completed segments by count and byte cap; keep at least 2 and in-progress."""
    completed = list_segments(buffer_dir)[:-1]
    keep_floor = min(2, len(completed))
    target_keep = max(keep_floor, keep_completed)
    stale_count = max(0, len(completed) - target_keep)
    for _, path in completed[:stale_count]:
        path.unlink(missing_ok=True)
    if max_bytes is None:
        return
    remaining = completed[stale_count:]
    sizes: list[tuple[Path, int]] = []
    for _, path in remaining:
        try:
            sizes.append((path, path.stat().st_size))
        except FileNotFoundError:
            sizes.append((path, 0))
    total = sum(size for _, size in sizes)
    idx = 0
    while len(sizes) - idx > 2 and total > max_bytes:
        path, size = sizes[idx]
        path.unlink(missing_ok=True)
        total -= size
        idx += 1
```
2. **`src/ipcamera/infrastructure/ffmpeg_recorder.py`**:
   - Helper `_shm_has_headroom(preroll_dir: Path) -> bool`: returns `True` when `preroll_dir.is_dir()` and `usage.total > 0 and (usage.free / usage.total) > DEFAULT_SHM_MIN_FREE_RATIO`.
   - In `_start_from_buffer()`:
     - Offload `preroll_start_index`, `shutil.rmtree`, `mkdir`, and `_shm_has_headroom` via `await asyncio.to_thread(...)`.
     - If `segment_seconds is None` and headroom is available, set `parts_dir = self._preroll_dir / f".parts_{clip_id}"`, `disk_parts_dir = cam_dir / f".{clip_id}_parts"`, `max_shm_bytes = DEFAULT_SHM_PARTS_MAX_BYTES`, `max_shm_seconds = DEFAULT_SHM_PARTS_MAX_SECONDS`. Otherwise `parts_dir = cam_dir / f".{clip_id}_parts"`, `disk_parts_dir = None`.
   - In `_harvest()` / `_harvest_sync()`: compute `elapsed = (self._clock.now() - buf.recording.started_at).total_seconds()` when `buf.recording is not None` and pass `elapsed_seconds=elapsed` to `harvest_segments(...)`.
   - In `start_buffer()` and `stop_buffer()`: offload `shutil.rmtree` and `mkdir` to `await asyncio.to_thread(...)`.
   - In `_stop_from_buffer()`: remove `recording.parts_dir` AND `recording.disk_parts_dir` (when set and different) via `await asyncio.to_thread(shutil.rmtree, ..., True)`.
3. **`src/ipcamera/infrastructure/recordings_janitor.py`**:
```python
    def purge_orphan_preroll_dirs(self, active_camera_ids: set[str]) -> int:
        """Remove all preroll subdirectories (including crashed .parts_* dirs) not active."""
        if not self._preroll_dir.is_dir():
            return 0
        removed = 0
        for entry in self._preroll_dir.iterdir():
            if entry.is_dir() and entry.name not in active_camera_ids:
                shutil.rmtree(entry, ignore_errors=True)
                removed += 1
        return removed
```
4. **`src/ipcamera/delivery/app.py`**: in `lifespan`, right before `for cam in cameras: monitor.start_camera(cam)`:
```python
            await asyncio.to_thread(janitor.purge_orphan_preroll_dirs, set())
```

- [ ] **Step 4: Verify Task 6**

Run: `uv run pytest tests/infrastructure/test_segment_clips.py tests/infrastructure/test_recordings_janitor.py tests/infrastructure/test_preroll.py -v && uv run ruff check src tests && uv run mypy src`
Expected: PASS, 0 ruff errors, 0 mypy errors.

---

### Task 7: Docker Layer Caching & Documentation Sync

**Files:**
- Modify: `deploy/Dockerfile`
- Modify: `docs/architecture.md`
- Modify: `docs/configuration.md`
- Modify: `.env.example`

- [ ] **Step 1: Reorder ONNX model layer in `deploy/Dockerfile`**

Move `COPY scripts/install_yamnet.sh scripts/install_yolo.sh /app/scripts/` and its `RUN` block **above** `COPY --from=builder /app/src /app/src`:

```dockerfile
WORKDIR /app
COPY scripts/install_yamnet.sh scripts/install_yolo.sh /app/scripts/
RUN chmod +x /app/scripts/install_yamnet.sh /app/scripts/install_yolo.sh \
    && /app/scripts/install_yamnet.sh /app/models \
    && /app/scripts/install_yolo.sh /app/models
COPY --from=builder /app/.venv /app/.venv
COPY --from=builder /app/src /app/src
```

- [ ] **Step 2: Sync `docs/architecture.md`, `docs/configuration.md`, and `.env.example`**

- `docs/architecture.md`:
  - Update `YOLO11n (ONNX, 320×320)` → `YOLO11n (ONNX, 416×416)`.
  - Mention lazy/on-demand HEVC→H.264 compat cache under `recordings/.compat_cache` and zero-copy `/dev/shm` short clip parts with automatic disk spill.
- `docs/configuration.md`:
  - Add rows to the Environment variables table:
    - `| \`IPCAM_COMPAT_CACHE_DIR\` | \`<recordings_dir>/.compat_cache\` | Directory for on-demand H.264 compatibility proxies for HEVC clips. |`
    - `| \`IPCAM_AUTO_WARM_PROXIES\` | \`false\` | When \`true\`, pre-transcode new and recent HEVC clips in the background (increases CPU and flash wear on Raspberry Pi). |`
- `.env.example`:
  - Add commented defaults right below `IPCAM_PREROLL_DIR`:
```bash
# On-demand HEVC -> H.264 compat cache; defaults to <recordings_dir>/.compat_cache.
# IPCAM_COMPAT_CACHE_DIR=recordings/.compat_cache
# Background HEVC proxy pre-warming (false recommended on Raspberry Pi 5).
# IPCAM_AUTO_WARM_PROXIES=false
```

- [ ] **Step 3: Sanity-check docs & Dockerfile**

Run: `grep -n "320×320\|320x320" docs/architecture.md docs/configuration.md .env.example || true`
Expected: zero matches.

---

### Task 8: Final Verification (No Commit)

- [ ] **Step 1: Run full project check**

Run: `make check`
Expected: `ruff check src tests` (`All checks passed!`), `mypy src` (`Success: no issues found`), `pytest` all tests passing.

- [ ] **Step 2: Run syntax & hygiene checks**

Run:
```bash
node --check src/ipcamera/delivery/static/app.js \
  && bash -n scripts/install_yolo.sh \
  && git status --short \
  && git diff --stat
```
Expected: all checks exit `0`; only Track B files modified (plus `tests/delivery/test_broadcaster.py` untracked); zero commits created.

- [ ] **Step 3: Summarize results and unverified live Pi 5 checks**

Report exact test/lint/typecheck outputs and explicitly list what still requires live Pi 5 / browser verification (Docker layer cache timing, `htop`/thermals/`iostat -x` under load, real Pi 5 VideoCore VII HW encoder probe returning `"no"`, `/dev/shm` usage & orphan purge across container restart, DevTools visibility-change polling).
