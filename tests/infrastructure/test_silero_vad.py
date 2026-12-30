"""Unit tests for Silero VAD v5 ONNX streaming adapter."""

import struct
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt

from ipcamera.infrastructure.silero_vad import SileroVadOnnxDetector


class _FakeVadSession:
    def __init__(self, probs: list[float]) -> None:
        self._probs = probs
        self.calls: list[dict[str, npt.NDArray[Any]]] = []

    def run(
        self,
        _output_names: object,
        feeds: dict[str, npt.NDArray[Any]],
    ) -> tuple[npt.NDArray[np.float32], npt.NDArray[np.float32]]:
        idx = len(self.calls)
        self.calls.append({k: v.copy() for k, v in feeds.items()})
        prob = self._probs[idx] if idx < len(self._probs) else self._probs[-1]
        out = np.array([[prob]], dtype=np.float32)
        next_state = np.full((2, 1, 128), float(idx + 1), dtype=np.float32)
        return out, next_state


def test_silero_vad_returns_none_when_model_missing(tmp_path: Path) -> None:
    detector = SileroVadOnnxDetector(tmp_path)
    assert detector.is_ready() is False
    assert detector.speech_probability("cam1", b"\x00" * 3200) is None


def test_silero_vad_streams_512_chunks_with_64_sample_context_and_state_isolation(
    tmp_path: Path,
) -> None:
    detector = SileroVadOnnxDetector(tmp_path)
    fake_session = _FakeVadSession([0.2, 0.85, 0.4, 0.1, 0.3])
    detector._session = fake_session

    pcm = struct.pack("<1600h", *(i % 1000 for i in range(1600)))
    peak = detector.speech_probability("cam1", pcm)

    assert peak == 0.85
    assert len(fake_session.calls) == 3

    c1, c2, c3 = fake_session.calls
    for call in (c1, c2, c3):
        assert call["input"].shape == (1, 576)
        assert call["state"].shape == (2, 1, 128)
        assert call["sr"].shape == ()
        assert int(call["sr"]) == 16000

    # First call starts with zeroed context and state; subsequent calls chain context and stateN.
    assert np.all(c1["input"][0, :64] == 0.0)
    assert np.all(c1["state"] == 0.0)
    assert np.allclose(c2["input"][0, :64], c1["input"][0, -64:])
    assert np.all(c2["state"] == 1.0)
    assert np.allclose(c3["input"][0, :64], c2["input"][0, -64:])
    assert np.all(c3["state"] == 2.0)

    # Independent camera starts clean without inheriting cam1 state or context.
    detector.speech_probability("cam2", struct.pack("<512h", *([100] * 512)))
    cam2_call = fake_session.calls[3]
    assert np.all(cam2_call["input"][0, :64] == 0.0)
    assert np.all(cam2_call["state"] == 0.0)

    # Reset clears only cam1 (tail, context, and state).
    detector.reset("cam1")
    detector.speech_probability("cam1", struct.pack("<512h", *([50] * 512)))
    cam1_reset_call = fake_session.calls[4]
    assert np.all(cam1_reset_call["input"][0, :64] == 0.0)
    assert np.all(cam1_reset_call["state"] == 0.0)
    assert "cam2" in detector._states
