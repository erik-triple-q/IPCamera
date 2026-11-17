#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if [[ -f "$ROOT_DIR/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "$ROOT_DIR/.env"
  set +a
fi

GO2RTC_BIN="$(command -v go2rtc || true)"
if [[ -z "$GO2RTC_BIN" ]]; then
  GO2RTC_BIN="$ROOT_DIR/bin/go2rtc"
fi

if [[ ! -x "$GO2RTC_BIN" ]]; then
  echo "go2rtc not found; downloading macOS binary to $GO2RTC_BIN..."
  mkdir -p "$ROOT_DIR/bin"
  ARCH="$(uname -m)"
  if [[ "$ARCH" == "arm64" ]]; then
    ASSET="go2rtc_mac_arm64.zip"
  else
    ASSET="go2rtc_mac_amd64.zip"
  fi
  TMP_ZIP="$(mktemp -t go2rtc.XXXXXX.zip)"
  curl -fsSL "https://github.com/AlexxIT/go2rtc/releases/latest/download/${ASSET}" -o "$TMP_ZIP"
  unzip -oq "$TMP_ZIP" -d "$ROOT_DIR/bin"
  rm -f "$TMP_ZIP"
  chmod +x "$GO2RTC_BIN"
fi

touch "$ROOT_DIR/go2rtc.yaml"

# Ensure no stale go2rtc from a previous interrupted dev session holds :1984/:8554
pkill -f "$GO2RTC_BIN -config" 2>/dev/null || true
sleep 0.2

"$GO2RTC_BIN" -config "$ROOT_DIR/go2rtc.yaml" </dev/null &
GO2RTC_PID=$!

cleanup() {
  kill "$GO2RTC_PID" 2>/dev/null || true
  stty sane 2>/dev/null || true
}
trap cleanup EXIT INT TERM

uv run uvicorn ipcamera.delivery.app:create_app --factory \
  --host "${IPCAM_HOST:-0.0.0.0}" \
  --port "${IPCAM_PORT:-7000}" \
  --timeout-graceful-shutdown 2 \
  --reload
