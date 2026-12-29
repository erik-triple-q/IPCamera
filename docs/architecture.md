# Architecture

Technical overview of how IPCamera is built. For what it does, see the [README](../README.md).

## System overview

```mermaid
flowchart LR
  Cam["IP cameras (RTSP)"] --> Relay["go2rtc relay"]
  Relay --> Browser["Web UI (MSE / HLS / WebRTC)"]
  Relay --> Audio["FFmpeg PCM → volume + YAMNet"]
  Relay --> Vision["JPEG snapshots → motion gate → YOLO11n"]
  Relay --> Rec["FFmpeg pre-roll buffer + clip assembler"]
  Audio --> App["FastAPI + SQLite"]
  Vision --> App
  Rec --> App
  App -->|REST + WebSocket| Browser
  App --> Notify["ntfy / Telegram / SMTP / webhook"]
```

Two processes run side by side, locally (`scripts/dev.sh`) or in one container (`deploy/entrypoint.sh`):

| Process | Role |
| --- | --- |
| **go2rtc** | Holds exactly one RTSP connection per camera stream and fans it out to browsers and to local consumers via `rtsp://127.0.0.1:8554/<camera_id>[_sub]`. |
| **FastAPI app** (uvicorn) | Web UI, REST/WebSocket API, trigger engines, recorder, maintenance and notifications. Writes `go2rtc.yaml` and asks go2rtc to reload via its HTTP API when cameras change. |

Cameras therefore see a single client, no matter how many viewers or analysers are active.

## Code layout (Clean Architecture)

Dependencies point inward: `delivery → application → domain`, with `infrastructure` implementing the ports defined in `application`.

| Layer | Path | Contents |
| --- | --- | --- |
| Domain | `src/ipcamera/domain/` | `Camera`, trigger and vision configuration, `AudioTriggerDetector` state machine, audio/vision class taxonomies, domain exceptions. No I/O. |
| Application | `src/ipcamera/application/` | Use cases and orchestration: audio monitor, vision monitor, maintenance, audio math. `ports.py` defines the `Protocol`s infrastructure must satisfy. |
| Infrastructure | `src/ipcamera/infrastructure/` | Adapters: go2rtc client and config writer, FFmpeg audio reader and recorder, segment/clip assembly, ONNX classifiers, SQLite storage, YAML camera repository, notifier, RTSP probe, hardware-encoder detection, settings. |
| Delivery | `src/ipcamera/delivery/` | FastAPI app factory, auth, WebSocket broadcaster, request/response schemas and the static web UI (vanilla JS, no build step). |

The composition root is `create_app()` in `src/ipcamera/delivery/app.py`.

## Media pipeline

### Live streaming

- The browser connects to go2rtc through the app's authenticated proxy.
- Transport preference: MSE over WebSocket (ManagedMediaSource on iOS 17.1+), falling back to HLS.
- Grid tiles request the `_sub` stream; an expanded camera requests the main stream.
- For H.265 sources, go2rtc offers native HEVC to browsers that support it and otherwise serves the sub stream or an on-demand H.264 transcode. `hw_encoders.py` probes FFmpeg for a working hardware H.264 encoder (VideoToolbox, VAAPI, V4L2 M2M, NVENC) whose device is present, and otherwise leaves go2rtc on software encoding.

### Audio triggers

1. FFmpeg decodes the relayed audio to 16 kHz mono PCM (optionally band-passed to 300–3400 Hz for speech).
2. Each chunk yields RMS and peak dBFS, which are broadcast to the UI for live meters.
3. `AudioTriggerDetector` (pure domain state machine) applies threshold, minimum duration, cooldown, extension and maximum-duration rules.
4. In `ai` / `ai_or_volume` mode, windows above `ai_noise_floor_dbfs` are classified by YAMNet (ONNX, CPU). Quiet audio is never sent to the model.

### Vision triggers

1. The vision monitor fetches JPEG frames from go2rtc's sub stream at `poll_interval_seconds`.
2. A NumPy frame-difference check gates further work; a still scene costs almost no CPU.
3. On motion, YOLO11n (ONNX, 416×416) runs and a detection must persist for `min_consecutive_frames` before it triggers.

### Recording

- Per enabled camera, FFmpeg continuously writes short keyframe-aligned Matroska (`.mkv`) segments into a RAM-backed ring buffer (`/dev/shm` when available) with `-c copy` (zero audio or video re-encoding while idle).
- On a trigger, the recorder harvests the segments covering `pre_roll_seconds`, keeps recording, and concatenates them into one MP4 under `recordings/<camera_id>/` with `-c:v copy` (video is never re-encoded) and a single clean AAC audio encode pass (configurable under **Instellingen → Opname-audio** or via `IPCAM_RECORDING_AUDIO_*`). Short triggered clips keep intermediate parts in `/dev/shm` via zero-copy rename (when free space exceeds 40%, < 60s, < 64 MiB) and spill automatically to disk when exceeded.
- On-demand H.264 compatibility proxies for HEVC clips are stored under `recordings/.compat_cache` (`IPCAM_COMPAT_CACHE_DIR`) and are built lazily by default (`IPCAM_AUTO_WARM_PROXIES=false`).
- Audio, vision and manual triggers share one active recording per camera; a manual **Stop** always produces its own clip.
- A notification is sent only when a new recording actually starts, rate-limited by a cooldown.

### Maintenance

An hourly worker (also at startup) enforces retention by age and total size, removes database rows whose file is gone, and cleans temp files, stale pre-roll buffers and empty folders.

## Persistence

| Store | Contents |
| --- | --- |
| `cameras.yaml` (optional) | Declarative camera definitions, with `${VAR}` expansion from the environment. |
| `data/*.db` (SQLite) | Cameras and settings edited in the UI, clip index, notification settings. UI edits override YAML values for the same camera id. |
| `data/.auth_secret` | Auto-generated session signing key (mode `0600`). |
| `data/go2rtc.yaml` / `go2rtc.yaml` | Generated by the app; contains stream URLs including camera credentials. |
| `recordings/` | MP4 clips. |
| `models/` | Downloaded ONNX models. |

All of these are git-ignored.
