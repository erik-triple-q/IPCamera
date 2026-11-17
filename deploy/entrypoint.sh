#!/usr/bin/env bash
set -euo pipefail

CONFIG_FILE="${IPCAM_GO2RTC_CONFIG_FILE:-/app/data/go2rtc.yaml}"
mkdir -p "$(dirname "$CONFIG_FILE")"
touch "$CONFIG_FILE"

# Start go2rtc in the background; FastAPI syncs streams via HTTP API on startup
go2rtc -config "$CONFIG_FILE" &
GO2RTC_PID=$!

cleanup() {
  kill "$GO2RTC_PID" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

exec uvicorn ipcamera.delivery.app:create_app --factory \
  --host "${IPCAM_HOST:-0.0.0.0}" \
  --port "${IPCAM_PORT:-7000}" \
  --timeout-graceful-shutdown 2
