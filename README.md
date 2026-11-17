# IPCamera

Web viewer and audio-triggered recorder for IP cameras (**Reolink RLC-520A**, **Foscam X5**, and any RTSP/ONVIF camera), built for local macOS development and **Raspberry Pi 5 (ARM64)** deployment.

## Features
- **Low-latency WebRTC live view** via `go2rtc` (single RTSP connection per camera).
- **Custom audio-level trigger** (dBFS threshold, minimum sound duration, configurable recording duration e.g. 30s, cooldown, and extend-on-retrigger).
- **Zero-transcode MP4 recording** (`ffmpeg -c:v copy -c:a aac`) for minimal CPU usage on Raspberry Pi 5.
- **Live dashboard** with real-time dBFS meter, runtime trigger configuration, and clip playback.

## Local Development (macOS)

1. Copy the example config files and fill in your camera IP and credentials:
   ```bash
   cp .env.example .env
   cp cameras.example.yaml cameras.yaml
   ```
2. Install Python dependencies (`uv`, Python 3.14+):
   ```bash
   make install
   ```
3. Install `go2rtc` (e.g. `brew install go2rtc` or download the macOS binary) and start it:
   ```bash
   go2rtc -config go2rtc.yaml
   ```
4. Start the web app:
   ```bash
   make run
   ```
   Open `http://localhost:8000` in your browser.

5. Run linter, type checker, and test suite:
   ```bash
   make check
   ```

## Raspberry Pi 5 Deployment (Docker / ARM64)

1. Ensure `.env` and `cameras.yaml` are configured on the Pi (point `IPCAM_RECORDINGS_DIR` or the `./recordings` volume to an SSD/NVMe if desired).
2. Build and start:
   ```bash
   docker compose -f deploy/docker-compose.yml up -d --build
   ```

## Roadmap

See [docs/ROADMAP.md](docs/ROADMAP.md) for the sprint-based action list and priorities.
