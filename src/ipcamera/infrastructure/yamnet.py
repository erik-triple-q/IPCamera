"""YAMNet ONNX Runtime audio classifier adapter with pure-NumPy Log-Mel frontend."""

import csv
import logging
from pathlib import Path

import numpy as np
import numpy.typing as npt

from ipcamera.domain.audio_classes import AUDIOSET_TO_GROUP, AudioClassification

logger = logging.getLogger(__name__)

_SAMPLE_RATE = 16000
_EXPECTED_SAMPLES = 15600  # 0.975s at 16 kHz
_FRAME_LEN = 400  # 25 ms
_HOP_LEN = 160  # 10 ms
_N_FFT = 512
_NUM_FRAMES = 96
_NUM_MEL_BINS = 64
_MEL_MIN_HZ = 125.0
_MEL_MAX_HZ = 7500.0
_LOG_OFFSET = 0.001
_MAPPED_FALLBACK_MIN_SCORE = 0.20
_MAPPED_FALLBACK_MIN_RATIO = 0.50


def _hz_to_mel(hz: npt.NDArray[np.float64] | float) -> npt.NDArray[np.float64]:
    return np.asarray(1127.0 * np.log1p(np.asarray(hz, dtype=np.float64) / 700.0))


def _build_mel_filterbank() -> npt.NDArray[np.float32]:
    num_spectrogram_bins = _N_FFT // 2 + 1
    linear_freqs = np.linspace(0.0, _SAMPLE_RATE / 2.0, num_spectrogram_bins)
    spectrogram_mel = _hz_to_mel(linear_freqs)[:, np.newaxis]

    mel_edges = np.linspace(
        float(_hz_to_mel(_MEL_MIN_HZ)),
        float(_hz_to_mel(_MEL_MAX_HZ)),
        _NUM_MEL_BINS + 2,
    )
    lower = mel_edges[:-2][np.newaxis, :]
    center = mel_edges[1:-1][np.newaxis, :]
    upper = mel_edges[2:][np.newaxis, :]

    up_slope = (spectrogram_mel - lower) / (center - lower)
    down_slope = (upper - spectrogram_mel) / (upper - center)
    fb = np.maximum(0.0, np.minimum(up_slope, down_slope))
    fb[0, :] = 0.0  # Exclude DC bin per YAMNet spec
    return fb.astype(np.float32)


_MEL_FILTERBANK = _build_mel_filterbank()
_HANN_WINDOW = np.hanning(_FRAME_LEN + 1)[:-1].astype(np.float32)


def pcm16_to_float32_waveform(pcm_bytes: bytes) -> npt.NDArray[np.float32]:
    """Convert 16 kHz mono signed int16 PCM bytes to normalized [-1.0, 1.0] float32."""
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if usable == 0:
        return np.zeros(_EXPECTED_SAMPLES, dtype=np.float32)

    raw = np.frombuffer(pcm_bytes[:usable], dtype="<i2").astype(np.float32) / 32768.0
    if len(raw) >= _EXPECTED_SAMPLES:
        return raw[-_EXPECTED_SAMPLES:]
    padded = np.zeros(_EXPECTED_SAMPLES, dtype=np.float32)
    padded[-len(raw) :] = raw
    return padded


def waveform_to_log_mel_patch(waveform: npt.NDArray[np.float32]) -> npt.NDArray[np.float32]:
    """Compute a (1, 1, 96, 64) Log-Mel spectrogram patch matching YAMNet ONNX."""
    starts = np.arange(_NUM_FRAMES) * _HOP_LEN
    indices = starts[:, np.newaxis] + np.arange(_FRAME_LEN)[np.newaxis, :]
    frames = waveform[indices] * _HANN_WINDOW
    mag = np.abs(np.fft.rfft(frames, n=_N_FFT)).astype(np.float32)
    mel = mag @ _MEL_FILTERBANK
    log_mel = np.log(mel + _LOG_OFFSET).astype(np.float32)
    return log_mel[np.newaxis, np.newaxis, :, :]


def load_yamnet_class_names(csv_path: Path) -> list[str]:
    """Parse YAMNet class_map.csv display_name column in index order."""
    names: list[str] = []
    with csv_path.open("r", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            names.append(row["display_name"])
    return names


def select_best_classification(
    scores: npt.NDArray[np.float32],
    class_names: list[str],
    mapped_indices: list[int] | None = None,
) -> AudioClassification:
    """Pick top AudioSet label, preferring a strong mapped target over generic parents."""
    top_idx = int(np.argmax(scores))
    top_score = float(scores[top_idx])
    top_label = class_names[top_idx] if top_idx < len(class_names) else f"class_{top_idx}"
    top_category = AUDIOSET_TO_GROUP.get(top_label)

    if top_category is None and top_label != "Silence":
        indices = (
            mapped_indices
            if mapped_indices is not None
            else [
                i
                for i, name in enumerate(class_names)
                if i < len(scores) and name in AUDIOSET_TO_GROUP
            ]
        )
        if indices:
            best_mapped_idx = max(indices, key=lambda i: float(scores[i]))
            best_mapped_score = float(scores[best_mapped_idx])
            if (
                best_mapped_score >= _MAPPED_FALLBACK_MIN_SCORE
                and best_mapped_score >= top_score * _MAPPED_FALLBACK_MIN_RATIO
            ):
                mapped_label = class_names[best_mapped_idx]
                return AudioClassification(
                    label=mapped_label,
                    confidence=round(best_mapped_score, 3),
                    category=AUDIOSET_TO_GROUP[mapped_label],
                )

    return AudioClassification(
        label=top_label,
        confidence=round(top_score, 3),
        category=top_category,
    )


class YamnetOnnxClassifier:
    """CPU-only ONNX Runtime wrapper for Google YAMNet AudioSet classification."""

    def __init__(self, models_dir: Path) -> None:
        self._model_path = models_dir / "yamnet.onnx"
        self._class_map_path = models_dir / "yamnet_class_map.csv"
        self._session: object | None = None
        self._input_name: str = ""
        self._class_names: list[str] = []
        self._mapped_indices: list[int] = []
        self._warned_missing = False

    def is_ready(self) -> bool:
        """Return True if the ONNX model and class map are loaded or available."""
        if self._session is not None:
            return True
        if not self._model_path.exists() or not self._class_map_path.exists():
            if not self._warned_missing:
                logger.info(
                    "YAMNet model not found in %s; AI audio classification disabled",
                    self._model_path.parent,
                )
                self._warned_missing = True
            return False

        import onnxruntime as ort  # type: ignore[import-untyped]

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        opts.inter_op_num_threads = 1
        session = ort.InferenceSession(
            str(self._model_path),
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        self._input_name = str(session.get_inputs()[0].name)
        self._class_names = load_yamnet_class_names(self._class_map_path)
        self._mapped_indices = [
            i for i, name in enumerate(self._class_names) if name in AUDIOSET_TO_GROUP
        ]
        self._session = session
        return True

    def classify_pcm16(self, pcm_bytes: bytes) -> AudioClassification | None:
        """Classify a 16 kHz mono PCM16 window and return the top AudioSet prediction."""
        if not self.is_ready():
            return None

        assert self._session is not None
        waveform = pcm16_to_float32_waveform(pcm_bytes)
        patch = waveform_to_log_mel_patch(waveform)
        outputs = self._session.run(None, {self._input_name: patch})  # type: ignore[attr-defined]
        scores = np.asarray(outputs[0], dtype=np.float32).squeeze()
        return select_best_classification(scores, self._class_names, self._mapped_indices)
