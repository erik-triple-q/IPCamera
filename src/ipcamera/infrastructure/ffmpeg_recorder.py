"""FFmpeg-based zero-transcode MP4 clip recorder with rolling pre-roll buffer."""

import asyncio
import contextlib
import logging
import math
import shutil
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ipcamera.application.ports import Clock
from ipcamera.domain.models import RecordingClip

logger = logging.getLogger(__name__)

_SEGMENT_SECONDS = 2


@dataclass
class _PreRollBuffer:
    camera_id: str
    pre_roll_seconds: float
    buffer_dir: Path
    process: asyncio.subprocess.Process


@dataclass
class _ActiveRecording:
    clip_id: str
    started_at: datetime
    trigger_reason: str
    main_path: Path
    final_path: Path
    preroll_files: list[Path]
    process: asyncio.subprocess.Process


class FfmpegClipRecorder:
    """Records video (stream copy) + audio (AAC) MP4 clips with optional pre-roll."""

    def __init__(
        self,
        recordings_dir: Path,
        clock: Clock,
        preroll_dir: Path | None = None,
        rtsp_host: str = "127.0.0.1",
        rtsp_port: int = 8554,
    ) -> None:
        self._recordings_dir = recordings_dir
        self._clock = clock
        self._preroll_dir = preroll_dir or (recordings_dir / ".preroll")
        self._rtsp_host = rtsp_host
        self._rtsp_port = rtsp_port
        self._buffers: dict[str, _PreRollBuffer] = {}
        self._active: dict[str, _ActiveRecording] = {}

    async def start_buffer(self, camera_id: str, pre_roll_seconds: float) -> None:
        """Start a rolling pre-roll segment buffer in RAM/temp storage."""
        await self.stop_buffer(camera_id)
        if pre_roll_seconds <= 0.0:
            return

        cam_buf = self._preroll_dir / camera_id
        shutil.rmtree(cam_buf, ignore_errors=True)
        cam_buf.mkdir(parents=True, exist_ok=True)

        keep_segments = max(2, math.ceil(pre_roll_seconds / _SEGMENT_SECONDS))
        wrap_count = keep_segments + 2
        rtsp_url = f"rtsp://{self._rtsp_host}:{self._rtsp_port}/{camera_id}"

        proc = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-rtsp_transport",
            "tcp",
            "-i",
            rtsp_url,
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-f",
            "segment",
            "-segment_time",
            str(_SEGMENT_SECONDS),
            "-segment_wrap",
            str(wrap_count),
            "-reset_timestamps",
            "1",
            "-segment_format",
            "mp4",
            str(cam_buf / "seg_%02d.mp4"),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        self._buffers[camera_id] = _PreRollBuffer(
            camera_id=camera_id,
            pre_roll_seconds=pre_roll_seconds,
            buffer_dir=cam_buf,
            process=proc,
        )

    async def stop_buffer(self, camera_id: str) -> None:
        """Stop the rolling pre-roll buffer and remove temporary segment files."""
        buf = self._buffers.pop(camera_id, None)
        if buf is None:
            return
        if buf.process.returncode is None:
            buf.process.terminate()
            with contextlib.suppress(ProcessLookupError, TimeoutError):
                await asyncio.wait_for(buf.process.wait(), timeout=3.0)
        shutil.rmtree(buf.buffer_dir, ignore_errors=True)

    async def start(
        self,
        camera_id: str,
        started_at: datetime,
        folder_name: str | None = None,
        trigger_reason: str = "audio",
        stream_name: str | None = None,
    ) -> None:
        """Snapshot pre-roll segments and start recording the main MP4 clip."""
        if camera_id in self._active:
            return

        cam_dir = self._recordings_dir / (folder_name or camera_id)
        cam_dir.mkdir(parents=True, exist_ok=True)
        clip_id = f"{started_at.strftime('%Y%m%d_%H%M%S')}_{trigger_reason}_{uuid.uuid4().hex[:8]}"
        main_path = cam_dir / f".{clip_id}_main.mp4"
        final_path = cam_dir / f"{clip_id}.mp4"
        preroll_files = self._snapshot_preroll(camera_id, clip_id)
        rtsp_url = f"rtsp://{self._rtsp_host}:{self._rtsp_port}/{stream_name or camera_id}"

        proc = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-rtsp_transport",
            "tcp",
            "-i",
            rtsp_url,
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-movflags",
            "+frag_keyframe+empty_moov",
            "-f",
            "mp4",
            str(main_path),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        self._active[camera_id] = _ActiveRecording(
            clip_id=clip_id,
            started_at=started_at,
            trigger_reason=trigger_reason,
            main_path=main_path,
            final_path=final_path,
            preroll_files=preroll_files,
            process=proc,
        )

    async def stop(self, camera_id: str, peak_dbfs: float) -> RecordingClip | None:
        """Finalize the active recording, prepend pre-roll if available, and return metadata."""
        active = self._active.pop(camera_id, None)
        if active is None:
            return None

        await self._stop_process(active.process, camera_id)

        if not active.main_path.exists() or active.main_path.stat().st_size == 0:
            logger.warning("Empty recording discarded for %s", camera_id)
            active.main_path.unlink(missing_ok=True)
            self._cleanup_preroll_snapshot(active.preroll_files)
            return None

        await self._assemble_clip(active)
        if not active.final_path.exists() or active.final_path.stat().st_size == 0:
            return None

        duration = max(0.0, (self._clock.now() - active.started_at).total_seconds())
        return RecordingClip(
            id=active.clip_id,
            camera_id=camera_id,
            started_at=active.started_at,
            duration_seconds=round(duration, 2),
            peak_dbfs=peak_dbfs,
            file_path=active.final_path,
            trigger_reason=active.trigger_reason,
        )

    def _snapshot_preroll(self, camera_id: str, clip_id: str) -> list[Path]:
        buf = self._buffers.get(camera_id)
        if buf is None or not buf.buffer_dir.exists():
            return []

        segments = sorted(
            (p for p in buf.buffer_dir.glob("seg_*.mp4") if p.stat().st_size > 0),
            key=lambda p: p.stat().st_mtime,
        )
        # Exclude the newest segment because ffmpeg may still be writing to it
        completed = segments[:-1]
        if not completed:
            return []

        max_segments = max(1, math.ceil(buf.pre_roll_seconds / _SEGMENT_SECONDS))
        selected = completed[-max_segments:]

        snap_dir = buf.buffer_dir / f".snap_{clip_id}"
        snap_dir.mkdir(parents=True, exist_ok=True)
        copied: list[Path] = []
        for idx, src in enumerate(selected):
            dst = snap_dir / f"pre_{idx:02d}.mp4"
            shutil.copy2(src, dst)
            copied.append(dst)
        return copied

    async def _assemble_clip(self, active: _ActiveRecording) -> None:
        if not active.preroll_files:
            active.main_path.replace(active.final_path)
            return

        concat_list = active.preroll_files[0].parent / "concat.txt"
        lines = [f"file '{p.resolve()}'" for p in [*active.preroll_files, active.main_path]]
        concat_list.write_text("\n".join(lines) + "\n", encoding="utf-8")

        proc = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_list),
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            str(active.final_path),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await proc.communicate()
        self._cleanup_preroll_snapshot(active.preroll_files)

        if proc.returncode != 0 or not active.final_path.exists():
            logger.warning(
                "Pre-roll concat failed for %s (%s); keeping main clip",
                active.clip_id,
                stderr.decode(errors="replace").strip(),
            )
            active.final_path.unlink(missing_ok=True)
            active.main_path.replace(active.final_path)
        else:
            active.main_path.unlink(missing_ok=True)

    @staticmethod
    def _cleanup_preroll_snapshot(preroll_files: list[Path]) -> None:
        if preroll_files:
            shutil.rmtree(preroll_files[0].parent, ignore_errors=True)

    @staticmethod
    async def _stop_process(proc: asyncio.subprocess.Process, camera_id: str) -> None:
        if proc.returncode is not None:
            return
        if proc.stdin is not None:
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                proc.stdin.write(b"q\n")
                await proc.stdin.drain()
        try:
            await asyncio.wait_for(proc.wait(), timeout=5.0)
        except TimeoutError:
            logger.warning("ffmpeg recorder did not stop gracefully for %s; terminating", camera_id)
            proc.terminate()
            await proc.wait()
