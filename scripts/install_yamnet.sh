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

ONNX_URL="https://huggingface.co/qualcomm/YamNet/resolve/35315a46c166fea8375769e0b57e874cb0769bc0/YamNet.onnx"
ONNX_SHA256="97e095701a0d7849a087f7d6b70820f086eac2c353df3ca341722cfa2d5d16e5"
CSV_URL="https://raw.githubusercontent.com/tensorflow/models/dfffd623b6be8d1d9744b8e261fbac370d17c46d/research/audioset/yamnet/yamnet_class_map.csv"
CSV_SHA256="cdf24d193e196d9e95912a2667051ae203e92a2ba09449218ccb40ef787c6df2"

echo "Downloading YAMNet ONNX model to $MODELS_DIR..."
curl -fsSL "$ONNX_URL" -o "$MODELS_DIR/yamnet.onnx"
verify_sha256 "$ONNX_SHA256" "$MODELS_DIR/yamnet.onnx"
curl -fsSL "$CSV_URL" -o "$MODELS_DIR/yamnet_class_map.csv"
verify_sha256 "$CSV_SHA256" "$MODELS_DIR/yamnet_class_map.csv"
echo "YAMNet model installed in $MODELS_DIR."
