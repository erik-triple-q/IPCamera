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
- Hardens the container with `init: true`, `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`, `pids_limit: 256`, and `mem_limit: 2g` (plus tmpfs mounts at `/tmp` and `/home/ipcam/.cache`).
- Drains gracefully on stop (`stop_grace_period: 15s` in `deploy/docker-compose.yml` paired with uvicorn `--timeout-graceful-shutdown 10` in `deploy/entrypoint.sh`), stopping monitors before closing `go2rtc` so active FFmpeg clips finalize cleanly.
- Uses `network_mode: host` so go2rtc can reach cameras and serve WebRTC without port mapping.
- Restarts go2rtc if it exits and reports `healthy` only when both `go2rtc` and the app's `/health` endpoint succeed (`/health` returns HTTP `200` for `status: "ok"` and `"degraded"` so a dropped camera never triggers a restart loop, and HTTP `503` only when SQLite fails).

## Deploying from a workstation over SSH

The `Makefile` can sync the working tree to a remote Docker host. Configure the target in `.env` (not in the Makefile, so hostnames stay out of git):

```bash
PI_HOST=user@your-server.local
PI_DIR=~/IPCamera
```

| Target | Effect |
| --- | --- |
| `make sync-pi` | `rsync` the project, excluding everything in `.gitignore` (your local `.env`, data and recordings are never copied). |
| `make update-pi` | Sync and restart the container (use for `src/` changes only; code is bind-mounted, no rebuild). |
| `make deploy-pi` | Sync and rebuild/start the container (required after changes to `deploy/Dockerfile`, `deploy/entrypoint.sh`, `deploy/docker-compose.yml`, `pyproject.toml`, or `uv.lock`). |
| `make logs-pi` | Tail the last 50 lines of Docker container logs on the remote host over SSH (`logs -f --tail=50`). |

Prepare `.env` and `cameras.yaml` once on the remote host itself.

### Unattended SSH key setup

To run `make update-pi`, `make deploy-pi`, and `make logs-pi` without password prompts:

```bash
# 1. Generate a dedicated Ed25519 key on your workstation (skip if you already have one)
ssh-keygen -t ed25519 -C "ipcamera-deploy"

# 2. Copy the public key to the Raspberry Pi
ssh-copy-id user@your-server.local

# 3. Verify non-interactive login (must exit 0 with no prompt)
ssh -o BatchMode=yes user@your-server.local true
```

Optionally add a host alias in `~/.ssh/config` on your workstation and reference it as `PI_HOST` in your local `.env`:

```sshconfig
Host ipcam-pi
    HostName your-server.local
    User user
    IdentityFile ~/.ssh/id_ed25519
    IdentitiesOnly yes
```

Once `BatchMode=yes` succeeds, `make update-pi`, `make deploy-pi`, and `make logs-pi` run unattended.

## Storage

- Put `recordings/` and `data/` on an SSD or NVMe drive; SD cards wear out quickly under continuous writes and SQLite WAL checkpoints.
- The pre-roll buffer lives in `/dev/shm` (RAM). The compose file sets `shm_size: 512m`; increase it for many cameras or long pre-roll.
- Retention is controlled by `IPCAM_RETENTION_DAYS` and `IPCAM_MAX_RECORDINGS_GB`.
- Automatic low-disk cleanup is controlled by `IPCAM_MIN_FREE_DISK_PCT` (default `15.0`) and `IPCAM_FREE_DISK_BUFFER_PCT` (default `10.0`), reclaiming oldest clips before the drive fills up (see [configuration.md](configuration.md)).

### Mounting a USB SSD or NVMe drive on Raspberry Pi 5

Using `/etc/fstab` bind mounts keeps `deploy/docker-compose.yml` untouched across `make sync-pi` updates while placing both `recordings/` and `data/` on the SSD/NVMe drive.

1. **Find the partition UUID** (format an empty drive as `ext4` first if needed):

   ```bash
   lsblk -f
   # Example UUID: 12345678-9abc-def0-1234-56789abcdef0
   ```

2. **Mount the drive permanently at `/mnt/ipcam-ssd`** by adding a line to `/etc/fstab` (`noatime` reduces SSD writes; `nofail` avoids blocking boot if unplugged):

   ```text
   UUID=<YOUR-UUID>  /mnt/ipcam-ssd  ext4  defaults,noatime,nofail,x-systemd.device-timeout=15  0  2
   ```

   Create the mountpoint and test the entry:

   ```bash
   sudo mkdir -p /mnt/ipcam-ssd
   sudo mount -a
   findmnt /mnt/ipcam-ssd
   ```

3. **Stop the container before migrating existing data** so SQLite WAL files are completely quiescent:

   ```bash
   cd ~/IPCamera
   make deploy-down
   sudo mkdir -p /mnt/ipcam-ssd/recordings /mnt/ipcam-ssd/data
   sudo rsync -a recordings/ /mnt/ipcam-ssd/recordings/
   sudo rsync -a data/ /mnt/ipcam-ssd/data/
   sudo chown -R 1000:1000 /mnt/ipcam-ssd/recordings /mnt/ipcam-ssd/data
   sudo chmod 700 /mnt/ipcam-ssd/data
   ```

4. **Bind-mount both directories into `~/IPCamera`** in `/etc/fstab` (replace `/home/user` with your actual home path):

   ```text
   /mnt/ipcam-ssd/recordings  /home/user/IPCamera/recordings  none  bind,nofail  0  0
   /mnt/ipcam-ssd/data        /home/user/IPCamera/data        none  bind,nofail  0  0
   ```

   Move the old local directories aside as a temporary backup, create empty mountpoints, mount, and start the stack:

   ```bash
   mv ~/IPCamera/recordings ~/IPCamera/recordings.bak
   mv ~/IPCamera/data ~/IPCamera/data.bak
   mkdir -p ~/IPCamera/recordings ~/IPCamera/data
   sudo mount -a
   df -h ~/IPCamera/recordings ~/IPCamera/data
   make deploy
   ```

5. Once you have confirmed recordings and history appear cleanly in the web UI, remove `~/IPCamera/recordings.bak` and `~/IPCamera/data.bak`.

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

Recording never transcodes. Transcoding only happens for live viewing of H.265 cameras in browsers without HEVC support. The app detects a working hardware encoder (VAAPI via `/dev/dri`, V4L2 M2M, NVENC, VideoToolbox on macOS) and otherwise uses software encoding. On Raspberry Pi 5 (VideoCore VII) no hardware H.264 encoder is present, so the app automatically falls back to software encoding for legacy browser transcodes while recording stays zero-transcode. To use a hardware encoder in Docker on supported hosts, pass the device (for example `/dev/dri`) into the container.

## Firewall

On a dedicated host, allow only SSH and the app port from your LAN or VPN, for example with `ufw`:

```bash
sudo ufw default deny incoming
sudo ufw allow ssh
sudo ufw allow from 192.168.1.0/24 to any port 7000 proto tcp   # adjust to your subnet
sudo ufw enable
```

go2rtc's unauthenticated API (`1984`) and RTSP relay (`8554`) listen on `127.0.0.1` only, so they are not reachable from the network even with host networking (see [SECURITY.md](../SECURITY.md)). Open `8555` (TCP and UDP) from your LAN or VPN if you use WebRTC.
