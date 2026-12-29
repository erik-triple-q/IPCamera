"""YOLO11n / YOLOv8n ONNX Runtime vision detector with NumPy motion gate."""

import io
import logging
import threading
from pathlib import Path

import numpy as np
import numpy.typing as npt
from PIL import Image

from ipcamera.domain.vision_classes import (
    COCO_ID_TO_VISION_CLASS,
    BoundingBox,
    VisionDetection,
)

logger = logging.getLogger(__name__)

_DEFAULT_INPUT_SIZE = 416
_MOTION_THUMB_SIZE = 64
_MODEL_CANDIDATES = ("yolo11n.onnx", "yolov8n.onnx")


def compute_motion_score(
    prev_gray: npt.NDArray[np.uint8],
    curr_gray: npt.NDArray[np.uint8],
) -> float:
    """Return normalized [0.0, 1.0] motion score ignoring minor JPEG/sensor noise."""
    if prev_gray.shape != curr_gray.shape or prev_gray.size == 0:
        return 1.0
    diff = np.abs(curr_gray.astype(np.int16) - prev_gray.astype(np.int16))
    diff[diff < 10] = 0
    return float(np.mean(diff) / 255.0)


def decode_gray_thumb(jpeg_bytes: bytes) -> npt.NDArray[np.uint8]:
    """Decode JPEG bytes into a 64x64 uint8 grayscale thumbnail for motion gating."""
    with Image.open(io.BytesIO(jpeg_bytes)) as img:
        img.draft("L", (_MOTION_THUMB_SIZE, _MOTION_THUMB_SIZE))
        gray = img.convert("L").resize(
            (_MOTION_THUMB_SIZE, _MOTION_THUMB_SIZE),
            Image.Resampling.BILINEAR,
        )
    return np.asarray(gray, dtype=np.uint8)


def decode_rgb_tensor(
    jpeg_bytes: bytes,
    input_size: int = _DEFAULT_INPUT_SIZE,
) -> npt.NDArray[np.float32]:
    """Decode JPEG into a contiguous (1, 3, H, W) float32 RGB tensor with DCT prescaling."""
    with Image.open(io.BytesIO(jpeg_bytes)) as img:
        img.draft("RGB", (input_size, input_size))
        resized = img.convert("RGB").resize((input_size, input_size), Image.Resampling.BILINEAR)
    arr = np.asarray(resized, dtype=np.float32) / 255.0
    tensor = np.transpose(arr, (2, 0, 1))[np.newaxis, :, :, :]
    return np.ascontiguousarray(tensor)


def decode_jpeg_for_vision(
    jpeg_bytes: bytes,
    input_size: int = _DEFAULT_INPUT_SIZE,
) -> tuple[npt.NDArray[np.float32], npt.NDArray[np.uint8]]:
    """Decode JPEG into (1, 3, H, W) float32 RGB tensor and 64x64 uint8 grayscale thumb."""
    with Image.open(io.BytesIO(jpeg_bytes)) as img:
        rgb_img = img.convert("RGB")
        resized = rgb_img.resize((input_size, input_size), Image.Resampling.BILINEAR)
        gray_thumb = rgb_img.convert("L").resize(
            (_MOTION_THUMB_SIZE, _MOTION_THUMB_SIZE),
            Image.Resampling.BILINEAR,
        )

    arr = np.asarray(resized, dtype=np.float32) / 255.0
    tensor = np.transpose(arr, (2, 0, 1))[np.newaxis, :, :, :]
    return np.ascontiguousarray(tensor), np.asarray(gray_thumb, dtype=np.uint8)


def _iou(box_a: BoundingBox, box_b: BoundingBox) -> float:
    ix1 = max(box_a.x1, box_b.x1)
    iy1 = max(box_a.y1, box_b.y1)
    ix2 = min(box_a.x2, box_b.x2)
    iy2 = min(box_a.y2, box_b.y2)
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if inter <= 0.0:
        return 0.0
    area_a = max(0.0, box_a.x2 - box_a.x1) * max(0.0, box_a.y2 - box_a.y1)
    area_b = max(0.0, box_b.x2 - box_b.x1) * max(0.0, box_b.y2 - box_b.y1)
    union = area_a + area_b - inter
    return inter / union if union > 0.0 else 0.0


def parse_yolo_detections(
    output: npt.NDArray[np.float32],
    input_size: int = _DEFAULT_INPUT_SIZE,
    min_confidence: float = 0.45,
    iou_threshold: float = 0.45,
) -> list[VisionDetection]:
    """Parse (1, 84, N) YOLOv8/YOLO11 ONNX output into filtered NMS detections."""
    preds = np.asarray(output, dtype=np.float32).squeeze(0)
    if preds.ndim != 2 or preds.shape[0] < 5:
        return []

    # Transpose to (N, 4 + num_classes)
    rows = preds.T
    class_scores = rows[:, 4:]
    target_ids = sorted(COCO_ID_TO_VISION_CLASS)
    if class_scores.shape[1] <= max(target_ids):
        return []

    target_scores = class_scores[:, target_ids]
    best_local_idx = np.argmax(target_scores, axis=1)
    best_scores = target_scores[np.arange(len(rows)), best_local_idx]
    mask = best_scores >= min_confidence
    if not np.any(mask):
        return []

    candidates: list[VisionDetection] = []
    scale = float(input_size) if input_size > 0 else 1.0
    for row, local_idx, score in zip(
        rows[mask],
        best_local_idx[mask],
        best_scores[mask],
        strict=True,
    ):
        class_id = target_ids[int(local_idx)]
        vision_cls = COCO_ID_TO_VISION_CLASS[class_id]
        cx, cy, w, h = float(row[0]), float(row[1]), float(row[2]), float(row[3])
        bbox = BoundingBox(
            x1=max(0.0, min(1.0, (cx - w / 2.0) / scale)),
            y1=max(0.0, min(1.0, (cy - h / 2.0) / scale)),
            x2=max(0.0, min(1.0, (cx + w / 2.0) / scale)),
            y2=max(0.0, min(1.0, (cy + h / 2.0) / scale)),
        )
        area = max(0.0, bbox.x2 - bbox.x1) * max(0.0, bbox.y2 - bbox.y1)
        if area < 0.005 or area > 0.85:
            continue
        candidates.append(
            VisionDetection(
                label=vision_cls.value,
                confidence=round(float(score), 3),
                category=vision_cls,
                bbox=bbox,
            )
        )

    candidates.sort(key=lambda d: d.confidence, reverse=True)
    kept: list[VisionDetection] = []
    for det in candidates:
        if all(
            other.category != det.category or _iou(other.bbox, det.bbox) < iou_threshold
            for other in kept
        ):
            kept.append(det)
    return kept


class YoloOnnxDetector:
    """CPU-only ONNX Runtime wrapper for YOLO11n/YOLOv8n object detection."""

    def __init__(
        self,
        models_dir: Path,
        input_size: int = _DEFAULT_INPUT_SIZE,
        *,
        inference_lock: threading.Lock | None = None,
    ) -> None:
        self._models_dir = models_dir
        self._input_size = input_size
        self._session: object | None = None
        self._input_name: str = ""
        self._warned_missing = False
        self._init_lock = threading.Lock()
        self._inference_lock = inference_lock

    def _find_model_path(self) -> Path | None:
        for name in _MODEL_CANDIDATES:
            candidate = self._models_dir / name
            if candidate.exists():
                return candidate
        return None

    def is_ready(self) -> bool:
        """Return True if a YOLO ONNX model is loaded or available on disk."""
        if self._session is not None:
            return True
        with self._init_lock:
            if self._session is not None:
                return True
            model_path = self._find_model_path()
            if model_path is None:
                if not self._warned_missing:
                    logger.info(
                        "YOLO vision model not found in %s; vision detection disabled",
                        self._models_dir,
                    )
                    self._warned_missing = True
                return False

            import onnxruntime as ort  # type: ignore[import-untyped]

            opts = ort.SessionOptions()
            opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            opts.intra_op_num_threads = 2
            opts.inter_op_num_threads = 1
            opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
            session = ort.InferenceSession(
                str(model_path),
                sess_options=opts,
                providers=["CPUExecutionProvider"],
            )
            input_meta = session.get_inputs()[0]
            self._input_name = str(input_meta.name)
            shape = input_meta.shape
            if isinstance(shape, (list, tuple)) and len(shape) == 4 and isinstance(shape[2], int):
                self._input_size = int(shape[2])
            self._session = session
            return True

    def detect_jpeg(
        self,
        jpeg_bytes: bytes,
        min_confidence: float = 0.45,
    ) -> list[VisionDetection]:
        """Run YOLO ONNX inference on a JPEG frame and return target detections."""
        if not self.is_ready():
            return []

        assert self._session is not None
        tensor = decode_rgb_tensor(jpeg_bytes, input_size=self._input_size)
        if self._inference_lock is not None:
            with self._inference_lock:
                outputs = self._session.run(None, {self._input_name: tensor})  # type: ignore[attr-defined]
        else:
            outputs = self._session.run(None, {self._input_name: tensor})  # type: ignore[attr-defined]
        return parse_yolo_detections(
            np.asarray(outputs[0], dtype=np.float32),
            input_size=self._input_size,
            min_confidence=min_confidence,
        )
