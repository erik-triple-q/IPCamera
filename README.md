# IPCamera

**Self-hosted live viewer and smart recorder for RTSP/ONVIF IP cameras.**
Watch all your cameras in the browser with sub-second latency, and record only what matters: clips start on sound, on recognised audio (speech, a dog, a doorbell) or on a detected person or pet. All AI runs locally. No cloud, no account, no subscription.

[![CI](../../actions/workflows/ci.yml/badge.svg)](../../actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.14+](https://img.shields.io/badge/python-3.14%2B-blue)

Runs on a Mac or Linux box for development and as a single Docker container on a small ARM64 or x86 server (a Raspberry Pi 5 works well).

## Features

### Live view

- Low-latency video in any modern browser, including iPhone and iPad (installable as a PWA).
- Grid view uses each camera's light sub stream; opening a camera switches to the full-quality main stream.
- H.265 cameras work everywhere: browsers without HEVC support automatically get the sub stream or an on-the-fly H.264 transcode (hardware-accelerated when available).

### Smart triggers

- **Volume**: record when the sound level exceeds a threshold for a minimum duration.
- **Audio AI**: record on recognised sounds: speech, cat, dog, doorbell, alarm or impact.
- **Vision AI**: record when a person, cat or dog is detected. A cheap motion check runs first, so the detector costs almost nothing while the scene is still.
- One switch per camera pauses all automatic triggers while keeping live view and manual recording.

### Recording

- Each clip includes a configurable **pre-roll**, so you see what happened *before* the trigger.
- Video is stored as-is (no re-encoding), so CPU usage stays low with several cameras.
- Low-quality camera audio (8 kHz telephone-grade) is automatically upgraded to standard AAC.
- Manual **Rec / Stop** per camera; long manual recordings are split into chunks.
- Automatic retention by age and total disk size.

### Notifications

- Alerts with an optional snapshot via **ntfy**, **Telegram**, **e-mail (SMTP)** or a **webhook**, sent only when a new recording actually starts.

### Web interface

- **Live**: camera grid with per-camera trigger controls and live audio levels.
- **Recordings**: clips grouped per camera and day, with player, download and delete.
- **Settings**: add and test cameras (codec, resolution, keyframe interval and audio quality are detected for you), tune triggers and configure notifications.
- **Info**: detected stream profiles per camera and a plain-language glossary of video and audio terms.

> The web interface is currently in **Dutch**. Translations are welcome, see [CONTRIBUTING.md](CONTRIBUTING.md).

## Compatible cameras

Any camera that offers an RTSP stream should work. Typical stream paths:

| Brand | Main stream | Sub stream |
| --- | --- | --- |
| Generic ONVIF / RTSP | `/stream1` | `/stream2` |
| Hikvision | `/Streaming/Channels/101` | `/Streaming/Channels/102` |
| Dahua / Amcrest | `/cam/realmonitor?channel=1&subtype=0` | `/cam/realmonitor?channel=1&subtype=1` |
| Reolink | `/h264Preview_01_main` | `/h264Preview_01_sub` |
| TP-Link Tapo | `/stream1` | `/stream2` |
| Foscam | `/videoMain` | `/videoSub` |
| UniFi Protect | `/s0` | `/s2` |

Use **Test connectie** on the Settings page to check a camera before saving it. For the most accurate pre-roll, set the camera's keyframe (I-frame) interval to about 2 seconds.

## Quick start

### Docker (recommended)

```bash
git clone <repository-url> ipcamera && cd ipcamera
cp .env.example .env          # set IPCAM_AUTH_USERNAME / IPCAM_AUTH_PASSWORD
cp cameras.example.yaml cameras.yaml
make deploy                   # builds and starts the container
```

Open `http://<host>:7000`, log in, and add your cameras under **Instellingen** (Settings). The image already contains the AI models.

### Local (macOS / Linux)

Requires Python 3.14+, [`uv`](https://docs.astral.sh/uv/), `ffmpeg` and [`go2rtc`](https://github.com/AlexxIT/go2rtc) (`brew install ffmpeg go2rtc`).

```bash
cp .env.example .env && cp cameras.example.yaml cameras.yaml
make install
make install-yamnet install-vad install-yolo   # optional: local AI models (~27 MB)
make run                           # go2rtc + web app on http://localhost:7000
```

## Security

IPCamera is meant for a **private network or VPN**. Change the default login before first use and do not port-forward it to the internet. Your camera addresses and passwords live only in `.env`, `cameras.yaml` and `data/`, which are git-ignored. See [SECURITY.md](SECURITY.md).

## Documentation

| Topic | Document |
| --- | --- |
| Configuration reference (`.env`, `cameras.yaml`, triggers, notifications) | [docs/configuration.md](docs/configuration.md) |
| Deployment (Docker, remote host, HTTPS, storage) | [docs/deployment.md](docs/deployment.md) |
| Architecture and media pipeline | [docs/architecture.md](docs/architecture.md) |
| Development setup and contribution guidelines | [CONTRIBUTING.md](CONTRIBUTING.md) |
| Roadmap | [docs/ROADMAP.md](docs/ROADMAP.md) |
| Changes per release | [CHANGELOG.md](CHANGELOG.md) |

## Acknowledgements

Built on [go2rtc](https://github.com/AlexxIT/go2rtc), [FFmpeg](https://ffmpeg.org/), [FastAPI](https://fastapi.tiangolo.com/), [ONNX Runtime](https://onnxruntime.ai/), [YAMNet](https://github.com/tensorflow/models/tree/master/research/audioset/yamnet), [Silero VAD](https://github.com/snakers4/silero-vad) and [Ultralytics YOLO11](https://github.com/ultralytics/ultralytics).

## License

[MIT](LICENSE). Note that the downloaded AI models have their own licenses: YAMNet is Apache-2.0, Silero VAD is MIT, Ultralytics YOLO11 is AGPL-3.0.
