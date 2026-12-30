"""FFmpeg-based zero-transcode MP4 clip recorder with rolling pre-roll buffer."""

import asyncio
import contextlib
import logging
import math
import shutil
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from ipcamera.application.ports import Clock
from ipcamera.domain.models import RecordingAudioSettings, RecordingClip
from ipcamera.infrastructure.ffmpeg_process import StderrTail, hevc_tag_args, rtsp_input_args
from ipcamera.infrastructure.segment_clips import (
    DEFAULT_SHM_MIN_FREE_RATIO,
    DEFAULT_SHM_PARTS_MAX_BYTES,
    DEFAULT_SHM_PARTS_MAX_SECONDS,
    SEGMENT_PATTERN,
    BufferedRecording,
    concat_parts,
    harvest_segments,
    list_segments,
    preroll_start_index,
    prune_segments,
)


def _shm_has_headroom(preroll_dir: Path) -> bool:
    if not preroll_dir.is_dir():
        return False
    try:
        usage = shutil.disk_usage(preroll_dir)
    except OSError:
        return False
    return usage.total > 0 and (usage.free / usage.total) > DEFAULT_SHM_MIN_FREE_RATIO

logger = logging.getLogger(__name__)

_SEGMENT_SECONDS = 2
_JANITOR_INTERVAL_SECONDS = 1.0
_SEGMENT_CLOSE_TIMEOUT_SECONDS = 8.0
_SEGMENT_CLOSE_POLL_SECONDS = 0.25
_VIDEO_TIMESCALE = "90000"
_BUFFER_RESTART_MAX_BACKOFF_SECONDS = 60.0
_BUFFER_HEALTHY_AFTER_SECONDS = 60.0


AUDIO_RESAMPLE_FILTER = "aresample=async=1000:min_comp=0.5:min_hard_comp=1.5:first_pts=0"


def build_audio_args(
    settings: RecordingAudioSettings,
    *,
    camera_mode: str = "auto",
) -> tuple[str, ...]:
    """Build FFmpeg audio arguments from global settings and optional per-camera override."""
    effective = settings.mode if camera_mode == "auto" else camera_mode
    if effective == "off":
        return ("-an",)
    if effective == "copy":
        return ("-c:a", "copy")
    args: list[str] = [
        "-af",
        AUDIO_RESAMPLE_FILTER,
        "-c:a",
        "aac",
        "-ar",
        str(settings.sample_rate),
        "-ac",
        "1",
        "-b:a",
        settings.bitrate,
    ]
    return tuple(args)


@dataclass
class _PreRollBuffer:
    camera_id: str
    pre_roll_seconds: float
    buffer_dir: Path
    process: asyncio.subprocess.Process
    audio_mode: str = "resample"
    audio_args: tuple[str, ...] = ()
    recording: BufferedRecording | None = None
    janitor_task: asyncio.Task[None] | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    stderr: StderrTail | None = None
    restart_attempts: int = 0
    next_restart_at: float = 0.0
    spawned_at: float = 0.0

    @property
    def keep_completed(self) -> int:
        """Completed segments kept while idle: the pre-roll plus one spare."""
        return max(2, math.ceil(self.pre_roll_seconds / _SEGMENT_SECONDS)) + 1


@dataclass(frozen=True, slots=True)
class _HolderRequest:
    """How one trigger source asked to record; reused to continue the clip after a cut."""

    trigger_reason: str
    stream_name: str | None
    segment_seconds: float | None
    on_chunk_ready: Callable[[RecordingClip], Awaitable[None]] | None


@dataclass
class _ActiveRecording:
    clip_id: str
    started_at: datetime
    trigger_reason: str
    cam_dir: Path
    main_path: Path
    final_path: Path
    process: asyncio.subprocess.Process
    segment_seconds: float | None = None
    segment_prefix: str = ""
    next_segment_idx: int = 0
    next_chunk_start: datetime | None = None
    on_chunk_ready: Callable[[RecordingClip], Awaitable[None]] | None = None
    watcher_task: asyncio.Task[None] | None = None
    stderr: StderrTail | None = None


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
        recording_audio_for: Callable[[], RecordingAudioSettings] | None = None,
    ) -> None:
        self._recordings_dir = recordings_dir
        self._clock = clock
        self._preroll_dir = preroll_dir or (recordings_dir / ".preroll")
        self._rtsp_host = rtsp_host
        self._rtsp_port = rtsp_port
        self._audio_mode_for = audio_mode_for
        self._recording_audio_for = recording_audio_for
        self._auto_modes: dict[str, str] = {}
        self._video_codecs: dict[str, str] = {}
        self._buffers: dict[str, _PreRollBuffer] = {}
        self._active: dict[str, _ActiveRecording] = {}
        self._buffered: dict[str, BufferedRecording] = {}
        # Trigger sources sharing a camera's single recording; it ends when the last one stops.
        self._holders: dict[str, dict[str, _HolderRequest]] = {}

    def set_video_codec(self, camera_id: str, codec: str | None) -> None:
        """Store the probed video codec so direct-to-final writers can tag HEVC as hvc1."""
        if codec:
            self._video_codecs[camera_id] = codec.lower()
        else:
            self._video_codecs.pop(camera_id, None)

    def _video_copy_args(self, camera_id: str) -> list[str]:
        if self._video_codecs.get(camera_id) in {"hevc", "h265"}:
            return ["-c:v", "copy", "-tag:v", "hvc1"]
        return ["-c:v", "copy"]

    def set_auto_audio_mode(self, camera_id: str, mode: str) -> None:
        """Store the probed optimal audio mode used when camera audio_mode is 'auto'."""
        self._auto_modes[camera_id] = mode

    async def apply_auto_audio_mode(self, camera_id: str, mode: str) -> None:
        """Store probed audio mode and restart an idle buffer when its audio args change."""
        self.set_auto_audio_mode(camera_id, mode)
        await self._restart_idle_buffer_if_audio_changed(camera_id)

    async def refresh_buffers(self) -> None:
        """Restart idle pre-roll buffers whose effective audio encoding args changed."""
        for camera_id in list(self._buffers):
            await self._restart_idle_buffer_if_audio_changed(camera_id)

    async def _restart_idle_buffer_if_audio_changed(self, camera_id: str) -> None:
        buf = self._buffers.get(camera_id)
        if buf is None or buf.recording is not None:
            return
        expected_mode = self.effective_audio_mode(camera_id)
        expected_args = self._buffer_audio_args(camera_id)
        if (buf.audio_mode, buf.audio_args) != (expected_mode, expected_args):
            await self.start_buffer(camera_id, buf.pre_roll_seconds)

    def active_clip_ids(self) -> set[str]:
        """Return IDs of clips being recorded right now (their temp files must survive)."""
        return {a.clip_id for a in self._active.values()} | {
            b.clip_id for b in self._buffered.values()
        }

    def buffered_camera_ids(self) -> set[str]:
        """Return camera IDs with a running pre-roll buffer."""
        return set(self._buffers)

    def is_buffer_fresh(self, camera_id: str, max_age_seconds: float = 30.0) -> bool:
        """Return True when the pre-roll process is alive and its newest segment is recent."""
        buf = self._buffers.get(camera_id)
        if buf is None or buf.process.returncode is not None:
            return False
        try:
            segments = list_segments(buf.buffer_dir)
            if not segments:
                return False
            _, newest = segments[-1]
            st = newest.stat()
        except OSError:
            return False
        if st.st_size <= 0:
            return False
        age_seconds = self._clock.now().timestamp() - st.st_mtime
        return age_seconds <= max_age_seconds

    def recording_audio_settings(self) -> RecordingAudioSettings:
        """Return the active global recording audio settings."""
        if self._recording_audio_for is not None:
            return self._recording_audio_for()
        return RecordingAudioSettings()

    def effective_audio_mode(self, camera_id: str) -> str:
        """Resolve the active recording audio mode ('aac', 'copy', or 'off') for a camera."""
        configured = self._audio_mode_for(camera_id) if self._audio_mode_for else "auto"
        if configured == "off":
            return "off"
        if configured == "resample":
            return "aac"
        probed = self._auto_modes.get(camera_id)
        if configured == "copy":
            return "aac" if probed == "resample" else "copy"
        # configured == "auto"
        global_mode = self.recording_audio_settings().mode
        if global_mode == "off":
            return "off"
        if global_mode == "copy":
            return "aac" if probed == "resample" else "copy"
        # global_mode == "aac": use lossless copy when camera is probed as clean AAC
        return "copy" if probed == "copy" else "aac"

    def _aac_fallback_args(self) -> tuple[str, ...]:
        return build_audio_args(self.recording_audio_settings(), camera_mode="resample")

    def _audio_args(self, camera_id: str) -> tuple[str, ...]:
        settings = self.recording_audio_settings()
        configured = self._audio_mode_for(camera_id) if self._audio_mode_for else "auto"
        effective = self.effective_audio_mode(camera_id)
        if configured == "copy" and effective == "aac":
            logger.warning(
                "Falling back to AAC for %s: source audio is not MP4-compatible for copy",
                camera_id,
            )
        camera_mode = "resample" if effective == "aac" else effective
        return build_audio_args(settings, camera_mode=camera_mode)

    def _buffer_audio_args(self, camera_id: str) -> tuple[str, ...]:
        """Build pre-roll buffer audio args: copy native AAC, encode non-AAC cleanly."""
        effective = self.effective_audio_mode(camera_id)
        if effective == "off":
            return ("-an",)
        if effective == "copy":
            # Some RTSP AAC cameras omit AV_PKT_FLAG_KEY on audio packets; copy them anyway.
            return ("-c:a", "copy", "-copyinkf:a")
        return build_audio_args(self.recording_audio_settings(), camera_mode="resample")

    def _concat_audio_args(
        self, camera_id: str
    ) -> tuple[tuple[str, ...], tuple[str, ...] | None]:
        """Copy pre-encoded buffer audio losslessly; fall back to AAC for legacy raw segments."""
        if self.effective_audio_mode(camera_id) == "off":
            return (("-an",), None)
        return (("-c:a", "copy"), self._aac_fallback_args())

    async def start_buffer(self, camera_id: str, pre_roll_seconds: float) -> None:
        """Start a rolling pre-roll segment buffer in RAM/temp storage."""
        await self.stop_buffer(camera_id)
        if pre_roll_seconds <= 0.0:
            return

        cam_buf = self._preroll_dir / camera_id
        await asyncio.to_thread(shutil.rmtree, cam_buf, True)
        await asyncio.to_thread(cam_buf.mkdir, parents=True, exist_ok=True)

        active_audio_mode = self.effective_audio_mode(camera_id)
        active_audio_args = self._buffer_audio_args(camera_id)
        proc = await self._spawn_buffer_process(camera_id, cam_buf, 0)
        buf = _PreRollBuffer(
            camera_id=camera_id,
            pre_roll_seconds=pre_roll_seconds,
            buffer_dir=cam_buf,
            process=proc,
            audio_mode=active_audio_mode,
            audio_args=active_audio_args,
            stderr=StderrTail(proc, f"preroll-{camera_id}"),
            spawned_at=asyncio.get_running_loop().time(),
        )
        # A recording that survived a buffer restart continues from the new buffer.
        if (recording := self._buffered.get(camera_id)) is not None:
            recording.next_index = 0
            buf.recording = recording
        buf.janitor_task = asyncio.create_task(
            self._run_janitor(buf),
            name=f"preroll-janitor-{camera_id}",
        )
        self._buffers[camera_id] = buf

    async def _spawn_buffer_process(
        self,
        camera_id: str,
        buffer_dir: Path,
        start_number: int,
    ) -> asyncio.subprocess.Process:
        rtsp_url = f"rtsp://{self._rtsp_host}:{self._rtsp_port}/{camera_id}"
        return await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            *rtsp_input_args(rtsp_url),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0?",
            "-c:v",
            "copy",
            *self._buffer_audio_args(camera_id),
            "-avoid_negative_ts",
            "make_zero",
            "-f",
            "segment",
            "-segment_time",
            str(_SEGMENT_SECONDS),
            "-segment_start_number",
            str(start_number),
            "-reset_timestamps",
            "1",
            "-segment_format",
            "matroska",
            str(buffer_dir / SEGMENT_PATTERN),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )

    async def _ensure_buffer_alive(self, buf: _PreRollBuffer) -> None:
        """Restart a dead buffer process with backoff, continuing its segment numbering.

        A running buffered recording stays attached and simply resumes after the gap.
        """
        now = asyncio.get_running_loop().time()
        if buf.process.returncode is None:
            if now - buf.spawned_at >= _BUFFER_HEALTHY_AFTER_SECONDS:
                buf.restart_attempts = 0
            return
        if now < buf.next_restart_at:
            return
        logger.warning(
            "Pre-roll buffer for %s exited (code %s): %s; restarting",
            buf.camera_id,
            buf.process.returncode,
            buf.stderr.summary() if buf.stderr is not None else "(no output)",
        )
        # The exited process finalized its last segment; hand it to a running clip first.
        await self._harvest(buf, include_newest=True)
        segments = await asyncio.to_thread(list_segments, buf.buffer_dir)
        start_number = segments[-1][0] + 1 if segments else 0
        if buf.recording is not None:
            buf.recording.next_index = max(buf.recording.next_index, start_number)
        await asyncio.to_thread(buf.buffer_dir.mkdir, parents=True, exist_ok=True)
        buf.audio_mode = self.effective_audio_mode(buf.camera_id)
        buf.audio_args = self._buffer_audio_args(buf.camera_id)
        buf.process = await self._spawn_buffer_process(buf.camera_id, buf.buffer_dir, start_number)
        buf.stderr = StderrTail(buf.process, f"preroll-{buf.camera_id}")
        buf.spawned_at = now
        buf.restart_attempts += 1
        buf.next_restart_at = now + min(
            _BUFFER_RESTART_MAX_BACKOFF_SECONDS, 2.0**buf.restart_attempts
        )

    async def stop_buffer(self, camera_id: str) -> None:
        """Stop the rolling pre-roll buffer and remove temporary segment files."""
        buf = self._buffers.pop(camera_id, None)
        if buf is None:
            return
        if buf.janitor_task is not None:
            buf.janitor_task.cancel()
            await asyncio.gather(buf.janitor_task, return_exceptions=True)
        if buf.process.returncode is None:
            buf.process.terminate()
            with contextlib.suppress(ProcessLookupError, TimeoutError):
                await asyncio.wait_for(buf.process.wait(), timeout=3.0)
        if buf.stderr is not None:
            await buf.stderr.close()
        if buf.recording is not None:
            # ffmpeg finalizes its last segment on SIGTERM; keep it for the running clip.
            await self._harvest(buf, include_newest=buf.process.returncode is not None)
            buf.recording = None
        await asyncio.to_thread(shutil.rmtree, buf.buffer_dir, True)

    async def start(
        self,
        camera_id: str,
        started_at: datetime,
        trigger_reason: str = "audio",
        stream_name: str | None = None,
        segment_seconds: float | None = None,
        on_chunk_ready: Callable[[RecordingClip], Awaitable[None]] | None = None,
        *,
        holder: str,
    ) -> bool:
        """Start a clip for ``holder``, or join the camera's running clip as an extra holder.

        Returns False only when ``holder`` already holds the running clip.
        """
        request = _HolderRequest(trigger_reason, stream_name, segment_seconds, on_chunk_ready)
        holders = self._holders.get(camera_id)
        if holders is not None:
            if holder in holders:
                return False
            holders[holder] = request
            if (
                segment_seconds is not None
                and segment_seconds > 0
                and (buffered := self._buffered.get(camera_id)) is not None
                and buffered.segment_seconds is None
            ):
                buffered.segment_seconds = segment_seconds
                buffered.on_chunk_ready = on_chunk_ready
            logger.info("%s joined running recording for %s", holder, camera_id)
            return True
        # Claim before the first await so a concurrent start joins instead of spawning twice.
        self._holders[camera_id] = {holder: request}
        try:
            await self._begin(camera_id, started_at, request)
        except BaseException:
            self._holders.pop(camera_id, None)
            raise
        return True

    async def _begin(
        self,
        camera_id: str,
        started_at: datetime,
        request: _HolderRequest,
        *,
        resume_index: int | None = None,
    ) -> None:
        """Start the camera's recording; ``resume_index`` continues a cut buffered clip."""
        trigger_reason = request.trigger_reason
        stream_name = request.stream_name
        segment_seconds = request.segment_seconds
        on_chunk_ready = request.on_chunk_ready
        # camera_id is validated as [a-zA-Z0-9_-]+ and, unlike the display name, never changes.
        cam_dir = self._recordings_dir / camera_id
        cam_dir.mkdir(parents=True, exist_ok=True)
        clip_id = f"{started_at.strftime('%Y%m%d_%H%M%S')}_{trigger_reason}_{uuid.uuid4().hex[:8]}"
        segmented = segment_seconds is not None and segment_seconds > 0
        buf = self._buffers.get(camera_id)
        if buf is not None and buf.recording is None and (stream_name or camera_id) == camera_id:
            await self._start_from_buffer(
                buf,
                clip_id,
                started_at,
                trigger_reason,
                cam_dir,
                resume_index=resume_index,
                segment_seconds=segment_seconds if segmented else None,
                on_chunk_ready=on_chunk_ready if segmented else None,
            )
            return

        main_path = cam_dir / f".{clip_id}_main.mp4"
        final_path = cam_dir / f"{clip_id}.mp4"
        rtsp_url = f"rtsp://{self._rtsp_host}:{self._rtsp_port}/{stream_name or camera_id}"

        copyinkf_args = ("-copyinkf:a",) if self.effective_audio_mode(camera_id) == "copy" else ()
        segment_prefix = f".{clip_id}_part_"
        if segmented:
            assert segment_seconds is not None
            ffmpeg_args = [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                *rtsp_input_args(rtsp_url),
                "-map",
                "0:v:0",
                "-map",
                "0:a:0?",
                *self._video_copy_args(camera_id),
                *copyinkf_args,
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
                *rtsp_input_args(rtsp_url),
                "-map",
                "0:v:0",
                "-map",
                "0:a:0?",
                *self._video_copy_args(camera_id),
                *copyinkf_args,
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
            stderr=StderrTail(proc, f"record-{camera_id}"),
            clip_id=clip_id,
            started_at=started_at,
            trigger_reason=trigger_reason,
            cam_dir=cam_dir,
            main_path=main_path,
            final_path=final_path,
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

    async def stop(
        self,
        camera_id: str,
        peak_dbfs: float,
        *,
        holder: str,
        cut: bool = False,
    ) -> RecordingClip | None:
        """Release ``holder``; finalize and return the clip once no holder remains.

        With ``cut`` the clip so far is finalized for ``holder`` (labelled with its trigger
        reason) and the remaining holders continue in a new clip without pre-roll overlap.
        """
        holders = self._holders.get(camera_id)
        if holders is None or holder not in holders:
            return None
        request = holders.pop(holder)
        if not holders:
            del self._holders[camera_id]
            return await self._finalize(camera_id, peak_dbfs)
        if not cut:
            logger.info("%s left recording for %s; still held by %s", holder, camera_id, holders)
            return None
        return await self._cut(camera_id, peak_dbfs, request, holders)

    async def _cut(
        self,
        camera_id: str,
        peak_dbfs: float,
        request: _HolderRequest,
        remaining: dict[str, _HolderRequest],
    ) -> RecordingClip | None:
        buffered = self._buffered.get(camera_id)
        if buffered is not None:
            buffered.trigger_reason = request.trigger_reason
        if (active := self._active.get(camera_id)) is not None:
            active.trigger_reason = request.trigger_reason
        clip = await self._finalize(camera_id, peak_dbfs)
        # The remaining holders may all have stopped while the clip was being finalized.
        if self._holders.get(camera_id) is not remaining or not remaining:
            return clip
        logger.info("Recording for %s cut by holder; continuing for %s", camera_id, remaining)
        await self._begin(
            camera_id,
            self._clock.now(),
            next(iter(remaining.values())),
            resume_index=buffered.next_index if buffered is not None else None,
        )
        return clip

    async def _finalize(self, camera_id: str, peak_dbfs: float) -> RecordingClip | None:
        buffered = self._buffered.pop(camera_id, None)
        if buffered is not None:
            return await self._stop_from_buffer(camera_id, buffered, peak_dbfs)

        active = self._active.pop(camera_id, None)
        if active is None:
            return None

        if active.watcher_task is not None:
            active.watcher_task.cancel()
            await asyncio.gather(active.watcher_task, return_exceptions=True)

        await self._stop_process(active.process, camera_id)
        if active.stderr is not None:
            await active.stderr.close()

        if active.segment_seconds is not None:
            return await self._flush_completed_segments(
                camera_id,
                active,
                include_last=True,
                peak_dbfs=peak_dbfs,
            )

        if not active.main_path.exists() or active.main_path.stat().st_size == 0:
            logger.warning(
                "Empty recording discarded for %s: %s",
                camera_id,
                active.stderr.summary() if active.stderr is not None else "(no output)",
            )
            active.main_path.unlink(missing_ok=True)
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

    async def _start_from_buffer(
        self,
        buf: _PreRollBuffer,
        clip_id: str,
        started_at: datetime,
        trigger_reason: str,
        cam_dir: Path,
        *,
        resume_index: int | None = None,
        segment_seconds: float | None = None,
        on_chunk_ready: Callable[[RecordingClip], Awaitable[None]] | None = None,
    ) -> None:
        disk_parts_dir = cam_dir / f".{clip_id}_parts"
        use_shm_parts = (
            segment_seconds is None
            and await asyncio.to_thread(_shm_has_headroom, self._preroll_dir)
        )
        if use_shm_parts:
            parts_dir = self._preroll_dir / f".parts_{clip_id}"
            await asyncio.to_thread(shutil.rmtree, parts_dir, True)
            await asyncio.to_thread(parts_dir.mkdir, parents=True, exist_ok=True)
            configured_disk_parts_dir: Path | None = disk_parts_dir
            max_shm_bytes = DEFAULT_SHM_PARTS_MAX_BYTES
            max_shm_seconds = DEFAULT_SHM_PARTS_MAX_SECONDS
        else:
            parts_dir = disk_parts_dir
            await asyncio.to_thread(parts_dir.mkdir, parents=True, exist_ok=True)
            configured_disk_parts_dir = None
            max_shm_bytes = 0
            max_shm_seconds = 0.0
        async with buf.lock:
            start_index = (
                resume_index
                if resume_index is not None
                else await asyncio.to_thread(
                    preroll_start_index,
                    buf.buffer_dir,
                    buf.pre_roll_seconds,
                    started_at.timestamp(),
                )
            )
            recording = BufferedRecording(
                clip_id=clip_id,
                started_at=started_at,
                trigger_reason=trigger_reason,
                final_path=cam_dir / f"{clip_id}.mp4",
                parts_dir=parts_dir,
                next_index=start_index,
                segment_seconds=segment_seconds,
                on_chunk_ready=on_chunk_ready,
                disk_parts_dir=configured_disk_parts_dir,
                max_shm_bytes=max_shm_bytes,
                max_shm_seconds=max_shm_seconds,
            )
            buf.recording = recording
            self._buffered[buf.camera_id] = recording
        await self._harvest(buf, include_newest=False)

    async def _stop_from_buffer(
        self,
        camera_id: str,
        recording: BufferedRecording,
        peak_dbfs: float,
    ) -> RecordingClip | None:
        buf = self._buffers.get(camera_id)
        if buf is not None and buf.recording is recording:
            await self._await_segment_close(buf)
            await self._harvest(buf, include_newest=buf.process.returncode is not None)
            buf.recording = None

        audio_args, fallback_audio_args = self._concat_audio_args(camera_id)
        ok = await concat_parts(
            recording.parts,
            recording.final_path,
            audio_args=audio_args,
            fallback_audio_args=fallback_audio_args,
        )
        await asyncio.to_thread(shutil.rmtree, recording.parts_dir, True)
        if recording.disk_parts_dir is not None and recording.disk_parts_dir != recording.parts_dir:
            await asyncio.to_thread(shutil.rmtree, recording.disk_parts_dir, True)
        if not ok:
            logger.warning("Buffered recording discarded for %s (no usable segments)", camera_id)
            return None

        duration = max(0.0, (self._clock.now() - recording.started_at).total_seconds())
        return RecordingClip(
            id=recording.clip_id,
            camera_id=camera_id,
            started_at=recording.started_at,
            duration_seconds=round(duration, 2),
            peak_dbfs=peak_dbfs,
            file_path=recording.final_path,
            trigger_reason=recording.trigger_reason,
        )

    async def _await_segment_close(self, buf: _PreRollBuffer) -> None:
        """Wait until the segment being written at stop time is finalized by ffmpeg."""
        segments = await asyncio.to_thread(list_segments, buf.buffer_dir)
        if not segments:
            return
        writing = segments[-1][0]

        async def _closed() -> None:
            while buf.process.returncode is None:
                current = await asyncio.to_thread(list_segments, buf.buffer_dir)
                if current and current[-1][0] > writing:
                    return
                await asyncio.sleep(_SEGMENT_CLOSE_POLL_SECONDS)

        try:
            await asyncio.wait_for(_closed(), timeout=_SEGMENT_CLOSE_TIMEOUT_SECONDS)
        except TimeoutError:
            logger.warning("Pre-roll segment for %s did not close in time", buf.camera_id)

    async def _harvest(self, buf: _PreRollBuffer, *, include_newest: bool) -> None:
        async with buf.lock:
            elapsed: float | None = None
            if buf.recording is not None:
                elapsed = (self._clock.now() - buf.recording.started_at).total_seconds()
            await asyncio.to_thread(self._harvest_sync, buf, include_newest, elapsed)

    @staticmethod
    def _harvest_sync(
        buf: _PreRollBuffer,
        include_newest: bool,
        elapsed_seconds: float | None,
    ) -> None:
        if buf.recording is not None:
            harvest_segments(
                buf.buffer_dir,
                buf.recording,
                include_newest=include_newest,
                elapsed_seconds=elapsed_seconds,
            )
        prune_segments(buf.buffer_dir, keep_completed=buf.keep_completed)

    async def _run_janitor(self, buf: _PreRollBuffer) -> None:
        while True:
            await asyncio.sleep(_JANITOR_INTERVAL_SECONDS)
            try:
                await self._ensure_buffer_alive(buf)
                await self._harvest(buf, include_newest=False)
                await self._maybe_flush_buffered_chunk(buf)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Pre-roll janitor error for camera %s", buf.camera_id)

    async def _maybe_flush_buffered_chunk(self, buf: _PreRollBuffer) -> None:
        async with buf.lock:
            recording = buf.recording
            if (
                recording is None
                or recording.segment_seconds is None
                or recording.segment_seconds <= 0.0
                or not recording.parts
            ):
                return
            now = self._clock.now()
            elapsed = (now - recording.started_at).total_seconds()
            if elapsed < recording.segment_seconds:
                return
            parts = list(recording.parts)
            recording.parts.clear()
            chunk_id = recording.clip_id
            chunk_started_at = recording.started_at
            chunk_path = recording.final_path
            trigger_reason = recording.trigger_reason
            on_chunk_ready = recording.on_chunk_ready
            next_id = f"{now.strftime('%Y%m%d_%H%M%S')}_{trigger_reason}_{uuid.uuid4().hex[:8]}"
            recording.clip_id = next_id
            recording.started_at = now
            recording.final_path = chunk_path.parent / f"{next_id}.mp4"

        audio_args, fallback_audio_args = self._concat_audio_args(buf.camera_id)
        ok = await concat_parts(
            parts,
            chunk_path,
            audio_args=audio_args,
            fallback_audio_args=fallback_audio_args,
        )
        for part in parts:
            await asyncio.to_thread(part.unlink, missing_ok=True)
        if not ok:
            logger.warning("Buffered chunk discarded for %s (concat failed)", buf.camera_id)
            return
        if on_chunk_ready is not None:
            await on_chunk_ready(
                RecordingClip(
                    id=chunk_id,
                    camera_id=buf.camera_id,
                    started_at=chunk_started_at,
                    duration_seconds=round(max(0.0, elapsed), 2),
                    peak_dbfs=-90.0,
                    file_path=chunk_path,
                    trigger_reason=trigger_reason,
                )
            )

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
        except OSError, ValueError, TimeoutError:
            pass
        return 0.0

    async def _assemble_clip(self, active: _ActiveRecording) -> None:
        tag_args = await hevc_tag_args(active.main_path)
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
            "-copyinkf:a",
            *tag_args,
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
