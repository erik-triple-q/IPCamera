# IPCamera Roadmap & Action List

Sprint-based action backlog sorted by priority (`P0` critical, `P1` high, `P2` medium, `P3` nice-to-have).
**Rule:** Active and upcoming sprints stay at the top; completed sprints move to the bottom.

---

## Sprint 2 — Audio Intelligence & Mobile UX (Next)

- [x] `P1` **Local Real-Time AI Audio Classification (YAMNet ONNX)** — Run YAMNet (`onnxruntime`, CPU-only, ~15 MB) on 16 kHz PCM windows gated behind `ai_noise_floor_dbfs` (0% extra CPU when quiet). Support mutually exclusive `TriggerMode` (`off`, `volume`, `ai`, `ai_or_volume` peak fallback), per-camera class filters (`Speech`, `Cat`, `Dog`, `Doorbell`, `Alarm`, `Impact`) + confidence threshold, live detected label + % in the card header, and clip tagging in `/recordings`.
- [x] `P1` **Local Vision Object Detection (`YOLO11n` ONNX: Person / Cat / Dog)** — Sample `go2rtc` substream snapshots (`/api/frame.jpeg`) at 1–2 FPS, gate with a sub-millisecond NumPy motion-diff check (~0% CPU when still), and run `YOLO11n` ONNX (`320×320`, `onnxruntime` CPU) to detect `person`, `cat`, and `dog` on Raspberry Pi 5.
- [x] `P1` **Speech Bandpass Filter (`300–3400 Hz`)** — Optional `ffmpeg` `highpass=f=300,lowpass=f=3400` toggle per camera in `AudioTriggerConfig` to ignore low-frequency wind/rumble and focus on speech.
- [ ] `P2` **Voice Activity Detection (VAD)** — Optional lightweight `webrtcvad` / `silero-vad` filter alongside dBFS threshold so only human speech triggers recording.
- [ ] `P2` **Touch Reorder Fallback on iOS** — Add compact `↑` / `↓` buttons next to `⋮⋮` on `/settings` for touch devices where HTML5 drag-and-drop is unavailable.
- [ ] `P2` **Live Audio Test / Calibration View** — Show 30s rolling dBFS history sparkline per camera to make threshold tuning effortless.

---

## Sprint 3 — Operations, Storage & Notifications (Backlog)

- [ ] `P1` **RPi5 SSH Key & Unattended `make update-pi`** — Verify SSH key auth (`PI_HOST`) and document SSD/NVMe mount for `./recordings` and `./data`.
- [ ] `P2` **Webhook / Push Notifications** — Send optional alert (Home Assistant / ntfy / Pushover) when an audio trigger starts or a camera goes offline.
- [ ] `P2` **Storage Health Telemetry** — Display disk usage (`recordings/` size and free space) in the `/settings` or `/recordings` header.
- [ ] `P3` **ONVIF Event Integration** — Optional camera motion/person event subscription alongside audio triggers.

---

## Completed Sprints

### Sprint 1 — MVP & Raspberry Pi 5 Foundation (Completed)

- [x] `P0` **Media Relay & Multi-Camera Support** — `go2rtc` RTSP relay supporting any standard RTSP/ONVIF IP camera.
- [x] `P0` **MSE-over-WebSocket Live Player + Safari HLS Fallback** — Low-latency video streaming without browser freeze, plus automatic HLS fallback for iOS Safari.
- [x] `P0` **Audio Trigger Engine & Smart Extension** — Pure `AudioTriggerDetector` state machine (`30s` start, `15s` extend tail, `120s` max cap, cooldown, live remaining/elapsed counters).
- [x] `P0` **Pre-Roll Ring Buffer** — `2s` segment buffer in `/dev/shm` (RAM on RPi5) prepended via `ffmpeg -f concat -c copy`.
- [x] `P1` **Manual Recording** — Red `Rec`/`Stop` toggle per camera with `_manual_` filename and elapsed `mm:ss` timer.
- [x] `P1` **Feedback-Loop Protection** — Live view defaults to muted, auto-mutes during active recording, and allows unmuting when idle.
- [x] `P1` **Web UI & Mobile/iOS Polish** — EnergyWizard HEMS light palette (`60-30-10`), click-to-expand live view, day-grouped `/recordings` with optimistic delete, collapsible `/settings` with connection test, H.265→H.264 auto-detection, and drag-and-drop camera ordering.
- [x] `P1` **Security & Deployment** — Cookie-based `/login` gate, credential masking in probe errors, `ufw` + Tailscale Serve HTTPS (`make tailscale`), RPi5 ARM64 Docker setup (`make deploy`, `make update-pi`), and automated retention pruning (`14d` / `20 GB`).
- [ ] `P3` **Frontend/Backend Separation (React + TypeScript SPA)** — Optional commercial-phase migration from vanilla JS templates to a decoupled React/Vite + TypeScript frontend (shared WebSocket store, setup wizard, multi-user views) talking to the existing FastAPI REST/WebSocket API.
