#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODELS_DIR="${1:-$ROOT_DIR/models}"
mkdir -p "$MODELS_DIR"

ONNX_URL="https://huggingface.co/aaurelions/yolo11n.onnx/resolve/main/yolo11n.onnx"

echo "Downloading YOLO11n ONNX model to $MODELS_DIR..."
curl -fsSL "$ONNX_URL" -o "$MODELS_DIR/yolo11n.onnx"
echo "YOLO11n model installed in $MODELS_DIR."
