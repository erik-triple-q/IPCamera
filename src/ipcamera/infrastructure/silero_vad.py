"""Silero VAD v5 ONNX Runtime streaming voice activity detector."""

import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import numpy.typing as npt

logger = logging.getLogger(__name__)

_SAMPLE_RATE = 16000
_FRAME_SAMPLES = 512  # 32 ms at 16 kHz
_CONTEXT_SAMPLES = 64  # Trailing context required by Silero VAD v5
_STATE_SHAPE = (2, 1, 128)
_SR_TENSOR = np.array(_SAMPLE_RATE, dtype=np.int64)


@dataclass(slots=True)
class _CameraVadState:
    state: npt.NDArray[np.float32] = field(
        default_factory=lambda: np.zeros(_STATE_SHAPE, dtype=np.float32)
    )
    context: npt.NDArray[np.float32] = field(
        default_factory=lambda: np.zeros((1, _CONTEXT_SAMPLES), dtype=np.float32)
    )
    tail: npt.NDArray[np.float32] = field(
        default_factory=lambda: np.empty(0, dtype=np.float32)
    )


class SileroVadOnnxDetector:
    """CPU-only ONNX Runtime wrapper for stateful per-camera Silero VAD v5."""

    def __init__(
        self,
        models_dir: Path,
        *,
        inference_lock: threading.Lock | None = None,
    ) -> None:
        self._model_path = models_dir / "silero_vad.onnx"
        self._session: object | None = None
        self._warned_missing = False
        self._init_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._inference_lock = inference_lock
        self._states: dict[str, _CameraVadState] = {}

    def is_ready(self) -> bool:
        """Return True if the Silero VAD ONNX model is loaded or available on disk."""
        if self._session is not None:
            return True
        with self._init_lock:
            if self._session is not None:
                return True
            if not self._model_path.exists():
                if not self._warned_missing:
                    logger.info(
                        "Silero VAD model not found in %s; VAD filtering disabled",
                        self._model_path.parent,
                    )
                    self._warned_missing = True
                return False

            import onnxruntime as ort  # type: ignore[import-untyped]

            opts = ort.SessionOptions()
            opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            opts.intra_op_num_threads = 1
            opts.inter_op_num_threads = 1
            opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
            self._session = ort.InferenceSession(
                str(self._model_path),
                sess_options=opts,
                providers=["CPUExecutionProvider"],
            )
            return True

    def speech_probability(self, camera_id: str, pcm16_bytes: bytes) -> float | None:
        """Process a 16 kHz mono PCM16 chunk and return peak speech probability."""
        if not self.is_ready():
            return None

        usable = len(pcm16_bytes) - (len(pcm16_bytes) % 2)
        if usable == 0:
            return 0.0
        chunk = np.frombuffer(pcm16_bytes[:usable], dtype="<i2").astype(np.float32) / 32768.0

        with self._state_lock:
            assert self._session is not None
            cam_state = self._states.setdefault(camera_id, _CameraVadState())
            samples = np.concatenate([cam_state.tail, chunk]) if cam_state.tail.size else chunk
            offset = 0
            peak_prob = 0.0
            ran_any = False

            while offset + _FRAME_SAMPLES <= samples.size:
                frame = samples[offset : offset + _FRAME_SAMPLES].reshape(1, _FRAME_SAMPLES)
                x = np.concatenate([cam_state.context, frame], axis=1)
                feeds = {"input": x, "state": cam_state.state, "sr": _SR_TENSOR}
                if self._inference_lock is not None:
                    with self._inference_lock:
                        out, next_state = self._session.run(None, feeds)  # type: ignore[attr-defined]
                else:
                    out, next_state = self._session.run(None, feeds)  # type: ignore[attr-defined]
                cam_state.state = np.asarray(next_state, dtype=np.float32)
                cam_state.context = x[:, -_CONTEXT_SAMPLES:].copy()
                prob = float(np.asarray(out, dtype=np.float32).reshape(-1)[0])
                if prob > peak_prob:
                    peak_prob = prob
                ran_any = True
                offset += _FRAME_SAMPLES

            cam_state.tail = samples[offset:].copy()
            return round(peak_prob, 3) if ran_any else 0.0

    def reset(self, camera_id: str) -> None:
        """Drop recurrent VAD state, context, and trailing samples for ``camera_id``."""
        with self._state_lock:
            self._states.pop(camera_id, None)
