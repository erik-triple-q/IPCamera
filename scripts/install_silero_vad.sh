#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODELS_DIR="${1:-$ROOT_DIR/models}"
mkdir -p "$MODELS_DIR"

verify_sha256() {
  local expected="$1"
  local file="$2"
  if command -v sha256sum >/dev/null 2>&1; then
    echo "${expected}  ${file}" | sha256sum -c -
  else
    echo "${expected}  ${file}" | shasum -a 256 -c -
  fi
}

ONNX_URL="https://raw.githubusercontent.com/snakers4/silero-vad/6478567951ae5c9979ad7b234185b5515f4be7a1/src/silero_vad/data/silero_vad.onnx"
ONNX_SHA256="2623a2953f6ff3d2c1e61740c6cdb7168133479b267dfef114a4a3cc5bdd788f"

echo "Downloading Silero VAD v5.1.2 ONNX model to $MODELS_DIR..."
curl -fsSL "$ONNX_URL" -o "$MODELS_DIR/silero_vad.onnx"
verify_sha256 "$ONNX_SHA256" "$MODELS_DIR/silero_vad.onnx"
echo "Silero VAD model installed in $MODELS_DIR."
