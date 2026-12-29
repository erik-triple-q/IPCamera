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

ONNX_URL="https://huggingface.co/vitorsalomao/yolo11n-onnx/resolve/f6e6632dd00304494343d672b093bd0e9ee99a47/yolo11n_416.onnx"
ONNX_SHA256="5c1693d60aa16efe327e134301005fb3f01d8aea2e45e00fe34ba347df691d4c"

echo "Downloading YOLO11n (416x416) ONNX model to $MODELS_DIR..."
curl -fsSL "$ONNX_URL" -o "$MODELS_DIR/yolo11n.onnx"
verify_sha256 "$ONNX_SHA256" "$MODELS_DIR/yolo11n.onnx"
echo "YOLO11n model installed in $MODELS_DIR."
