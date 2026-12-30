#!/usr/bin/env bash
set -euo pipefail
umask 077

CONFIG_FILE="${IPCAM_GO2RTC_CONFIG_FILE:-/app/data/go2rtc.yaml}"
mkdir -p "$(dirname "$CONFIG_FILE")"
touch "$CONFIG_FILE"

# Keep go2rtc running: without it there is no live view, audio monitoring or recording.
# FastAPI writes the streams to the config and asks go2rtc to restart via its HTTP API.
(
  while true; do
    go2rtc -config "$CONFIG_FILE" || true
    echo "go2rtc exited; restarting in 2s" >&2
    sleep 2
  done
) &

exec uvicorn ipcamera.delivery.app:create_app --factory \
  --host "${IPCAM_HOST:-0.0.0.0}" \
  --port "${IPCAM_PORT:-7000}" \
  --timeout-graceful-shutdown 10
