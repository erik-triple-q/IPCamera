# Deployment

IPCamera ships as a single Docker image for `linux/arm64` and `linux/amd64`. Any small Linux server works; a Raspberry Pi 5 with SSD storage handles several cameras comfortably because video is never re-encoded.

## Docker on the host itself

```bash
cp .env.example .env                 # set the login, adjust paths/retention
cp cameras.example.yaml cameras.yaml # optional, cameras can also be added in the UI
make deploy                          # docker compose up -d --build
make deploy-logs                     # follow logs
make deploy-down                     # stop
```

What the image does:

- Based on Debian trixie (FFmpeg 7.1) with a pinned, checksum-verified go2rtc release.
- Installs Python dependencies exactly as pinned in `uv.lock`.
- Bundles the YAMNet and YOLO11n ONNX models.
- Runs as non-root user `ipcam` (uid 1000): `recordings/` and `data/` on the host must be writable by uid 1000.
- Uses `network_mode: host` so go2rtc can reach cameras and serve WebRTC without port mapping.
- Restarts go2rtc if it exits and reports `healthy` only when both the web app and go2rtc respond.

## Deploying from a workstation over SSH

The `Makefile` can sync the working tree to a remote Docker host. Configure the target in `.env` (not in the Makefile, so hostnames stay out of git):

```bash
PI_HOST=user@your-server.local
PI_DIR=~/IPCamera
```

| Target | Effect |
| --- | --- |
| `make sync-pi` | `rsync` the project, excluding everything in `.gitignore` (your local `.env`, data and recordings are never copied). |
| `make update-pi` | Sync and restart the container (code is bind-mounted, no rebuild). |
| `make deploy-pi` | Sync and rebuild/start the container. |

Prepare `.env` and `cameras.yaml` once on the remote host itself. Use SSH key authentication for unattended deploys.

## Storage

- Put `recordings/` on an SSD or NVMe drive; SD cards wear out quickly under continuous writes.
- The pre-roll buffer lives in `/dev/shm` (RAM). The compose file sets `shm_size: 512m`; increase it for many cameras or long pre-roll.
- Retention is controlled by `IPCAM_RETENTION_DAYS` and `IPCAM_MAX_RECORDINGS_GB`.

## Remote access and HTTPS

Do **not** port-forward the app to the internet. Recommended options:

- **Tailscale Serve** (built in), see the commands below.
- **Reverse proxy** (Caddy, nginx, Traefik) with TLS on your LAN or VPN. WebSocket upgrades must be forwarded for live video and status updates.

```bash
make tailscale          # HTTPS on your tailnet
make tailscale-status
make tailscale-off
```

A secure (HTTPS) origin is also recommended for installing the web UI as a PWA.

## Hardware acceleration

Recording never transcodes. Transcoding only happens for live viewing of H.265 cameras in browsers without HEVC support. The app detects a working hardware encoder (VAAPI via `/dev/dri`, V4L2 M2M, NVENC, VideoToolbox on macOS) and otherwise uses software encoding. To use a hardware encoder in Docker, pass the device (for example `/dev/dri`) into the container.

## Firewall

On a dedicated host, allow only SSH and the app port from your LAN or VPN, for example with `ufw`:

```bash
sudo ufw default deny incoming
sudo ufw allow ssh
sudo ufw allow from 192.168.1.0/24 to any port 7000 proto tcp   # adjust to your subnet
sudo ufw enable
```

go2rtc's unauthenticated API (`1984`) and RTSP relay (`8554`) listen on `127.0.0.1` only, so they are not reachable from the network even with host networking (see [SECURITY.md](../SECURITY.md)). Open `8555` (TCP and UDP) from your LAN or VPN if you use WebRTC.
