"""On-demand, streaming, and HLS H.264 transcode of HEVC clips for smooth browser/iOS playback."""

import asyncio
import contextlib
import logging
import os
import re
import shutil
import tempfile
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ipcamera.infrastructure.ffmpeg_process import StderrTail, probe_media_codecs, probe_video_codec

logger = logging.getLogger(__name__)

MAX_PREWARM_DURATION_SECONDS = 3600.0
MAX_SYNC_TRANSCODE_SECONDS = 120.0
LONG_PROXY_DURATION_SECONDS = 180.0
LONG_PROXY_MAX_WIDTH = 854
LONG_PROXY_CRF = 28
_DEFAULT_MAX_WIDTH = 1280
_DEFAULT_CRF = 26
_DEFAULT_MAX_CACHED_CLIPS = 100
_BACKGROUND_THREADS = "2"
_LONG_PROXY_THREADS = "1"
_NICE_PRIORITY = "10"
_STREAM_CHUNK_BYTES = 65536
_HLS_SEGMENT_RE = re.compile(r"^seg_\d{5}\.ts$")
_HLS_MAX_SESSIONS = 2
_HLS_PLAYLIST_TIMEOUT_SECONDS = 25.0
_HLS_IDLE_TTL_SECONDS = 300.0
_HLS_REAPER_INTERVAL_SECONDS = 60.0


def _low_priority_prefix(low_priority: bool) -> list[str]:
    """Build ffmpeg command prefix with best-effort ionice/nice throttling."""
    if not low_priority:
        return ["ffmpeg"]
    prefix: list[str] = []
    if shutil.which("ionice") is not None:
        prefix.extend(["ionice", "-c", "3"])
    if shutil.which("nice") is not None:
        prefix.extend(["nice", "-n", _NICE_PRIORITY])
    prefix.append("ffmpeg")
    return prefix


@dataclass
class _TranscodeJob:
    task: asyncio.Task[Path]
    waiters: int = 0


@dataclass
class _HlsSession:
    clip_id: str
    work_dir: Path
    playlist_path: Path
    process: asyncio.subprocess.Process
    stderr: StderrTail
    last_access: float
    holds_slot: bool = False
    wait_task: asyncio.Task[None] | None = None


class ClipTranscoder:
    """Transcodes HEVC clips to seekable H.264/AAC MP4, fragmented stream, or on-demand HLS."""

    def __init__(
        self,
        cache_dir: Path | None = None,
        *,
        max_concurrent: int = 1,
        max_cached_clips: int = _DEFAULT_MAX_CACHED_CLIPS,
    ) -> None:
        self._cache_dir = cache_dir or (Path(tempfile.gettempdir()) / "ipcamera_compat")
        self._slots = asyncio.Semaphore(max_concurrent)
        self._warm_lock = asyncio.Lock()
        self._max_cached_clips = max(1, max_cached_clips)
        self._active_jobs: dict[str, _TranscodeJob] = {}
        self._warm_tasks: dict[str, asyncio.Task[None]] = {}
        self._hls_sessions: dict[str, _HlsSession] = {}
        self._hls_lock = asyncio.Lock()
        self._hls_reaper_task: asyncio.Task[None] | None = None

    @property
    def max_cached_clips(self) -> int:
        """Maximum number of cached H.264 compat/proxy files retained on disk."""
        return self._max_cached_clips

    def cached_path_if_fresh(self, source: Path, clip_id: str) -> Path | None:
        """Return the cached H.264 MP4 path if already present and up to date."""
        target = self._cache_dir / f"{clip_id}.mp4"
        return target if self._is_fresh(target, source) else None

    def proxy_status(
        self, source: Path, clip_id: str
    ) -> tuple[Literal["none", "building", "ready"], int | None]:
        """Return ``(status, size_bytes)`` for a clip's H.264 proxy in the compat cache."""
        target = self._cache_dir / f"{clip_id}.mp4"
        try:
            if source.is_file() and self._is_fresh(target, source):
                return ("ready", target.stat().st_size)
        except OSError:
            pass
        tmp_target = self._cache_dir / f".{clip_id}.tmp.mp4"
        if clip_id in self._active_jobs or tmp_target.is_file():
            return ("building", None)
        return ("none", None)

    def cache_summary(self) -> dict[str, int | str | None]:
        """Summarize H.264 proxy cache count, disk usage, and active background transcode."""
        cached_count = 0
        cache_size_bytes = 0
        if self._cache_dir.is_dir():
            for path in self._cache_dir.glob("*.mp4"):
                if path.name.startswith("."):
                    continue
                try:
                    cache_size_bytes += path.stat().st_size
                    cached_count += 1
                except FileNotFoundError:
                    pass
        active_clip_id = next(
            (cid for cid, job in self._active_jobs.items() if not job.task.done()),
            None,
        )
        return {
            "cached_count": cached_count,
            "max_cached_clips": self._max_cached_clips,
            "cache_size_bytes": cache_size_bytes,
            "active_clip_id": active_clip_id,
            "queued_count": len(self._warm_tasks),
        }

    async def ensure_h264(
        self,
        source: Path,
        clip_id: str,
        *,
        threads: str | None = None,
        max_width: int = _DEFAULT_MAX_WIDTH,
        crf: int = _DEFAULT_CRF,
        low_priority: bool = False,
    ) -> Path:
        """Return a cached H.264/AAC MP4 for ``source``, cancelling ffmpeg if all waiters leave."""
        target = self._cache_dir / f"{clip_id}.mp4"
        if await asyncio.to_thread(self._is_fresh, target, source):
            return target

        effective_threads = threads or _BACKGROUND_THREADS
        job = self._active_jobs.get(clip_id)
        if job is None or job.task.done():
            task = asyncio.create_task(
                self._run_cached_transcode(
                    source,
                    target,
                    clip_id,
                    threads=effective_threads,
                    max_width=max_width,
                    crf=crf,
                    low_priority=low_priority,
                ),
                name=f"transcode-{clip_id}",
            )
            job = _TranscodeJob(task=task)
            self._active_jobs[clip_id] = job

        job.waiters += 1
        try:
            return await asyncio.shield(job.task)
        finally:
            job.waiters -= 1
            if job.waiters == 0 and not job.task.done():
                job.task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await job.task
            if self._active_jobs.get(clip_id) is job and job.task.done():
                self._active_jobs.pop(clip_id, None)

    async def _run_cached_transcode(
        self,
        source: Path,
        target: Path,
        clip_id: str,
        *,
        threads: str | None = None,
        max_width: int = _DEFAULT_MAX_WIDTH,
        crf: int = _DEFAULT_CRF,
        low_priority: bool = False,
    ) -> Path:
        await asyncio.to_thread(self._cache_dir.mkdir, parents=True, exist_ok=True)
        tmp_target = self._cache_dir / f".{clip_id}.tmp.mp4"
        async with self._slots:
            if await asyncio.to_thread(self._is_fresh, target, source):
                return target
            await self._transcode(
                source,
                tmp_target,
                threads=threads,
                max_width=max_width,
                crf=crf,
                low_priority=low_priority,
            )
        await asyncio.to_thread(tmp_target.replace, target)
        await asyncio.to_thread(self._sync_proxy_mtime, target, source)
        await asyncio.to_thread(self._prune_cache)
        return target

    async def stream_h264(self, source: Path) -> AsyncIterator[bytes]:
        """Stream a fragmented H.264/AAC MP4 immediately; kills ffmpeg on client disconnect."""
        async with self._slots:
            audio_args = await self._audio_transcode_args(source)
            proc = await asyncio.create_subprocess_exec(
                *_low_priority_prefix(True),
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(source),
                "-map",
                "0:v:0",
                "-map",
                "0:a:0?",
                *self._video_encode_args(threads=_BACKGROUND_THREADS),
                "-copyinkf:a",
                *audio_args,
                "-movflags",
                "+frag_keyframe+empty_moov+default_base_moof",
                "-f",
                "mp4",
                "pipe:1",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stderr = StderrTail(proc, f"stream-{source.stem}")
            assert proc.stdout is not None
            try:
                while chunk := await proc.stdout.read(_STREAM_CHUNK_BYTES):
                    yield chunk
            finally:
                if proc.returncode is None:
                    proc.kill()
                    with contextlib.suppress(ProcessLookupError):
                        await proc.wait()
                await stderr.close()

    async def ensure_hls_playlist(self, source: Path, clip_id: str) -> Path:
        """Start or reuse an on-demand HLS H.264 transcode session and wait for first segment."""
        await self.prune_idle_hls()
        session: _HlsSession | None
        async with self._hls_lock:
            existing = self._hls_sessions.get(clip_id)
            if existing is not None and existing.work_dir.is_dir():
                existing.last_access = time.monotonic()
                session = existing
            else:
                session = None

        if session is None:
            await self._slots.acquire()
            holds_slot = True
            try:
                async with self._hls_lock:
                    existing = self._hls_sessions.get(clip_id)
                    if existing is not None and existing.work_dir.is_dir():
                        existing.last_access = time.monotonic()
                        session = existing
                        self._slots.release()
                        holds_slot = False
                    else:
                        await self._evict_oldest_hls_if_full(keep_id=clip_id)
                        work_dir = self._cache_dir / "hls" / clip_id
                        await asyncio.to_thread(shutil.rmtree, work_dir, True)
                        await asyncio.to_thread(work_dir.mkdir, parents=True, exist_ok=True)
                        playlist_path = work_dir / "index.m3u8"
                        audio_args = await self._audio_transcode_args(source)
                        proc = await asyncio.create_subprocess_exec(
                            *_low_priority_prefix(True),
                            "-hide_banner",
                            "-loglevel",
                            "error",
                            "-y",
                            "-i",
                            str(source),
                            "-map",
                            "0:v:0",
                            "-map",
                            "0:a:0?",
                            *self._video_encode_args(threads=_BACKGROUND_THREADS),
                            "-copyinkf:a",
                            *audio_args,
                            "-f",
                            "hls",
                            "-hls_time",
                            "4",
                            "-hls_list_size",
                            "0",
                            "-hls_playlist_type",
                            "event",
                            "-hls_flags",
                            "independent_segments+temp_file",
                            "-hls_segment_filename",
                            str(work_dir / "seg_%05d.ts"),
                            str(playlist_path),
                            stdin=asyncio.subprocess.DEVNULL,
                            stdout=asyncio.subprocess.DEVNULL,
                            stderr=asyncio.subprocess.PIPE,
                        )
                        session = _HlsSession(
                            clip_id=clip_id,
                            work_dir=work_dir,
                            playlist_path=playlist_path,
                            process=proc,
                            stderr=StderrTail(proc, f"hls-{clip_id}"),
                            last_access=time.monotonic(),
                            holds_slot=True,
                        )
                        holds_slot = False
                        session.wait_task = asyncio.create_task(
                            self._release_hls_slot_on_exit(session),
                            name=f"hls-slot-{clip_id}",
                        )
                        self._hls_sessions[clip_id] = session
                        self._ensure_hls_reaper()
            except BaseException:
                if holds_slot:
                    self._slots.release()
                raise

        deadline = time.monotonic() + _HLS_PLAYLIST_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            if await asyncio.to_thread(self._playlist_ready, session.playlist_path):
                session.last_access = time.monotonic()
                return session.playlist_path
            if session.process.returncode is not None:
                await session.stderr.close()
                msg = f"HLS transcode failed for {clip_id}: {session.stderr.summary()}"
                await self._stop_hls_session(clip_id)
                raise RuntimeError(msg)
            await asyncio.sleep(0.15)

        await self._stop_hls_session(clip_id)
        msg = f"Timed out waiting for HLS playlist for {clip_id}"
        raise RuntimeError(msg)

    def _ensure_hls_reaper(self) -> None:
        if self._hls_reaper_task is None or self._hls_reaper_task.done():
            self._hls_reaper_task = asyncio.create_task(
                self._hls_reaper_loop(),
                name="hls-idle-reaper",
            )

    async def _hls_reaper_loop(self) -> None:
        while self._hls_sessions:
            await asyncio.sleep(_HLS_REAPER_INTERVAL_SECONDS)
            await self.prune_idle_hls()

    async def prune_idle_hls(self, *, now: float | None = None) -> int:
        """Stop and remove HLS sessions idle longer than ``_HLS_IDLE_TTL_SECONDS``."""
        current = time.monotonic() if now is None else now
        async with self._hls_lock:
            expired = [
                cid
                for cid, session in self._hls_sessions.items()
                if current - session.last_access >= _HLS_IDLE_TTL_SECONDS
            ]
        for cid in expired:
            await self._stop_hls_session(cid)
        return len(expired)

    async def _release_hls_slot_on_exit(self, session: _HlsSession) -> None:
        with contextlib.suppress(ProcessLookupError):
            await session.process.wait()
        if session.holds_slot:
            session.holds_slot = False
            self._slots.release()

    def get_hls_segment(self, clip_id: str, segment_name: str) -> Path | None:
        """Return the path to a generated HLS segment if valid and present."""
        if _HLS_SEGMENT_RE.match(segment_name) is None:
            return None
        session = self._hls_sessions.get(clip_id)
        if session is None:
            return None
        session.last_access = time.monotonic()
        seg_path = session.work_dir / segment_name
        return seg_path if seg_path.is_file() else None

    async def _evict_oldest_hls_if_full(self, *, keep_id: str) -> None:
        candidates = [s for cid, s in self._hls_sessions.items() if cid != keep_id]
        candidates.sort(key=lambda s: s.last_access)
        while len(self._hls_sessions) >= _HLS_MAX_SESSIONS and candidates:
            victim = candidates.pop(0)
            await self._stop_hls_session(victim.clip_id)

    async def _stop_hls_session(self, clip_id: str) -> None:
        session = self._hls_sessions.pop(clip_id, None)
        if session is None:
            return
        if (
            session.wait_task is not None
            and not session.wait_task.done()
            and session.wait_task is not asyncio.current_task()
        ):
            session.wait_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await session.wait_task
        if session.process.returncode is None:
            session.process.kill()
            with contextlib.suppress(ProcessLookupError):
                await session.process.wait()
        if session.holds_slot:
            session.holds_slot = False
            self._slots.release()
        await session.stderr.close()
        await asyncio.to_thread(shutil.rmtree, session.work_dir, True)

    @staticmethod
    def _playlist_ready(playlist_path: Path) -> bool:
        if not playlist_path.is_file():
            return False
        try:
            text = playlist_path.read_text(encoding="utf-8")
        except OSError:
            return False
        return "#EXTM3U" in text and "seg_" in text

    def schedule_warm(
        self,
        source: Path,
        clip_id: str,
        *,
        duration_seconds: float | None = None,
        known_video_codec: str | None = None,
    ) -> asyncio.Task[None] | None:
        """Queue a low-priority background pre-transcode (or low-res proxy for long HEVC clips)."""
        if duration_seconds is not None and duration_seconds > MAX_PREWARM_DURATION_SECONDS:
            return None
        if (existing := self._warm_tasks.get(clip_id)) is not None:
            return existing
        task = asyncio.create_task(
            self._warm_clip(
                source,
                clip_id,
                duration_seconds=duration_seconds,
                known_video_codec=known_video_codec,
            ),
            name=f"warm-{clip_id}",
        )
        self._warm_tasks[clip_id] = task
        task.add_done_callback(lambda _t: self._warm_tasks.pop(clip_id, None))
        return task

    async def _warm_clip(
        self,
        source: Path,
        clip_id: str,
        *,
        duration_seconds: float | None = None,
        known_video_codec: str | None = None,
    ) -> None:
        try:
            async with self._warm_lock:
                if not await asyncio.to_thread(source.is_file):
                    return
                target = self._cache_dir / f"{clip_id}.mp4"
                if await asyncio.to_thread(self._is_fresh, target, source):
                    return
                codec = known_video_codec or await probe_video_codec(source)
                if not codec or codec.lower() not in {"hevc", "h265"}:
                    return
                is_long_proxy = (
                    duration_seconds is not None and duration_seconds > LONG_PROXY_DURATION_SECONDS
                )
                if is_long_proxy:
                    await self.ensure_h264(
                        source,
                        clip_id,
                        threads=_LONG_PROXY_THREADS,
                        max_width=LONG_PROXY_MAX_WIDTH,
                        crf=LONG_PROXY_CRF,
                        low_priority=True,
                    )
                    logger.info("Pre-transcoded long HEVC clip %s into H.264 proxy", clip_id)
                else:
                    await self.ensure_h264(
                        source,
                        clip_id,
                        threads=_BACKGROUND_THREADS,
                        low_priority=True,
                    )
                    logger.info("Pre-transcoded HEVC clip %s for fast H.264 playback", clip_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.debug("Background pre-transcode skipped for %s", clip_id, exc_info=True)

    async def close(self) -> None:
        """Cancel any pending transcode, warm, and HLS tasks cleanly."""
        tasks: list[asyncio.Task[object]] = list(self._warm_tasks.values())
        tasks.extend(job.task for job in self._active_jobs.values())
        if self._hls_reaper_task is not None:
            tasks.append(self._hls_reaper_task)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._warm_tasks.clear()
        self._active_jobs.clear()
        self._hls_reaper_task = None
        for cid in list(self._hls_sessions):
            await self._stop_hls_session(cid)

    def evict(self, clip_id: str) -> None:
        """Remove any cached compat file and stop background warming for a deleted clip."""
        if (task := self._warm_tasks.pop(clip_id, None)) is not None:
            task.cancel()
        if (session := self._hls_sessions.pop(clip_id, None)) is not None:
            if session.wait_task is not None and not session.wait_task.done():
                session.wait_task.cancel()
            if session.process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    session.process.kill()
            if session.holds_slot:
                session.holds_slot = False
                self._slots.release()
            shutil.rmtree(session.work_dir, ignore_errors=True)
        (self._cache_dir / f"{clip_id}.mp4").unlink(missing_ok=True)

    def clear_cache(self) -> int:
        """Remove all finished cached H.264 compat clips and stale HLS dirs to reclaim space."""
        if not self._cache_dir.is_dir():
            return 0
        removed = 0
        for path in list(self._cache_dir.glob("*.mp4")):
            if path.name.startswith("."):
                continue
            try:
                path.unlink()
                removed += 1
            except FileNotFoundError:
                pass
        hls_root = self._cache_dir / "hls"
        if hls_root.is_dir():
            active_hls = {
                cid for cid, s in self._hls_sessions.items() if s.process.returncode is None
            }
            for entry in list(hls_root.iterdir()):
                if entry.is_dir() and entry.name not in active_hls:
                    shutil.rmtree(entry, ignore_errors=True)
                    self._hls_sessions.pop(entry.name, None)
                    removed += 1
        return removed

    @staticmethod
    def _is_fresh(target: Path, source: Path) -> bool:
        if not target.is_file():
            return False
        t_stat = target.stat()
        return t_stat.st_size > 0 and t_stat.st_mtime_ns >= source.stat().st_mtime_ns

    @staticmethod
    def _video_encode_args(
        *,
        threads: str | None = None,
        max_width: int = _DEFAULT_MAX_WIDTH,
        crf: int = _DEFAULT_CRF,
    ) -> list[str]:
        thread_args = ["-threads", threads] if threads else []
        return [
            "-vf",
            f"scale='min({max_width},iw)':-2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            *thread_args,
            "-crf",
            str(crf),
            "-g",
            "30",
            "-pix_fmt",
            "yuv420p",
            "-profile:v",
            "main",
            "-level:v",
            "4.0",
        ]

    @staticmethod
    async def _audio_transcode_args(source: Path) -> list[str]:
        _, audio_codec = await probe_media_codecs(source)
        if audio_codec == "aac":
            return ["-c:a", "copy"]
        return ["-c:a", "aac", "-b:a", "96k"]

    async def _transcode(
        self,
        source: Path,
        target: Path,
        *,
        threads: str | None = None,
        max_width: int = _DEFAULT_MAX_WIDTH,
        crf: int = _DEFAULT_CRF,
        low_priority: bool = False,
    ) -> None:
        audio_args = await self._audio_transcode_args(source)
        proc = await asyncio.create_subprocess_exec(
            *_low_priority_prefix(low_priority),
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(source),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0?",
            *self._video_encode_args(
                threads=threads or _BACKGROUND_THREADS,
                max_width=max_width,
                crf=crf,
            ),
            "-copyinkf:a",
            *audio_args,
            "-movflags",
            "+faststart",
            "-f",
            "mp4",
            str(target),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        stderr = StderrTail(proc, f"compat-{source.stem}")
        try:
            rc = await proc.wait()
            if rc != 0 or not await asyncio.to_thread(self._is_non_empty, target):
                await asyncio.to_thread(target.unlink, missing_ok=True)
                msg = f"H.264 compat transcode failed for {source.name}: {stderr.summary()}"
                raise RuntimeError(msg)
        except BaseException:
            if proc.returncode is None:
                proc.kill()
                with contextlib.suppress(ProcessLookupError):
                    await proc.wait()
            await asyncio.to_thread(target.unlink, missing_ok=True)
            raise
        finally:
            await stderr.close()

    @staticmethod
    def _sync_proxy_mtime(target: Path, source: Path) -> None:
        """Align proxy mtime with source so cache eviction drops oldest recordings first."""
        try:
            src_mtime_ns = source.stat().st_mtime_ns
            os.utime(target, ns=(src_mtime_ns, src_mtime_ns))
            if target.stat().st_mtime_ns < src_mtime_ns:
                bumped = src_mtime_ns + 1_000_000_000
                os.utime(target, ns=(bumped, bumped))
        except OSError:
            pass

    @staticmethod
    def _is_non_empty(path: Path) -> bool:
        return path.is_file() and path.stat().st_size > 0

    def _prune_cache(self) -> None:
        if not self._cache_dir.is_dir():
            return
        files = sorted(
            (p for p in self._cache_dir.glob("*.mp4") if not p.name.startswith(".")),
            key=lambda p: p.stat().st_mtime_ns,
            reverse=True,
        )
        for stale in files[self._max_cached_clips :]:
            stale.unlink(missing_ok=True)
