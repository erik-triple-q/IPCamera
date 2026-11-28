"""Keyframe-aligned clip assembly from the rolling pre-roll segment buffer.

Every buffer segment starts on a keyframe, so concatenating consecutive segments yields a
gap-free clip. Recording a separate ffmpeg process and appending it to the pre-roll does not:
its video only begins at the next keyframe, which shows up as a freeze at the join.
"""

import asyncio
import logging
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from ipcamera.infrastructure.ffmpeg_process import hevc_tag_args

logger = logging.getLogger(__name__)

SEGMENT_PATTERN = "seg_%08d.mp4"
_SEGMENT_RE = re.compile(r"^seg_(\d+)\.mp4$")
_VIDEO_TIMESCALE = "90000"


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


def harvest_segments(
    buffer_dir: Path,
    recording: BufferedRecording,
    *,
    include_newest: bool,
) -> None:
    """Move finished segments from ``recording.next_index`` onward into the recording."""
    segments = list_segments(buffer_dir)
    ready = segments if include_newest else segments[:-1]
    for idx, path in ready:
        if idx < recording.next_index:
            continue
        if path.stat().st_size > 0:
            dst = recording.parts_dir / f"part_{len(recording.parts):06d}.mp4"
            # Buffer usually lives in RAM (/dev/shm); move to disk to keep memory bounded.
            shutil.move(path, dst)
            recording.parts.append(dst)
        else:
            path.unlink(missing_ok=True)
        recording.next_index = idx + 1


def prune_segments(buffer_dir: Path, keep_completed: int) -> None:
    """Delete completed segments except the newest ``keep_completed``; never the in-progress one."""
    completed = list_segments(buffer_dir)[:-1]
    stale = completed[: max(0, len(completed) - keep_completed)]
    for _, path in stale:
        path.unlink(missing_ok=True)


async def concat_parts(parts: list[Path], final_path: Path) -> bool:
    """Stream-copy concatenate keyframe-aligned parts into ``final_path``.

    A part written while ffmpeg was killed can be truncated; retry once without the last part.
    """
    candidates = [p for p in parts if p.exists() and p.stat().st_size > 0]
    attempts = [candidates, candidates[:-1]] if len(candidates) > 1 else [candidates]
    for attempt in attempts:
        if not attempt:
            continue
        if await _concat(attempt, final_path):
            return True
    await asyncio.to_thread(final_path.unlink, missing_ok=True)
    return False


async def _concat(parts: list[Path], final_path: Path) -> bool:
    concat_list = parts[0].parent / "concat.txt"
    lines = [f"file '{_escape_concat_path(p.resolve())}'" for p in parts]
    concat_list.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tag_args = await hevc_tag_args(parts[0])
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
        "-c",
        "copy",
        *tag_args,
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
