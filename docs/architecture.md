# Architecture

Technical overview of how IPCamera is built. For what it does, see the [README](../README.md).

## System overview

```mermaid
flowchart LR
  Cam["IP cameras (RTSP / ONVIF)"] --> Relay["go2rtc relay"]
  Cam -->|"ONVIF PullPoint (SOAP 1.2)"| Onvif["OnvifPullPointClient → OnvifEventMonitorService"]
  Relay --> Browser["Web UI (MSE / HLS / WebRTC / fMP4)"]
  Relay --> Audio["FFmpeg PCM → volume + Silero VAD + YAMNet"]
  Relay --> Vision["FFmpeg low-FPS frames → motion gate → YOLO11n"]
  Relay --> Rec["FFmpeg pre-roll buffer + clip assembler"]
  Rec --> Health["CameraHealthMonitorService (passive buffer check)"]
  Audio --> App["FastAPI + SQLite"]
  Vision --> App
  Onvif --> App
  Health --> App
  Rec --> App
  App -->|"REST + WebSocket"| Browser
  App --> Notify["ntfy / Telegram / SMTP / webhook"]
```

Two processes run side by side, locally (`scripts/dev.sh`) or in one container (`deploy/entrypoint.sh`):

| Process | Role |
| --- | --- |
| **go2rtc** | Holds exactly one RTSP connection per camera stream and fans it out to browsers and to local consumers via `rtsp://127.0.0.1:8554/<camera_id>[_sub]`. |
| **FastAPI app** (uvicorn) | Web UI, REST/WebSocket API, trigger engines (audio, vision, ONVIF), camera health monitor, recorder, maintenance and notifications. Writes `go2rtc.yaml` and asks go2rtc to reload via its HTTP API when cameras change. |

Cameras therefore see a single RTSP client, no matter how many viewers or analysers are active.

## Code layout (Clean Architecture)

Dependencies point inward: `delivery → application → domain`, with `infrastructure` implementing the ports defined in `application`.

| Layer | Path | Contents |
| --- | --- | --- |
| Domain | `src/ipcamera/domain/` | `models.py` (`Camera`, audio, vision, ONVIF, storage and notification settings), `trigger.py` (`AudioTriggerDetector`), `health.py` (`CameraHealthTracker`), `onvif_events.py` (`OnvifConfig`, `OnvifEventType`, topic classifier, safe XML and SOAP-fault parsers), `audio_classes.py`, `vision_classes.py`, `exceptions.py`. No I/O. |
| Application | `src/ipcamera/application/` | Use cases and orchestration: `monitor.py` (`AudioMonitorService`), `vision_monitor.py` (`VisionMonitorService`), `onvif_monitor.py` (`OnvifEventMonitorService`), `health_monitor.py` (`CameraHealthMonitorService`), `maintenance.py` (`MaintenanceService`), `task_utils.py` (`BackgroundTaskGroup`), `audio_math.py`. `ports.py` defines narrow `Protocol` interfaces infrastructure must satisfy. |
| Infrastructure | `src/ipcamera/infrastructure/` | Adapters: `go2rtc.py` (shared `httpx` pool and config sync), `ffmpeg_audio.py`, `ffmpeg_frames.py` (`FfmpegFrameSource`), `ffmpeg_recorder.py`, `segment_clips.py`, `ffmpeg_process.py`, `clip_transcoder.py`, `onvif_client.py` (`OnvifPullPointClient`), ONNX runners (`yamnet.py`, `silero_vad.py`, `yolo_vision.py` sharing one `ai_inference_lock` with `allow_spinning=0`), `sqlite_repo.py` (WAL mode, `file_size_bytes`, `ping()`), `camera_config.py`, `recordings_janitor.py`, `notifier.py`, `network_guard.py` (SSRF guardrails), `rtsp_probe.py`, `hw_encoders.py`, `clock.py`, `settings.py`. |
| Delivery | `src/ipcamera/delivery/` | Slim composition root and middleware (`app.py`), typed `AppContext` (`context.py`), 5 `APIRouter` modules under `routers/` (`pages_auth.py`, `setup.py`, `cameras.py`, `clips.py`, `streams.py`), `auth.py`, `security.py`, throttled `AudioStatusBroadcaster` (`broadcaster.py`), Pydantic DTOs (`schemas.py`), and zero-build static web UI (`static/`, including PWA `sw.js`, `playback-compat.js`, `audio-sparkline.js`, `pip-worker.js`). |

The composition root is `create_app()` in `src/ipcamera/delivery/app.py`. Fire-and-forget notification tasks are tracked with `BackgroundTaskGroup` so exceptions are logged and pending tasks are cancelled cleanly. During shutdown (`lifespan`), `ctx.app_loop` is cleared first so no new background work is scheduled, monitors stop in order (`health_monitor` → `vision_monitor` → `onvif_monitor` → `monitor`), maintenance/probe/warm tasks cancel, and finally `clip_transcoder` and `go2rtc` close (paired with uvicorn `--timeout-graceful-shutdown 10` and Docker `stop_grace_period: 15s`).

## Media and event pipeline

### Live streaming

- The browser connects to go2rtc through the app's authenticated proxy.
- Transport preference uses adaptive fallback managed by `playback-compat.js`: `HEVC MSE → H.264 MSE → Safari HLS` (on WebKit/iOS 17.1+ ManagedMediaSource) or `fMP4` (on non-WebKit browsers).
- Grid tiles request the `_sub` stream; an expanded camera requests the main stream.
- For H.265 sources, go2rtc offers native HEVC to browsers that support it and otherwise serves the sub stream or an on-demand H.264 transcode. `hw_encoders.py` probes FFmpeg for a working hardware H.264 encoder (VideoToolbox, VAAPI, V4L2 M2M, NVENC) whose device is present, and otherwise leaves go2rtc on software encoding.

### Audio triggers

1. FFmpeg decodes the relayed audio to 16 kHz mono PCM (optionally band-passed to 300–3400 Hz for speech).
2. Each chunk yields RMS and peak dBFS, broadcast at a throttled rate to the UI for live meters and the 30s calibration sparkline (`audio-sparkline.js`) in `/settings`.
3. `AudioTriggerDetector` (pure domain state machine) applies threshold, minimum duration, cooldown, extension and maximum-duration rules.
4. When `vad_enabled` is set, optional **Silero VAD v5 ONNX** (`SileroVadOnnxDetector`) confirms human speech before triggering in `volume` mode and sharpens the `speech` class in `ai` / `ai_or_volume` mode without blocking non-speech AI classes.
5. In `ai` / `ai_or_volume` mode, windows above `ai_noise_floor_dbfs` are classified by YAMNet (ONNX, CPU). Quiet audio is never sent to the model. All ONNX runners serialize CPU inference via a shared `ai_inference_lock` with `allow_spinning=0` to prevent thread contention on Raspberry Pi 5.

### Vision triggers

1. `FfmpegFrameSource` keeps a persistent single-threaded FFmpeg reader on go2rtc's RTSP sub stream, outputting scaled (`<= 640px`) low-FPS `mpjpeg` frames instead of issuing repeated cold-start `/api/frame.jpeg` requests.
2. A NumPy frame-difference check gates further work; a still scene costs almost no CPU.
3. On motion, YOLO11n (ONNX, 416×416) runs and a detection must persist for `min_consecutive_frames` before it triggers.

### ONVIF triggers

1. `OnvifPullPointClient` is a zero-dependency SOAP 1.2 WS-BaseNotification PullPoint client over `httpx` that reuses the host and credentials from `rtsp_url` with a per-camera `onvif.port` (default `8000`).
2. Authentication uses WS-UsernameToken PasswordDigest with an unauthenticated `GetSystemDateAndTime` clock-offset sync on connect, falling back once to HTTP `DigestAuth` on HTTP `401`.
3. Event discovery calls `GetServices` and falls back to `GetCapabilities(All)`. All outbound URLs (`device_service`, `events_url`, `subscription_url`) pass SSRF validation (`network_guard.py`) plus strict same-host pinning against the camera's RTSP host, with `follow_redirects=False` and a 512 KiB streaming XML body cap. SOAP 1.2 Fault `<Subcode>` / `<Reason>` values are parsed safely into readable messages (e.g. `ActionNotSupported`, HTTP `401`).
4. `OnvifEventMonitorService` suppresses startup `PropertyOperation="Initialized"` bursts, filters events (`motion`, `person`, `pet`, `vehicle`), drives recordings via `holder="onvif"`, runs a lightweight 1s watcher task only while a recording is active (exact stop timing and countdown without waiting on the 10s `PullMessages` timeout), and reconnects with exponential backoff (`3s → 6s → 12s → 30s`).

### Camera health monitoring

1. `CameraHealthMonitorService` wraps the pure `CameraHealthTracker` domain state machine.
2. Reachability checks are passive-first: `FfmpegClipRecorder.is_buffer_fresh()` inspects whether the `/dev/shm` pre-roll buffer process is running and its newest segment is recent; only when missing or stale does it fall back to a single `go2rtc` snapshot probe.
3. Startup grace (`60s`) prevents false boot alerts, configurable offline grace (`30–600s`, default `90s`) delays offline transitions, and `2` consecutive healthy checks are required before recovery.
4. State changes push live `camera_health` events over `/ws/audio-levels`, feed SQLite-aware `/health` (`db_ok`, `cameras`, `online_cameras`, `offline_cameras`), surface badges on `/info`, and dispatch offline/recovery alerts with separate cooldown keys.

### Recording

- Per enabled camera, FFmpeg continuously writes short keyframe-aligned Matroska (`.mkv`) segments into a RAM-backed ring buffer (`/dev/shm` when available) with `-c copy` (zero audio or video re-encoding while idle).
- On a trigger, the recorder harvests the segments covering `pre_roll_seconds`, keeps recording, and concatenates them into one MP4 under `recordings/<camera_id>/` with `-c:v copy` (video is never re-encoded) and a single clean AAC audio encode pass (configurable under **Instellingen → Opname-audio** or via `IPCAM_RECORDING_AUDIO_*`). Short triggered clips keep intermediate parts in `/dev/shm` via zero-copy rename (when free space exceeds 40%, < 60s, < 64 MiB) and spill automatically to disk when exceeded.
- H.264 compatibility proxies for HEVC clips are stored under `recordings/.compat_cache` (`IPCAM_COMPAT_CACHE_DIR`). Up to the 100 most recent eligible HEVC clips (`<= 60 min`) are pre-transcoded automatically by default (`IPCAM_AUTO_WARM_PROXIES=true`, editable under **Instellingen → Opslag**); proxy mtimes mirror their source recordings so eviction drops the oldest recordings first. Missing proxies can also be backfilled manually with live progress on `/info`, and low-disk cleanup clears the cache without auto-retriggering backfill.
- Audio (`holder="audio"`), vision (`holder="vision"`), ONVIF (`holder="onvif"`), and manual triggers share one active recording per camera; a manual **Stop** always produces its own clip.
- A notification is sent only when a new recording actually starts, rate-limited by a cooldown.

### Maintenance

An hourly worker (also run at startup, with orphan pre-roll directory cleanup) enforces retention by age (`retention_days`) and total size (`max_recordings_gb`), runs automatic low-disk cleanup (`min_free_disk_pct` with hysteresis `free_disk_buffer_pct`, optional `protect_manual_recordings`, and a `3%` emergency floor for non-active clips — also triggered after each saved clip), removes database rows whose file is gone, and cleans stale temp files, pre-roll buffers and empty folders.

## Persistence

| Store | Contents |
| --- | --- |
| `cameras.yaml` (optional) | Declarative camera definitions, with `${VAR}` expansion from the environment. |
| `data/*.db` (SQLite, WAL) | Cameras and settings edited in the UI, clip index (with `file_size_bytes` and `video_codec`), session epoch, notification/storage/recording-audio settings. UI edits override YAML values for the same camera id. |
| `data/.auth_secret` | Auto-generated session signing key (mode `0600`). |
| `data/go2rtc.yaml` / `go2rtc.yaml` | Generated by the app; contains stream URLs including camera credentials. |
| `recordings/` | MP4 clips (and `.compat_cache/` for H.264 proxies). |
| `models/` | Downloaded ONNX models (YAMNet, YOLO11n, and optional Silero VAD v5). |

All of these are git-ignored.
