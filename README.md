# IPCamera

Self-hosted web viewer and smart recorder for **any RTSP/ONVIF IP camera**, built for local macOS/Linux development and **Docker / Raspberry Pi 5 (ARM64)** deployment.

## Features
- **Low-latency Live View**: MSE-over-WebSocket (ManagedMediaSource on iOS 17.1+, HLS fallback) via `go2rtc`. Grid tiles use the sub stream, an expanded/fullscreen camera the main stream. go2rtc picks a source per viewer: native H.264/H.265 where the browser supports it, otherwise the sub stream or an on-demand H.264 transcode (hardware encoder when one is detected).
- **Audio & AI Sound Triggers**: Configurable dBFS volume threshold and/or local **YAMNet ONNX** audio classification (`speech`, `cat`, `dog`, `doorbell`, `alarm`, `impact`).
- **Local Vision Object Detection**: Motion-gated **YOLO11n ONNX** detection (`person`, `cat`, `dog`) using lightweight substream snapshots.
- **Pre-Roll & Smart MP4 Recording**: Triggered clips are assembled from keyframe-aligned segments of the rolling pre-roll buffer (no freeze at the pre-roll join), zero-transcode video (`-c:v copy`) with automatic per-camera audio optimization (`auto` copies clean AAC ≥ 16 kHz and resamples 8 kHz G.711/PCM streams to 48 kHz AAC 128 kbps with `aresample=async=1`), plus manual `Rec`/`Stop` and an hourly maintenance worker (also at startup) that applies retention, removes clip records whose file is gone, and cleans leftover temp files, stale pre-roll buffers and empty folders. Audio, vision and manual triggers share one recording per camera; a manual `Stop` always yields its own clip. New clips are stored under `recordings/<camera_id>/` (older clips keep their original folder).
- **Master Trigger Toggle**: Pause/resume all automatic triggers per camera from the Live header while keeping live video and manual recording available.
- **Notifications**: Alerts with optional snapshot via **Telegram**, **ntfy**, **SMTP Email**, and **Webhooks** (sent only when a new recording actually starts).
- **Web Management UI**:
  - **Live**: clean camera grid with per-camera trigger toggle, collapsible trigger/audio tools, and quick clip links.
  - **Recordings**: collapsible per-camera clip list with full-viewport player, download, and optimistic delete.
  - **Settings**: 2-column master-detail configuration for cameras (including custom location `title` and per-camera `audio_mode`), RTSP connection testing (codec, resolution, fps, keyframe interval with advice, and audio quality), audio/vision triggers, and notification channels.
  - **Info** (`/info`): live per-camera detected stream/audio profiles, system components, and a plain-language glossary of video/audio terms.

## Architecture

```mermaid
flowchart LR
  Cam["IP Cameras (RTSP)"] --> Relay["go2rtc Relay"]
  Relay --> Browser["Web UI (MSE / HLS)"]
  Relay --> Audio["FFmpeg PCM + YAMNet"]
  Relay --> Vision["Snapshots + YOLO11n"]
  Relay --> Rec["FFmpeg Clip Recorder (MP4)"]
  Audio --> App["FastAPI + SQLite"]
  Vision --> App
  Rec --> App
  App --> Browser
```

## Quick Start (Local Development)

### Prerequisites
- Python **3.14+** and [`uv`](https://docs.astral.sh/uv/)
- `ffmpeg` and `go2rtc` installed on `PATH` (e.g. `brew install ffmpeg go2rtc` on macOS)

### Setup
1. Copy the example configuration files:
   ```bash
   cp .env.example .env
   cp cameras.example.yaml cameras.yaml
   ```
2. Edit `.env` to set your login credentials (`IPCAM_AUTH_USERNAME`, `IPCAM_AUTH_PASSWORD`) and optional camera environment variables.
   > **Security:** Always change the default login (`admin` / `ipcamera`) in `.env` before exposing the app on your network. See [SECURITY.md](SECURITY.md) for deployment guidelines.
   > **Note:** `.env`, `cameras.yaml`, `go2rtc.yaml`, `data/`, and `recordings/` are in `.gitignore` so your local credentials and footage are never committed.
3. Install Python dependencies:
   ```bash
   make install
   ```
4. *(Optional)* Download the local ONNX AI models into `models/`:
   ```bash
   make install-yamnet   # ~15 MB audio classifier
   make install-yolo     # ~10 MB vision detector
   ```
5. Start `go2rtc` and the web app:
   ```bash
   make run
   ```
   Open `http://localhost:7000` (or the `IPCAM_PORT` configured in `.env`). You can add, test, and configure any RTSP camera directly from the **Instellingen** (`/settings`) page.

6. Run linter, type checker, and test suite:
   ```bash
   make check
   ```
7. *(Optional)* Probe the audio codec and sample rate of your configured cameras:
   ```bash
   make probe-audio
   ```

## Connecting Any IP Camera (RTSP Examples)

Every IP camera with an RTSP stream works with IPCamera. You can configure cameras either in `/settings` (stored in SQLite) or declaratively in `cameras.yaml`:

| Camera / Brand | Typical Main Stream Path | Typical Substream Path |
|---|---|---|
| Generic ONVIF / RTSP | `/stream1` | `/stream2` |
| Hikvision | `/Streaming/Channels/101` | `/Streaming/Channels/102` |
| Dahua / Amcrest | `/cam/realmonitor?channel=1&subtype=0` | `/cam/realmonitor?channel=1&subtype=1` |
| Reolink | `/h264Preview_01_main` | `/h264Preview_01_sub` |
| TP-Link Tapo | `/stream1` | `/stream2` |
| Foscam | `/videoMain` | `/videoSub` |
| UniFi Protect (RTSPS/RTSP) | `/s0` | `/s2` |

> **Tip:** Use the **Test connectie** button in `/settings` to verify credentials and see the detected codec and keyframe interval. H.265/HEVC is recorded natively; browsers without HEVC support get the sub stream or an automatic H.264 transcode (live and clip playback). Set the camera's I-frame interval to about 2 s for an accurate pre-roll.

## Docker / Raspberry Pi 5 Deployment

1. Copy `.env.example` to `.env` (and optionally `cameras.example.yaml` to `cameras.yaml`) on the target host.
2. Build and start the container:
   ```bash
   make deploy
   ```
   Or deploy from your workstation over SSH:
   ```bash
   PI_HOST=user@your-pi-host make deploy-pi
   ```
   The image is based on Debian trixie (ffmpeg 7.1) with a pinned, checksum-verified go2rtc, installs dependencies from `uv.lock`, runs as non-root user `ipcam` (uid 1000, so `recordings/` and `data/` must be writable by uid 1000), restarts go2rtc if it exits, and reports `healthy` only when both the web app and go2rtc respond.
3. *(Optional)* Expose over HTTPS on your Tailnet using Tailscale Serve:
   ```bash
   make tailscale
   ```

## Roadmap

See [docs/ROADMAP.md](docs/ROADMAP.md) for the sprint-based action list and priorities.

## License

Released under the [MIT License](LICENSE).
