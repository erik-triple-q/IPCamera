"""Probe configured camera audio streams via go2rtc RTSP and print calibration advice."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from ipcamera.infrastructure.camera_config import YamlCameraRepository
from ipcamera.infrastructure.settings import AppSettings
from ipcamera.infrastructure.sqlite_repo import SqliteStorage


def _probe_stream(rtsp_url: str) -> dict[str, object] | None:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-rtsp_transport",
        "tcp",
        "-select_streams",
        "a:0",
        "-show_entries",
        "stream=codec_name,sample_rate,channels,bit_rate",
        "-of",
        "json",
        rtsp_url,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=8, check=False)
    if res.returncode != 0:
        return None
    data = json.loads(res.stdout or "{}")
    streams = data.get("streams") or []
    return streams[0] if streams else {}


def _advise(stream: dict[str, object] | None) -> str:
    if stream is None:
        return "unreachable (is `make run` / go2rtc active?)"
    if not stream:
        return "no audio stream detected"
    codec = str(stream.get("codec_name") or "unknown")
    rate = int(str(stream.get("sample_rate") or 0) or 0)
    if codec.startswith("pcm_") or (0 < rate < 16000):
        return (
            "telephony/low-rate source -> switch camera UI to AAC >=16kHz if supported; "
            "recorder resamples to 48kHz AAC 128k"
        )
    if codec == "aac" and rate >= 16000:
        return "clean AAC source -> eligible for zero-transcode `-c:a copy`"
    return "transcoded by recorder to 48kHz mono AAC 128k with async resample"


def main() -> int:
    cfg = AppSettings()
    db_path = Path(cfg.data_dir) / "ipcamera.db"
    storage = SqliteStorage(db_path)
    repo = YamlCameraRepository(cfg.cameras_file, storage)
    cameras = [c for c in repo.list_all() if c.enabled]
    if not cameras:
        print("No enabled cameras configured.")
        return 0

    for cam in cameras:
        relay_url = f"rtsp://127.0.0.1:{cfg.go2rtc_rtsp_port}/{cam.id}"
        stream = _probe_stream(relay_url)
        source = "go2rtc"
        if stream is None and cam.rtsp_url:
            stream = _probe_stream(cam.rtsp_url)
            source = "direct"
        if stream:
            codec = stream.get("codec_name", "?")
            rate = stream.get("sample_rate", "?")
            ch = stream.get("channels", "?")
            br = stream.get("bit_rate", "?")
            info = f"codec={codec} rate={rate}Hz ch={ch} bitrate={br} ({source})"
        elif stream == {}:
            info = f"no audio track ({source})"
        else:
            info = "probe failed"
        print(f"[{cam.id}] {cam.name}: {info}\n  -> {_advise(stream)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
