# Configuration

IPCamera is configured in three places:

1. **`.env`**: process settings (paths, ports, login, retention). Template: [`.env.example`](../.env.example).
2. **`cameras.yaml`** (optional): declarative camera list. Template: [`cameras.example.yaml`](../cameras.example.yaml).
3. **The web UI** (`/settings`): cameras, triggers and notifications, stored in SQLite under `data/`.

Real values (camera IPs, passwords, tokens) belong only in these local, git-ignored files. Never put them in tracked files, issues or pull requests.

## Environment variables

All variables use the `IPCAM_` prefix and may also be set in the process environment.

| Variable | Default | Description |
| --- | --- | --- |
| `IPCAM_HOST` | `0.0.0.0` | Bind address of the web server. |
| `IPCAM_PORT` | `7000` | Web server port. |
| `IPCAM_AUTH_ENABLED` | `true` | Require login. Only disable behind another authenticating proxy. |
| `IPCAM_AUTH_USERNAME` | `admin` | Login user name. |
| `IPCAM_AUTH_PASSWORD` | `ipcamera` | Login password. **Change it.** |
| `IPCAM_AUTH_SECRET` | *(generated)* | Session signing key (min. 32 chars when set explicitly); auto-created atomically (`0o600`) in `data/.auth_secret` when empty. |
| `IPCAM_ALLOWED_LOOPBACK_PORTS` | *(empty)* | Optional comma-separated loopback ports allowed for outbound integrations (e.g. a local Home Assistant/ntfy instance). go2rtc ports `1984` and `8554` are never permitted. |
| `IPCAM_CAMERAS_FILE` | `cameras.yaml` | Path to the optional camera YAML. |
| `IPCAM_RECORDINGS_DIR` | `recordings` | Clip storage. |
| `IPCAM_DATA_DIR` | `data` | SQLite database, auth secret, generated go2rtc config (Docker). |
| `IPCAM_MODELS_DIR` | `models` | ONNX models. |
| `IPCAM_PREROLL_DIR` | `/dev/shm/ipcamera_preroll` | Pre-roll ring buffer; falls back to the system temp dir without `/dev/shm`. |
| `IPCAM_COMPAT_CACHE_DIR` | `<recordings_dir>/.compat_cache` | Directory for on-demand H.264 compatibility proxies for HEVC clips. |
| `IPCAM_AUTO_WARM_PROXIES` | `true` | Pre-transcode up to the 100 most recent eligible HEVC clips (`<= 60 min`) into H.264 proxies in the background. Also editable in `/settings` (**Instellingen → Opslag**), with manual backfill and live progress on `/info`. |
| `IPCAM_GO2RTC_URL` | `http://127.0.0.1:1984` | go2rtc HTTP API. |
| `IPCAM_GO2RTC_RTSP_PORT` | `8554` | go2rtc local RTSP relay port. |
| `IPCAM_GO2RTC_CONFIG_FILE` | `go2rtc.yaml` | Config file the app writes for go2rtc. |
| `IPCAM_RETENTION_DAYS` | `14` | Delete clips older than this (`0` disables). Also editable in `/settings`. |
| `IPCAM_MAX_RECORDINGS_GB` | `20.0` | Delete oldest clips above this total size (`0` disables). Also editable in `/settings`. |
| `IPCAM_MIN_FREE_DISK_PCT` | `15.0` | Trigger automatic cleanup when free disk space drops below this percentage (`0` disables normal cleanup; a `3%` emergency floor still applies to non-active clips). Also editable in `/settings`. |
| `IPCAM_FREE_DISK_BUFFER_PCT` | `10.0` | Extra free-space percentage to reclaim above `IPCAM_MIN_FREE_DISK_PCT` when low-disk cleanup runs. Also editable in `/settings`. |
| `IPCAM_MANUAL_CHUNK_MINUTES` | `30` | Split manual recordings into chunks of this length (`0` disables). |
| `IPCAM_RECORDING_AUDIO_MODE` | `aac` | Default recording audio mode: `aac`, `copy` or `off`. Also editable in `/settings`. |
| `IPCAM_RECORDING_AUDIO_SAMPLE_RATE` | `16000` | AAC sample rate in Hz (`8000`, `16000`, `24000` or `48000`). |
| `IPCAM_RECORDING_AUDIO_BITRATE` | `64k` | AAC mono bitrate (`32k`, `64k`, `96k` or `128k`). |

Deployment helpers in the `Makefile` additionally read `PI_HOST` and `PI_DIR` from `.env`, see [deployment.md](deployment.md).

## Cameras

Cameras can be added in the UI or declared in `cameras.yaml`. Both are merged at startup; for the same `id`, values saved in the UI win.

```yaml
cameras:
  - id: cam_front            # [a-zA-Z0-9_-], used in URLs and folder names
    name: "Front Door"
    title: "Front Door"      # optional display title
    vendor: "generic"
    model: "RTSP"
    rtsp_url: "rtsp://${CAM1_USER}:${CAM1_PASS}@${CAM1_HOST}:554/stream1"
    sub_rtsp_url: "rtsp://${CAM1_USER}:${CAM1_PASS}@${CAM1_HOST}:554/stream2"
    enabled: true
    audio_mode: auto         # auto | copy | resample
```

`${VAR}` placeholders are expanded from the environment (`.env`), so credentials stay out of the YAML. A `sub_rtsp_url` is strongly recommended: it drives the grid view, audio analysis and vision snapshots.

### Audio trigger (`audio_trigger`)

| Key | Default | Description |
| --- | --- | --- |
| `mode` | `volume` | `off`, `volume`, `ai` or `ai_or_volume`. |
| `threshold_dbfs` | `-35.0` | Volume threshold (−90 to 0). |
| `auto_threshold` / `sensitivity_pct` | `false` / `60` | Derive the threshold from the ambient level instead. |
| `min_duration_seconds` | `0.5` | Sound must persist this long. |
| `record_duration_seconds` | `30.0` | Initial clip length. |
| `extend_on_retrigger` / `extend_tail_seconds` | `true` / `15.0` | Extend an active clip on a new trigger. |
| `max_duration_seconds` | `120.0` | Hard cap per clip. |
| `pre_roll_seconds` | `5.0` | Footage kept from before the trigger. |
| `cooldown_seconds` | `10.0` | Minimum gap between clips. |
| `ai_classes` | `[]` | Any of `speech`, `cat`, `dog`, `doorbell`, `alarm`, `impact`. |
| `ai_min_confidence` | `0.40` | YAMNet confidence threshold. |
| `ai_noise_floor_dbfs` | `-60.0` | Audio below this level is not classified. |
| `speech_bandpass` | `false` | Filter to 300–3400 Hz to suppress wind and rumble. |
| `vad_enabled` | `false` | Confirm human speech via local Silero VAD v5 ONNX (filters `volume` mode and sharpens AI `speech` without blocking `dog`/`cat`/`doorbell`/`alarm`/`impact`). |
| `vad_threshold` | `0.50` | Silero VAD speech probability threshold (`0.1`–`0.95`). |

### Vision trigger (`vision`)

| Key | Default | Description |
| --- | --- | --- |
| `enabled` | `false` | Turn on object detection. |
| `classes` | `[]` | Any of `person`, `cat`, `dog`. |
| `min_confidence` | `0.60` | YOLO confidence threshold. |
| `poll_interval_seconds` | `1.0` | Snapshot interval (0.5–10). |
| `motion_threshold` | `0.008` | Fraction of changed pixels needed before running the detector. |
| `min_consecutive_frames` | `2` | Frames a detection must persist. |
| `record_on_detect` / `record_duration_seconds` | `true` / `30.0` | Start a clip on detection (initial clip length). |
| `extend_on_retrigger` / `extend_tail_seconds` | `true` / `15.0` | Keep extending while a target object remains in view. |
| `max_duration_seconds` | `120.0` | Hard cap per clip. |

### ONVIF trigger (`onvif`)

Optional camera-side WS-BaseNotification PullPoint event subscription over `httpx` (zero extra dependencies). Reuses the host, username, and password from `rtsp_url` and pins discovered `Events` / subscription URLs to the camera's own hostname to prevent SSRF redirects.

```yaml
cameras:
  - id: cam1
    name: "Front Door"
    vendor: "generic"
    model: "RTSP"
    rtsp_url: "rtsp://${CAM1_USER}:${CAM1_PASS}@192.0.2.10:554/stream1"
    onvif:
      enabled: true
      port: 8000
      events: [motion, person]
      record_duration_seconds: 30.0
      extend_tail_seconds: 15.0
      max_duration_seconds: 120.0
      cooldown_seconds: 5.0
      extend_on_retrigger: true
```

| Key | Default | Description |
| --- | --- | --- |
| `enabled` | `false` | Subscribe to camera ONVIF PullPoint events (`holder="onvif"`). |
| `port` | `8000` | Camera ONVIF HTTP port (`1`–`65535`). Common defaults: Reolink `8000`, Foscam `888`, Hikvision/Dahua `80`, Tapo `2020`. |
| `events` | `[motion]` | Subset of `motion`, `person`, `pet`, `vehicle` (empty list matches all four). |
| `record_duration_seconds` | `30.0` | Initial clip length. |
| `extend_tail_seconds` | `15.0` | Tail extension on repeated events. |
| `max_duration_seconds` | `120.0` | Hard cap per clip (`>= record_duration_seconds`). |
| `cooldown_seconds` | `5.0` | Minimum gap between finalized ONVIF clips. |
| `extend_on_retrigger` | `true` | Extend an active clip while events continue arriving. |

Use **Test ONVIF** under **Settings → `<camera>` → ONVIF** to verify PullPoint support and inspect discovered camera topics. Initial `PropertyOperation="Initialized"` status bursts after connecting are suppressed so restarts do not create false-positive clips.

## Notifications

Configured in the UI under **Settings → Meldingen** and stored in SQLite.

| Channel | Required fields |
| --- | --- |
| ntfy | server URL (default `https://ntfy.sh`), topic, optional access token |
| Telegram | bot token, chat id |
| E-mail | SMTP host, port, credentials, from/to, TLS |
| Webhook | URL; optional secret sent as `X-Webhook-Secret` header |

Set **public base URL** (for example your HTTPS address) to make notifications link directly to the camera.

## Camera tips

- Set the camera's keyframe (I-frame) interval to about 2 s. Pre-roll is cut on keyframes, so longer intervals make it less precise.
- Prefer AAC audio on the camera when available; 8 kHz G.711 is resampled automatically.
- Use **Test connectie** in the UI: it reports codec, resolution, fps, keyframe interval and audio quality, with advice.
- `make probe-audio` prints the audio codec and sample rate of all enabled cameras.
