# Roadmap

Sprint-based action backlog sorted by priority (`P0` critical, `P1` high, `P2` medium, `P3` nice-to-have).
**Rule:** Active and upcoming sprints stay at the top; completed sprints move to the bottom.

---

## Sprint 4 — Rijkere Opnames (Desktop & Tablet)

- [ ] `P1` **Clip-thumbnails** — Genereer bij het opslaan van nieuwe opnames één ~320px JPEG-frame op het trigger-moment in `recordings/.thumbs/<clip_id>.jpg`, plus lazy on-demand generatie via `GET /api/clips/{clip_id}/thumbnail` voor bestaande clips, opruiming bij delete/onderhoud en compacte `loading="lazy"` previews in `/recordings`.
- [ ] `P1` **Clips pinnen / bewaren** — Voeg een `pinned`-vlag toe op SQLite `clips`, een `PATCH /api/clips/{clip_id}/pin` endpoint en een ster-toggle in zowel de lijst als de speler-header; gepinde clips worden overgeslagen bij retentie en normale low-disk cleanup (alleen de `3%`-noodgrens mag ze opruimen).
- [ ] `P2` **Filterchips op triggertype & periode** — Compacte filterbalk in `/recordings` voor triggertype (`Bewaard`, `Persoon`, `Dier`, `Geluid`, `ONVIF`, `Handmatig`) en periode (`Vandaag`, `Gisteren`, `7 dagen`), die samenwerkt met de camerafilter en daggroepering.

## Backlog (P3 — Optional / Nice-to-Have)

- [ ] `P3` **Frontend/Backend Separation (React + TypeScript SPA)** — Optional migration from vanilla JS templates to a decoupled React/Vite + TypeScript frontend (shared WebSocket store, setup wizard, multi-user views) talking to the existing FastAPI REST/WebSocket API.

---

## Completed Sprints

### Sprint 3 — Operations, Storage & Notifications (Completed)

- [x] `P1` **SSH Key & Unattended `make update-pi`** — Document SSH key auth (`PI_HOST` in `.env`) and document SSD/NVMe mount for `./recordings` and `./data`.
- [x] `P2` **Webhook / Push Notifications** — Optional alerts with snapshot via ntfy, Telegram, SMTP or webhook, sent only when a new recording actually starts (audio, vision or manual).
- [x] `P2` **Camera Offline Notification** — Send an alert through the existing notifier when a camera stream becomes unreachable (and when it recovers).
- [x] `P2` **Low-Disk Cleanup** — Configurable minimum free disk percentage with hysteresis buffer, oldest-first purge (optionally skipping manual clips) and a notification when clips are removed.
- [x] `P2` **Storage Health Telemetry** — `/api/storage` summary with a disk usage meter in `/settings` and a storage warning on the live dashboard.
- [x] `P3` **ONVIF Event Integration** — Optional zero-dependency SOAP 1.2 PullPoint subscription per camera (`motion`, `person`, `pet`, `vehicle`) with SSRF same-host pinning, `"Test ONVIF"` topic discovery, live badges, and `holder="onvif"` recording integration.

### Sprint 2 — Audio Intelligence & Mobile UX (Completed)

- [x] `P1` **Local Real-Time AI Audio Classification (YAMNet ONNX)** — Run YAMNet (`onnxruntime`, CPU-only, ~15 MB) on 16 kHz PCM windows gated behind `ai_noise_floor_dbfs` (0% extra CPU when quiet). Support mutually exclusive `TriggerMode` (`off`, `volume`, `ai`, `ai_or_volume` peak fallback), per-camera class filters (`Speech`, `Cat`, `Dog`, `Doorbell`, `Alarm`, `Impact`) + confidence threshold, live detected label + % in the card header, and clip tagging in `/recordings`.
- [x] `P1` **Local Vision Object Detection (`YOLO11n` ONNX: Person / Cat / Dog)** — Stream scaled frames via a persistent low-FPS FFmpeg reader (`FfmpegFrameSource`), gate with a sub-millisecond NumPy motion-diff check (~0% CPU when still), and run `YOLO11n` ONNX (`416×416`, `onnxruntime` CPU) to detect `person`, `cat`, and `dog` on Raspberry Pi 5.
- [x] `P1` **Speech Bandpass Filter (`300–3400 Hz`)** — Optional `ffmpeg` `highpass=f=300,lowpass=f=3400` toggle per camera in `AudioTriggerConfig` to ignore low-frequency wind/rumble and focus on speech.
- [x] `P2` **Voice Activity Detection (VAD)** — Optional lightweight Silero VAD v5 ONNX filter alongside dBFS threshold and YAMNet so human speech is confirmed before triggering recording.
- [x] `P2` **Touch Reorder Fallback on iOS** — Add compact `↑` / `↓` buttons next to `⋮⋮` on `/settings` for touch devices where HTML5 drag-and-drop is unavailable.
- [x] `P2` **Live Audio Test / Calibration View** — Show 30s rolling dBFS history sparkline per camera to make threshold tuning effortless.

### Sprint 1 — MVP & Raspberry Pi 5 Foundation (Completed)

- [x] `P0` **Media Relay & Multi-Camera Support** — `go2rtc` RTSP relay supporting any standard RTSP/ONVIF IP camera.
- [x] `P0` **MSE-over-WebSocket Live Player + Safari HLS Fallback** — Low-latency video streaming without browser freeze, plus automatic HLS fallback for iOS Safari.
- [x] `P0` **Audio Trigger Engine & Smart Extension** — Pure `AudioTriggerDetector` state machine (`30s` start, `15s` extend tail, `120s` max cap, cooldown, live remaining/elapsed counters).
- [x] `P0` **Pre-Roll Ring Buffer** — `2s` segment buffer in `/dev/shm` (RAM on RPi5) prepended via `ffmpeg -f concat -c copy`.
- [x] `P1` **Manual Recording** — Red `Rec`/`Stop` toggle per camera with `_manual_` filename and elapsed `mm:ss` timer.
- [x] `P1` **Feedback-Loop Protection** — Live view defaults to muted, auto-mutes during active recording, and allows unmuting when idle.
- [x] `P1` **Web UI & Mobile/iOS Polish** — light `60-30-10` palette, click-to-expand live view, day-grouped `/recordings` with optimistic delete, collapsible `/settings` with connection test, H.265→H.264 auto-detection, and drag-and-drop camera ordering.
- [x] `P1` **Security & Deployment** — Cookie-based `/login` gate, credential masking in probe errors, `ufw` + Tailscale Serve HTTPS (`make tailscale`), RPi5 ARM64 Docker setup (`make deploy`, `make update-pi`, `make logs-pi`), and automated retention pruning (`14d` / `20 GB`).
