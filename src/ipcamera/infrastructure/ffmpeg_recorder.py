"""FFmpeg-based zero-transcode MP4 clip recorder with rolling pre-roll buffer."""

import asyncio
import contextlib
import logging
import math
import shutil
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from ipcamera.application.ports import Clock
from ipcamera.domain.models import RecordingClip

logger = logging.getLogger(__name__)

_SEGMENT_SECONDS = 2
_VIDEO_TIMESCALE = "90000"
_RTSP_INPUT_FLAGS = ("-fflags", "+genpts+discardcorrupt")
_AUDIO_ENCODE_ARGS = (
    "-af",
    "aresample=async=1:first_pts=0",
    "-c:a",
    "aac",
    "-ar",
    "48000",
    "-ac",
    "1",
    "-b:a",
    "128k",
)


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
    cam_dir: Path
    main_path: Path
    final_path: Path
    preroll_files: list[Path]
    process: asyncio.subprocess.Process
    segment_seconds: float | None = None
    segment_prefix: str = ""
    next_segment_idx: int = 0
    next_chunk_start: datetime | None = None
    on_chunk_ready: Callable[[RecordingClip], Awaitable[None]] | None = None
    watcher_task: asyncio.Task[None] | None = None


class FfmpegClipRecorder:
    """Records video (stream copy) + audio (AAC) MP4 clips with optional pre-roll."""

    def __init__(
        self,
        recordings_dir: Path,
        clock: Clock,
        preroll_dir: Path | None = None,
        rtsp_host: str = "127.0.0.1",
        rtsp_port: int = 8554,
        audio_mode_for: Callable[[str], str] | None = None,
    ) -> None:
        self._recordings_dir = recordings_dir
        self._clock = clock
        self._preroll_dir = preroll_dir or (recordings_dir / ".preroll")
        self._rtsp_host = rtsp_host
        self._rtsp_port = rtsp_port
        self._audio_mode_for = audio_mode_for
        self._auto_modes: dict[str, str] = {}
        self._buffers: dict[str, _PreRollBuffer] = {}
        self._active: dict[str, _ActiveRecording] = {}

    def set_auto_audio_mode(self, camera_id: str, mode: str) -> None:
        """Store the probed optimal audio mode used when camera audio_mode is 'auto'."""
        self._auto_modes[camera_id] = mode

    def effective_audio_mode(self, camera_id: str) -> str:
        """Resolve the active recording audio mode ('copy' or 'resample') for a camera."""
        configured = self._audio_mode_for(camera_id) if self._audio_mode_for else "auto"
        if configured == "auto":
            return self._auto_modes.get(camera_id, "resample")
        return configured

    def _audio_args(self, camera_id: str) -> tuple[str, ...]:
        if self.effective_audio_mode(camera_id) == "copy":
            return ("-c:a", "copy")
        return _AUDIO_ENCODE_ARGS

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
            *_RTSP_INPUT_FLAGS,
            "-rtsp_transport",
            "tcp",
            "-i",
            rtsp_url,
            "-c:v",
            "copy",
            *self._audio_args(camera_id),
            "-avoid_negative_ts",
            "make_zero",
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
            "-segment_format_options",
            f"video_track_timescale={_VIDEO_TIMESCALE}",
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
        segment_seconds: float | None = None,
        on_chunk_ready: Callable[[RecordingClip], Awaitable[None]] | None = None,
    ) -> bool:
        """Snapshot pre-roll segments and start recording the main MP4 clip(s)."""
        if camera_id in self._active:
            return False

        cam_dir = self._recordings_dir / (folder_name or camera_id)
        cam_dir.mkdir(parents=True, exist_ok=True)
        clip_id = f"{started_at.strftime('%Y%m%d_%H%M%S')}_{trigger_reason}_{uuid.uuid4().hex[:8]}"
        main_path = cam_dir / f".{clip_id}_main.mp4"
        final_path = cam_dir / f"{clip_id}.mp4"
        preroll_files = self._snapshot_preroll(camera_id, clip_id)
        rtsp_url = f"rtsp://{self._rtsp_host}:{self._rtsp_port}/{stream_name or camera_id}"

        segmented = segment_seconds is not None and segment_seconds > 0
        segment_prefix = f".{clip_id}_part_"
        if segmented:
            assert segment_seconds is not None
            ffmpeg_args = [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                *_RTSP_INPUT_FLAGS,
                "-rtsp_transport",
                "tcp",
                "-i",
                rtsp_url,
                "-c:v",
                "copy",
                *self._audio_args(camera_id),
                "-avoid_negative_ts",
                "make_zero",
                "-f",
                "segment",
                "-segment_time",
                str(max(1, int(segment_seconds))),
                "-reset_timestamps",
                "1",
                "-segment_format",
                "mp4",
                "-segment_format_options",
                f"movflags=+faststart:video_track_timescale={_VIDEO_TIMESCALE}",
                str(cam_dir / f"{segment_prefix}%04d.mp4"),
            ]
        else:
            ffmpeg_args = [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                *_RTSP_INPUT_FLAGS,
                "-rtsp_transport",
                "tcp",
                "-i",
                rtsp_url,
                "-c:v",
                "copy",
                *self._audio_args(camera_id),
                "-avoid_negative_ts",
                "make_zero",
                "-video_track_timescale",
                _VIDEO_TIMESCALE,
                "-movflags",
                "+frag_keyframe+empty_moov",
                "-f",
                "mp4",
                str(main_path),
            ]

        proc = await asyncio.create_subprocess_exec(
            *ffmpeg_args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        active = _ActiveRecording(
            clip_id=clip_id,
            started_at=started_at,
            trigger_reason=trigger_reason,
            cam_dir=cam_dir,
            main_path=main_path,
            final_path=final_path,
            preroll_files=preroll_files,
            process=proc,
            segment_seconds=segment_seconds if segmented else None,
            segment_prefix=segment_prefix if segmented else "",
            next_chunk_start=started_at,
            on_chunk_ready=on_chunk_ready,
        )
        if segmented:
            active.watcher_task = asyncio.create_task(
                self._watch_segments(camera_id, active),
                name=f"segment-watcher-{camera_id}",
            )
        self._active[camera_id] = active
        return True

    async def stop(self, camera_id: str, peak_dbfs: float) -> RecordingClip | None:
        """Finalize the active recording, prepend pre-roll if available, and return metadata."""
        active = self._active.pop(camera_id, None)
        if active is None:
            return None

        if active.watcher_task is not None:
            active.watcher_task.cancel()
            await asyncio.gather(active.watcher_task, return_exceptions=True)

        await self._stop_process(active.process, camera_id)

        if active.segment_seconds is not None:
            return await self._flush_completed_segments(
                camera_id,
                active,
                include_last=True,
                peak_dbfs=peak_dbfs,
            )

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

    async def _watch_segments(self, camera_id: str, active: _ActiveRecording) -> None:
        while True:
            await asyncio.sleep(2.0)
            try:
                await self._flush_completed_segments(
                    camera_id,
                    active,
                    include_last=False,
                    peak_dbfs=-90.0,
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Segment watcher error for camera %s", camera_id)

    async def _flush_completed_segments(
        self,
        camera_id: str,
        active: _ActiveRecording,
        *,
        include_last: bool,
        peak_dbfs: float,
    ) -> RecordingClip | None:
        part_files = sorted(active.cam_dir.glob(f"{active.segment_prefix}*.mp4"))
        ready = part_files if include_last else part_files[:-1]
        last_clip: RecordingClip | None = None

        for idx, part_path in enumerate(ready):
            if not part_path.exists() or part_path.stat().st_size == 0:
                part_path.unlink(missing_ok=True)
                continue

            chunk_start = active.next_chunk_start or active.started_at
            duration = await self._probe_duration(part_path)
            if duration <= 0.0:
                fallback = active.segment_seconds or 0.0
                elapsed = max(0.0, (self._clock.now() - chunk_start).total_seconds())
                duration = min(fallback, elapsed) if fallback > 0 else elapsed
            active.next_chunk_start = chunk_start + timedelta(seconds=duration)

            chunk_id = (
                f"{chunk_start.strftime('%Y%m%d_%H%M%S')}_{active.trigger_reason}_"
                f"{uuid.uuid4().hex[:8]}"
            )
            final_path = active.cam_dir / f"{chunk_id}.mp4"
            if active.next_segment_idx == 0 and active.preroll_files:
                await self._concat_preroll(active.preroll_files, part_path, final_path, chunk_id)
                active.preroll_files = []
            else:
                part_path.replace(final_path)
            active.next_segment_idx += 1

            if not final_path.exists() or final_path.stat().st_size == 0:
                continue

            clip = RecordingClip(
                id=chunk_id,
                camera_id=camera_id,
                started_at=chunk_start,
                duration_seconds=round(duration, 2),
                peak_dbfs=peak_dbfs,
                file_path=final_path,
                trigger_reason=active.trigger_reason,
            )
            is_final_item = include_last and idx == len(ready) - 1
            if not is_final_item and active.on_chunk_ready is not None:
                await active.on_chunk_ready(clip)
            last_clip = clip

        if include_last:
            self._cleanup_preroll_snapshot(active.preroll_files)
            active.preroll_files = []
        return last_clip

    @staticmethod
    async def _probe_duration(path: Path) -> float:
        try:
            proc = await asyncio.create_subprocess_exec(
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(path),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=5.0)
            if proc.returncode == 0:
                val = float(stdout.decode().strip())
                if math.isfinite(val) and val > 0.0:
                    return val
        except (OSError, ValueError, TimeoutError):
            pass
        return 0.0

    async def _assemble_clip(self, active: _ActiveRecording) -> None:
        if not active.preroll_files:
            proc = await asyncio.create_subprocess_exec(
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-fflags",
                "+genpts",
                "-i",
                str(active.main_path),
                "-c",
                "copy",
                "-video_track_timescale",
                _VIDEO_TIMESCALE,
                "-movflags",
                "+faststart",
                str(active.final_path),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await proc.communicate()
            if (
                proc.returncode == 0
                and active.final_path.exists()
                and active.final_path.stat().st_size > 0
            ):
                active.main_path.unlink(missing_ok=True)
            else:
                active.final_path.unlink(missing_ok=True)
                active.main_path.replace(active.final_path)
            return
        await self._concat_preroll(
            active.preroll_files,
            active.main_path,
            active.final_path,
            active.clip_id,
        )

    async def _concat_preroll(
        self,
        preroll_files: list[Path],
        main_path: Path,
        final_path: Path,
        clip_id: str,
    ) -> None:
        concat_list = preroll_files[0].parent / "concat.txt"
        lines = [f"file '{p.resolve()}'" for p in [*preroll_files, main_path]]
        concat_list.write_text("\n".join(lines) + "\n", encoding="utf-8")

        proc = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-fflags",
            "+genpts",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_list),
            "-c",
            "copy",
            "-video_track_timescale",
            _VIDEO_TIMESCALE,
            "-movflags",
            "+faststart",
            str(final_path),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await proc.communicate()
        await asyncio.to_thread(
            self._finalize_concat_files,
            preroll_files,
            main_path,
            final_path,
            clip_id,
            proc.returncode == 0,
            stderr.decode(errors="replace").strip(),
        )

    def _finalize_concat_files(
        self,
        preroll_files: list[Path],
        main_path: Path,
        final_path: Path,
        clip_id: str,
        ok: bool,
        stderr_text: str,
    ) -> None:
        self._cleanup_preroll_snapshot(preroll_files)
        if not ok or not final_path.exists():
            logger.warning(
                "Pre-roll concat failed for %s (%s); keeping main clip",
                clip_id,
                stderr_text,
            )
            final_path.unlink(missing_ok=True)
            main_path.replace(final_path)
        else:
            main_path.unlink(missing_ok=True)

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
