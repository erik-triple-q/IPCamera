"""Tests for YOLO ONNX vision preprocessing, motion gate, and NMS decoding."""

import io
from pathlib import Path

import numpy as np
from PIL import Image

from ipcamera.domain.vision_classes import VisionClass
from ipcamera.infrastructure.yolo_vision import (
    YoloOnnxDetector,
    compute_motion_score,
    decode_jpeg_for_vision,
    parse_yolo_detections,
)


def test_motion_score_detects_change() -> None:
    still_a = np.full((64, 64), 100, dtype=np.uint8)
    still_b = np.full((64, 64), 100, dtype=np.uint8)
    assert compute_motion_score(still_a, still_b) == 0.0

    moved = still_a.copy()
    moved[16:48, 16:48] = 220
    assert compute_motion_score(still_a, moved) > 0.05


def test_decode_jpeg_produces_expected_shapes() -> None:
    img = Image.new("RGB", (640, 360), color=(30, 120, 200))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")

    tensor, thumb = decode_jpeg_for_vision(buf.getvalue(), input_size=320)
    assert tensor.shape == (1, 3, 320, 320)
    assert tensor.dtype == np.float32
    assert thumb.shape == (64, 64)
    assert thumb.dtype == np.uint8


def test_parse_yolo_detections_filters_targets_and_applies_nms() -> None:
    # Shape (1, 84, 4): 4 candidate boxes across 80 COCO classes
    preds = np.zeros((1, 84, 4), dtype=np.float32)

    # Box 0: Person (class 0) high confidence
    preds[0, 0:4, 0] = [160.0, 160.0, 80.0, 160.0]
    preds[0, 4 + 0, 0] = 0.88

    # Box 1: Overlapping duplicate Person (should be suppressed by NMS)
    preds[0, 0:4, 1] = [162.0, 162.0, 80.0, 160.0]
    preds[0, 4 + 0, 1] = 0.72

    # Box 2: Cat (class 15) separate box
    preds[0, 0:4, 2] = [60.0, 240.0, 50.0, 50.0]
    preds[0, 4 + 15, 2] = 0.64

    # Box 3: Car (class 2) ignored because only person/cat/dog are tracked
    preds[0, 0:4, 3] = [250.0, 100.0, 90.0, 60.0]
    preds[0, 4 + 2, 3] = 0.95

    detections = parse_yolo_detections(preds, input_size=320, min_confidence=0.45)
    assert len(detections) == 2
    assert detections[0].category == VisionClass.PERSON
    assert detections[0].confidence == 0.88
    assert detections[1].category == VisionClass.CAT
    assert detections[1].confidence == 0.64


def test_yolo_detector_handles_missing_model_gracefully(tmp_path: Path) -> None:
    detector = YoloOnnxDetector(tmp_path)
    assert detector.is_ready() is False
    assert detector.detect_jpeg(b"not-a-jpeg") == []


def test_decode_rgb_tensor_produces_contiguous_nchw_float32() -> None:
    from ipcamera.infrastructure.yolo_vision import _DEFAULT_INPUT_SIZE, decode_rgb_tensor

    assert _DEFAULT_INPUT_SIZE == 416
    img = Image.new("RGB", (1280, 720), color=(64, 128, 192))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")

    tensor = decode_rgb_tensor(buf.getvalue(), input_size=416)
    assert tensor.shape == (1, 3, 416, 416)
    assert tensor.dtype == np.float32
    assert tensor.flags["C_CONTIGUOUS"]
    assert 0.0 <= float(tensor.min()) <= float(tensor.max()) <= 1.0


def test_ort_session_options_disable_spinning_and_enable_all_optimizations(
    tmp_path: Path,
    monkeypatch: object,
) -> None:
    import sys
    import types

    import pytest

    assert isinstance(monkeypatch, pytest.MonkeyPatch)
    model_file = tmp_path / "yolo11n.onnx"
    model_file.write_bytes(b"fake")
    captured_opts: list[_FakeOpts] = []

    class _FakeGraphOpt:
        ORT_ENABLE_ALL = 99

    class _FakeOpts:
        def __init__(self) -> None:
            self.graph_optimization_level = 0
            self.intra_op_num_threads = 0
            self.inter_op_num_threads = 0
            self.entries: dict[str, str] = {}
            captured_opts.append(self)

        def add_session_config_entry(self, key: str, value: str) -> None:
            self.entries[key] = value

    class _FakeInput:
        name = "images"
        shape = [1, 3, 416, 416]

    class _FakeSession:
        def __init__(self, _path: str, sess_options: _FakeOpts, providers: list[str]) -> None:
            assert providers == ["CPUExecutionProvider"]

        def get_inputs(self) -> list[_FakeInput]:
            return [_FakeInput()]

    fake_ort = types.SimpleNamespace(
        GraphOptimizationLevel=_FakeGraphOpt,
        SessionOptions=_FakeOpts,
        InferenceSession=_FakeSession,
    )
    monkeypatch.setitem(sys.modules, "onnxruntime", fake_ort)

    detector = YoloOnnxDetector(tmp_path)
    assert detector.is_ready() is True
    assert len(captured_opts) == 1
    opts = captured_opts[0]
    assert opts.graph_optimization_level == 99
    assert opts.intra_op_num_threads == 2
    assert opts.inter_op_num_threads == 1
    assert opts.entries["session.intra_op.allow_spinning"] == "0"
