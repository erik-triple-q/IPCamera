"""Keyframe-aligned clip assembly from the rolling pre-roll segment buffer.

Every buffer segment starts on a keyframe, so concatenating consecutive segments yields a
gap-free clip. Recording a separate ffmpeg process and appending it to the pre-roll does not:
its video only begins at the next keyframe, which shows up as a freeze at the join.
"""

import asyncio
import logging
import re
import shutil
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from ipcamera.domain.models import RecordingClip
from ipcamera.infrastructure.ffmpeg_process import probe_media_codecs

logger = logging.getLogger(__name__)

SEGMENT_PATTERN = "seg_%08d.mkv"
_SEGMENT_RE = re.compile(r"^seg_(\d+)\.(?:mkv|mp4)$")
_VIDEO_TIMESCALE = "90000"
DEFAULT_BUFFER_MAX_BYTES = 64 * 1024 * 1024
DEFAULT_SHM_PARTS_MAX_BYTES = 64 * 1024 * 1024
DEFAULT_SHM_PARTS_MAX_SECONDS = 60.0
DEFAULT_SHM_MIN_FREE_RATIO = 0.40


@dataclass
class BufferedRecording:
    """A clip being collected from buffer segments, moved out of the buffer as they complete."""

    clip_id: str
    started_at: datetime
    trigger_reason: str
    final_path: Path
    parts_dir: Path
    next_index: int
    parts: list[Path] = field(default_factory=list)
    segment_seconds: float | None = None
    on_chunk_ready: Callable[[RecordingClip], Awaitable[None]] | None = None
    disk_parts_dir: Path | None = None
    max_shm_bytes: int = 0
    max_shm_seconds: float = 0.0
    spilled_to_disk: bool = False
    shm_bytes_used: int = 0


def list_segments(buffer_dir: Path) -> list[tuple[int, Path]]:
    """Return buffer segments ordered by sequence number; the last one may still be written."""
    if not buffer_dir.exists():
        return []
    found: list[tuple[int, Path]] = []
    for path in buffer_dir.iterdir():
        match = _SEGMENT_RE.match(path.name)
        if match is not None:
            found.append((int(match.group(1)), path))
    return sorted(found)


def preroll_start_index(buffer_dir: Path, pre_roll_seconds: float, now_ts: float) -> int:
    """Return the first segment index whose content overlaps the pre-roll window.

    Segments are cut on keyframes, so their length follows the camera GOP rather than the
    requested segment time; a segment's mtime marks when it closed (its end time).
    """
    segments = list_segments(buffer_dir)
    if not segments:
        return 0
    window_start = now_ts - pre_roll_seconds
    for idx, path in segments[:-1]:
        if path.stat().st_mtime > window_start:
            return idx
    return segments[-1][0]


def _spill_to_disk(recording: BufferedRecording) -> None:
    if recording.spilled_to_disk or recording.disk_parts_dir is None:
        return
    old_dir = recording.parts_dir
    recording.disk_parts_dir.mkdir(parents=True, exist_ok=True)
    moved: list[Path] = []
    for part in recording.parts:
        dst = recording.disk_parts_dir / part.name
        shutil.move(part, dst)
        moved.append(dst)
    recording.parts = moved
    recording.parts_dir = recording.disk_parts_dir
    recording.spilled_to_disk = True
    shutil.rmtree(old_dir, ignore_errors=True)


def harvest_segments(
    buffer_dir: Path,
    recording: BufferedRecording,
    *,
    include_newest: bool,
    elapsed_seconds: float | None = None,
) -> None:
    """Move finished segments from ``recording.next_index`` onward into the recording."""
    segments = list_segments(buffer_dir)
    ready = segments if include_newest else segments[:-1]
    for idx, path in ready:
        if idx < recording.next_index:
            continue
        size = path.stat().st_size
        if size > 0:
            should_spill = (
                not recording.spilled_to_disk
                and recording.disk_parts_dir is not None
                and (
                    recording.segment_seconds is not None
                    or (
                        recording.max_shm_bytes > 0
                        and recording.shm_bytes_used + size > recording.max_shm_bytes
                    )
                    or (
                        recording.max_shm_seconds > 0
                        and elapsed_seconds is not None
                        and elapsed_seconds > recording.max_shm_seconds
                    )
                )
            )
            if should_spill:
                _spill_to_disk(recording)
            dst = recording.parts_dir / f"part_{len(recording.parts):06d}{path.suffix}"
            # Zero-copy rename when staying in /dev/shm; fallback to shutil.move across devices.
            try:
                path.replace(dst)
            except OSError:
                shutil.move(path, dst)
            recording.parts.append(dst)
            if not recording.spilled_to_disk and recording.disk_parts_dir is not None:
                recording.shm_bytes_used += size
        else:
            path.unlink(missing_ok=True)
        recording.next_index = idx + 1


def prune_segments(
    buffer_dir: Path,
    keep_completed: int,
    *,
    max_bytes: int | None = DEFAULT_BUFFER_MAX_BYTES,
) -> None:
    """Delete old completed segments by count and byte cap; keep at least 2 and in-progress."""
    completed = list_segments(buffer_dir)[:-1]
    keep_floor = min(2, len(completed))
    target_keep = max(keep_floor, keep_completed)
    stale_count = max(0, len(completed) - target_keep)
    for _, path in completed[:stale_count]:
        path.unlink(missing_ok=True)
    if max_bytes is None:
        return
    remaining = completed[stale_count:]
    sizes: list[tuple[Path, int]] = []
    for _, path in remaining:
        try:
            sizes.append((path, path.stat().st_size))
        except FileNotFoundError:
            sizes.append((path, 0))
    total = sum(size for _, size in sizes)
    idx = 0
    while len(sizes) - idx > 2 and total > max_bytes:
        path, size = sizes[idx]
        path.unlink(missing_ok=True)
        total -= size
        idx += 1


async def concat_parts(
    parts: list[Path],
    final_path: Path,
    *,
    audio_args: Sequence[str] = ("-c:a", "copy"),
    fallback_audio_args: Sequence[str] | None = None,
) -> bool:
    """Stream-copy video and encode/copy audio across keyframe-aligned parts into ``final_path``.

    A part written while ffmpeg was killed can be truncated; retry once without the last part.
    """
    candidates = [p for p in parts if p.exists() and p.stat().st_size > 0]
    attempts = [candidates, candidates[:-1]] if len(candidates) > 1 else [candidates]
    for attempt in attempts:
        if not attempt:
            continue
        if await _concat(
            attempt,
            final_path,
            audio_args=audio_args,
            fallback_audio_args=fallback_audio_args,
        ):
            return True
    await asyncio.to_thread(final_path.unlink, missing_ok=True)
    return False


async def _concat(
    parts: list[Path],
    final_path: Path,
    *,
    audio_args: Sequence[str] = ("-c:a", "copy"),
    fallback_audio_args: Sequence[str] | None = None,
) -> bool:
    concat_list = parts[0].parent / "concat.txt"
    lines = [f"file '{_escape_concat_path(p.resolve())}'" for p in parts]
    concat_list.write_text("\n".join(lines) + "\n", encoding="utf-8")
    video_codec, audio_codec = await probe_media_codecs(parts[0])
    tag_args = ["-tag:v", "hvc1"] if video_codec == "hevc" else []
    effective_audio_args = audio_args
    if (
        tuple(audio_args) == ("-c:a", "copy")
        and fallback_audio_args is not None
        and audio_codec not in (None, "aac")
    ):
        logger.warning(
            "Source audio codec '%s' is not MP4-copy compatible for %s; encoding to AAC",
            audio_codec,
            final_path.name,
        )
        effective_audio_args = fallback_audio_args
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-fflags",
        "+genpts",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(concat_list),
        "-map",
        "0:v:0",
        "-map",
        "0:a:0?",
        "-c:v",
        "copy",
        "-copyinkf:a",
        *tag_args,
        *effective_audio_args,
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
    ok = proc.returncode == 0 and await asyncio.to_thread(_is_non_empty_file, final_path)
    if not ok:
        logger.warning(
            "Segment concat failed for %s: %s",
            final_path.name,
            stderr.decode(errors="replace").strip(),
        )
    return ok


def _is_non_empty_file(path: Path) -> bool:
    return path.exists() and path.stat().st_size > 0


def _escape_concat_path(path: Path) -> str:
    # The concat demuxer uses single-quoted strings; a literal quote is written as '\''.
    return str(path).replace("'", "'\\''")
