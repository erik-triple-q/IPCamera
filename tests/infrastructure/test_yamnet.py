"""Unit tests for YAMNet ONNX classifier helpers and graceful fallback."""

import struct
from pathlib import Path

import numpy as np

from ipcamera.domain.audio_classes import AUDIOSET_TO_GROUP, AudioClassGroup
from ipcamera.infrastructure.yamnet import (
    YamnetOnnxClassifier,
    load_yamnet_class_names,
    pcm16_to_float32_waveform,
)


def test_pcm16_to_float32_waveform_normalizes_and_pads() -> None:
    pcm = struct.pack("<4h", 32767, -32768, 0, 16384)
    wav = pcm16_to_float32_waveform(pcm)
    assert wav.dtype == np.float32
    assert len(wav) == 15600
    assert np.isclose(wav[-4], 32767 / 32768.0, atol=1e-4)
    assert np.isclose(wav[-3], -1.0, atol=1e-4)
    assert wav[0] == 0.0


def test_load_yamnet_class_names_and_category_mapping(tmp_path: Path) -> None:
    csv_file = tmp_path / "yamnet_class_map.csv"
    csv_file.write_text(
        "index,mid,display_name\n0,/m/09x0r,Speech\n1,/m/07qrkrw,Meow\n2,/m/05tny_,Bark\n",
        encoding="utf-8",
    )
    names = load_yamnet_class_names(csv_file)
    assert names == ["Speech", "Meow", "Bark"]
    assert AUDIOSET_TO_GROUP["Speech"] == AudioClassGroup.SPEECH
    assert AUDIOSET_TO_GROUP["Meow"] == AudioClassGroup.CAT
    assert AUDIOSET_TO_GROUP["Bark"] == AudioClassGroup.DOG


def test_classifier_returns_none_gracefully_when_model_missing(tmp_path: Path) -> None:
    clf = YamnetOnnxClassifier(models_dir=tmp_path)
    assert clf.is_ready() is False
    assert clf.classify_pcm16(b"\x00\x00" * 100) is None
