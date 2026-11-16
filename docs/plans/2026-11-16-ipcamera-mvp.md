# IP Camera Viewer & Audio-Triggered Recorder (MVP)

## Goal
Build a lightweight, production-ready web application to view IP cameras in the browser (starting with **Reolink RLC-520A**, ready for **Foscam X5** and additional RTSP/ONVIF cameras) with **custom audio-level triggered recording** (e.g., 30s configurable clips). Designed for local macOS development (`uv`) and deployment on **Raspberry Pi 5 (ARM64)**.

## Architecture Overview
- **Media Relay (`go2rtc`)**: Single RTSP connection per camera; exposes ultra-low-latency WebRTC/MSE to the browser and a local RTSP relay (`rtsp://127.0.0.1:8554/<camera_id>`) for the Python audio monitor and clip recorder.
- **Zero-Transcode Recording (`ffmpeg`)**: Video is copied directly (`-c:v copy`) so RPi5 CPU usage stays minimal across multiple cameras.
- **Clean Architecture (Python 3.14+ / FastAPI)**:
  1. `domain/`: `Camera`, `AudioTriggerConfig`, `RecordingClip`, `AudioTriggerDetector` (pure state machine, no I/O).
  2. `application/`: `ports.py` (`Protocol`s), `AudioMonitorService`, `CameraService`.
  3. `infrastructure/`: `settings.py`, `go2rtc.py` (config generator & WebRTC proxy), `ffmpeg_audio.py` (PCM pipe), `ffmpeg_recorder.py` (`-c:v copy` MP4 recorder), `sqlite_repo.py`.
  4. `delivery/`: FastAPI routes, WebSocket for live dBFS levels, and a dark-mode Web UI (60-30-10 palette, WebRTC player, live dBFS meter, configurable trigger settings, clip playback).

## Implementation Tasks

- [ ] **Task 1: Project Scaffold & Tooling**
  - Initialize `pyproject.toml` (Python 3.14+, FastAPI, uvicorn, pydantic-settings, httpx, pytest, ruff).
  - Add `Makefile` (`install`, `test`, `lint`, `format`, `check`, `run`).
  - Add `.env.example`, `cameras.example.yaml`, and `.gitignore`.

- [ ] **Task 2: Domain Models & Audio Trigger State Machine (TDD)**
  - `Camera`, `AudioTriggerConfig` (threshold dBFS, min_duration, record_duration_seconds=30, pre_roll_seconds, cooldown_seconds, extend_on_retrigger), `RecordingClip`, `AudioLevelSample`.
  - `AudioTriggerDetector` state machine (`IDLE` -> `CONFIRMING` -> `RECORDING` -> `COOLDOWN`) with unit tests using a fake `Clock`.

- [ ] **Task 3: Application Ports & Services**
  - `Clock`, `CameraRepository`, `ClipRepository`, `AudioStreamSource`, `ClipRecorder`, `MediaRelay` protocols.
  - `AudioMonitorService` (dBFS RMS/peak computation from PCM16 frames, event dispatch, live level broadcast) + tests with fakes.

- [ ] **Task 4: Infrastructure Adapters (`go2rtc`, `ffmpeg`, SQLite)**
  - `go2rtc.yaml` generator & HTTP client for WebRTC SDP exchange.
  - `FfmpegAudioSource` (async subprocess reading PCM16 mono 16kHz from `go2rtc` RTSP relay).
  - `FfmpegClipRecorder` (async subprocess recording `.mp4` with `-c:v copy -c:a aac` for configurable duration).
  - SQLite repository for clips and persisted trigger configs.

- [ ] **Task 5: FastAPI Delivery & Web UI**
  - API endpoints (`/api/cameras`, `/api/cameras/{id}/trigger`, `/api/webrtc/{id}`, `/api/clips`, `/ws/audio-levels`).
  - Responsive dark-mode dashboard: WebRTC video grid, live dBFS meter with threshold line, trigger config form, and clip playback list.

- [ ] **Task 6: Raspberry Pi 5 Deployment Config**
  - Multi-stage ARM64 `Dockerfile` + `docker-compose.yml` (bundling `go2rtc`, `ffmpeg`, and the Python app) + `README.md` setup instructions.
