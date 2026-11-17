#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODELS_DIR="${1:-$ROOT_DIR/models}"
mkdir -p "$MODELS_DIR"

ONNX_URL="https://huggingface.co/qualcomm/YamNet/resolve/35315a46c166fea8375769e0b57e874cb0769bc0/YamNet.onnx"
CSV_URL="https://raw.githubusercontent.com/tensorflow/models/master/research/audioset/yamnet/yamnet_class_map.csv"

echo "Downloading YAMNet ONNX model to $MODELS_DIR..."
curl -fsSL "$ONNX_URL" -o "$MODELS_DIR/yamnet.onnx"
curl -fsSL "$CSV_URL" -o "$MODELS_DIR/yamnet_class_map.csv"
echo "YAMNet model installed in $MODELS_DIR."
