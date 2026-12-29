"""On-demand and background H.264 transcode of HEVC clips for smooth browser/iOS playback."""

import asyncio
import contextlib
import logging
import tempfile
from pathlib import Path

from ipcamera.infrastructure.ffmpeg_process import StderrTail, probe_video_codec

logger = logging.getLogger(__name__)

_DEFAULT_MAX_CACHED_CLIPS = 30
_BACKGROUND_THREADS = "2"


class ClipTranscoder:
    """Transcodes HEVC clips to seekable H.264/AAC MP4 files with Range/206 support (iOS-safe)."""

    def __init__(
        self,
        cache_dir: Path | None = None,
        *,
        max_concurrent: int = 2,
        max_cached_clips: int = _DEFAULT_MAX_CACHED_CLIPS,
    ) -> None:
        self._cache_dir = cache_dir or (Path(tempfile.gettempdir()) / "ipcamera_compat")
        self._slots = asyncio.Semaphore(max_concurrent)
        self._warm_lock = asyncio.Lock()
        self._max_cached_clips = max(1, max_cached_clips)
        self._locks: dict[str, asyncio.Lock] = {}
        self._warm_tasks: dict[str, asyncio.Task[None]] = {}

    def _lock_for(self, clip_id: str) -> asyncio.Lock:
        lock = self._locks.get(clip_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[clip_id] = lock
        return lock

    async def ensure_h264(
        self,
        source: Path,
        clip_id: str,
        *,
        threads: str | None = None,
    ) -> Path:
        """Return a cached H.264/AAC MP4 for ``source``, transcoding once on demand.

        Serving a real file via FileResponse gives iOS Safari the HTTP 206 Range support
        and Content-Length it requires to play MP4s without a black screen.
        """
        target = self._cache_dir / f"{clip_id}.mp4"
        if await asyncio.to_thread(self._is_fresh, target, source):
            return target

        async with self._lock_for(clip_id):
            if await asyncio.to_thread(self._is_fresh, target, source):
                return target
            await asyncio.to_thread(self._cache_dir.mkdir, parents=True, exist_ok=True)
            tmp_target = self._cache_dir / f".{clip_id}.tmp.mp4"
            async with self._slots:
                await self._transcode(source, tmp_target, threads=threads)
            await asyncio.to_thread(tmp_target.replace, target)
            await asyncio.to_thread(self._prune_cache)
            return target

    def schedule_warm(self, source: Path, clip_id: str) -> None:
        """Queue a low-priority background pre-transcode if ``source`` is an HEVC clip."""
        if clip_id in self._warm_tasks:
            return
        task = asyncio.create_task(self._warm_clip(source, clip_id), name=f"warm-{clip_id}")
        self._warm_tasks[clip_id] = task
        task.add_done_callback(lambda _t: self._warm_tasks.pop(clip_id, None))

    async def _warm_clip(self, source: Path, clip_id: str) -> None:
        try:
            async with self._warm_lock:
                if not await asyncio.to_thread(source.is_file):
                    return
                target = self._cache_dir / f"{clip_id}.mp4"
                if await asyncio.to_thread(self._is_fresh, target, source):
                    return
                if await probe_video_codec(source) != "hevc":
                    return
                await self.ensure_h264(source, clip_id, threads=_BACKGROUND_THREADS)
                logger.info("Pre-transcoded HEVC clip %s for fast H.264 playback", clip_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.debug("Background pre-transcode skipped for %s", clip_id, exc_info=True)

    async def close(self) -> None:
        """Cancel any pending background pre-transcode tasks cleanly."""
        tasks = list(self._warm_tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._warm_tasks.clear()

    def evict(self, clip_id: str) -> None:
        """Remove any cached compat file for a deleted clip."""
        if (task := self._warm_tasks.pop(clip_id, None)) is not None:
            task.cancel()
        (self._cache_dir / f"{clip_id}.mp4").unlink(missing_ok=True)
        self._locks.pop(clip_id, None)

    def clear_cache(self) -> int:
        """Remove all finished cached H.264 compat clips to reclaim disk space."""
        if not self._cache_dir.is_dir():
            return 0
        removed = 0
        for path in list(self._cache_dir.glob("*.mp4")):
            if path.name.startswith("."):
                continue
            try:
                path.unlink()
                self._locks.pop(path.stem, None)
                removed += 1
            except FileNotFoundError:
                pass
        return removed

    @staticmethod
    def _is_fresh(target: Path, source: Path) -> bool:
        if not target.is_file():
            return False
        t_stat = target.stat()
        return t_stat.st_size > 0 and t_stat.st_mtime_ns >= source.stat().st_mtime_ns

    async def _transcode(
        self,
        source: Path,
        target: Path,
        *,
        threads: str | None = None,
    ) -> None:
        thread_args = ["-threads", threads] if threads else []
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg",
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
            "-vf",
            "scale='min(1280,iw)':-2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            *thread_args,
            "-crf",
            "26",
            "-g",
            "30",
            "-pix_fmt",
            "yuv420p",
            "-profile:v",
            "main",
            "-level:v",
            "4.0",
            "-c:a",
            "aac",
            "-b:a",
            "96k",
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
            self._locks.pop(stale.stem, None)
