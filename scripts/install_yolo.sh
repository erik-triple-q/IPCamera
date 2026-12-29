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

ONNX_URL="https://huggingface.co/aaurelions/yolo11n.onnx/resolve/f46d9b72aa9a0f02bc00484446e2310b1a549bce/yolo11n.onnx"
ONNX_SHA256="5ad2aa77f7f678c06880f024444cb02f5eb53f991b4a64c819805c6c701fc9b8"

echo "Downloading YOLO11n ONNX model to $MODELS_DIR..."
curl -fsSL "$ONNX_URL" -o "$MODELS_DIR/yolo11n.onnx"
verify_sha256 "$ONNX_SHA256" "$MODELS_DIR/yolo11n.onnx"
echo "YOLO11n model installed in $MODELS_DIR."
