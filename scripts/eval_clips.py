"""Evaluate YAMNet audio and YOLO11n vision confidence on recorded MP4 clips."""

import argparse
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

from ipcamera.infrastructure.yamnet import YamnetOnnxClassifier
from ipcamera.infrastructure.yolo_vision import YoloOnnxDetector

_WINDOW_BYTES = 15600 * 2  # 0.975s at 16 kHz mono int16
_STEP_BYTES = 8000 * 2  # 0.5s hop
_THRESHOLDS = (0.30, 0.40, 0.50, 0.60)


def _extract_pcm16(clip_path: Path) -> bytes:
    proc = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(clip_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "s16le",
            "pipe:1",
        ],
        capture_output=True,
        check=False,
    )
    return proc.stdout if proc.returncode == 0 else b""


def _extract_frames(clip_path: Path, out_dir: Path) -> list[Path]:
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(clip_path),
            "-vf",
            "fps=1",
            "-q:v",
            "5",
            str(out_dir / "frame_%04d.jpg"),
        ],
        capture_output=True,
        check=False,
    )
    return sorted(out_dir.glob("frame_*.jpg"))


def _evaluate_clip(
    clip_path: Path,
    yamnet: YamnetOnnxClassifier,
    yolo: YoloOnnxDetector,
) -> tuple[str, float, str, float]:
    pcm = _extract_pcm16(clip_path)
    best_audio_label = "-"
    best_audio_conf = 0.0
    if yamnet.is_ready() and len(pcm) >= _WINDOW_BYTES:
        for offset in range(0, len(pcm) - _WINDOW_BYTES + 1, _STEP_BYTES):
            res = yamnet.classify_pcm16(pcm[offset : offset + _WINDOW_BYTES])
            if res is not None and res.category is not None and res.confidence > best_audio_conf:
                best_audio_conf = res.confidence
                best_audio_label = f"{res.category.value}:{res.label}"

    best_vis_label = "-"
    best_vis_conf = 0.0
    if yolo.is_ready():
        with tempfile.TemporaryDirectory() as tmp:
            for frame_path in _extract_frames(clip_path, Path(tmp)):
                for det in yolo.detect_jpeg(frame_path.read_bytes(), min_confidence=0.25):
                    if det.confidence > best_vis_conf:
                        best_vis_conf = det.confidence
                        best_vis_label = det.category.value

    return best_audio_label, best_audio_conf, best_vis_label, best_vis_conf


def main() -> None:
    """Run offline evaluation across MP4 clips in recordings/."""
    parser = argparse.ArgumentParser(description="Evaluate YAMNet & YOLO on recorded clips.")
    parser.add_argument("--recordings", type=Path, default=Path("recordings"))
    parser.add_argument("--models", type=Path, default=Path("models"))
    parser.add_argument("--limit", type=int, default=20)
    args = parser.parse_args()

    clips = sorted(
        (p for p in args.recordings.rglob("*.mp4") if not p.name.startswith(".")),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )[: args.limit]
    if not clips:
        print(f"No .mp4 clips found in {args.recordings}")
        return

    yamnet = YamnetOnnxClassifier(args.models)
    yolo = YoloOnnxDetector(args.models)
    audio_confs: list[float] = []
    vis_confs: list[float] = []
    reason_counts: Counter[str] = Counter()

    print(f"{'Clip':<42} {'Audio top':<28} {'Conf':>6}  {'Vision top':<12} {'Conf':>6}")
    print("-" * 100)
    for clip in clips:
        parts = clip.stem.split("_")
        reason = parts[2] if len(parts) >= 4 else "?"
        reason_counts[reason] += 1
        a_lbl, a_conf, v_lbl, v_conf = _evaluate_clip(clip, yamnet, yolo)
        audio_confs.append(a_conf)
        vis_confs.append(v_conf)
        print(f"{clip.name[:41]:<42} {a_lbl[:27]:<28} {a_conf:6.2f}  {v_lbl:<12} {v_conf:6.2f}")

    print("\nTrigger reasons:", dict(reason_counts))
    print("Threshold calibration (clips passing):")
    for thr in _THRESHOLDS:
        a_pass = sum(1 for c in audio_confs if c >= thr)
        v_pass = sum(1 for c in vis_confs if c >= thr)
        print(f"  >= {thr:.2f} -> Audio: {a_pass}/{len(clips)} | Vision: {v_pass}/{len(clips)}")


if __name__ == "__main__":
    main()
