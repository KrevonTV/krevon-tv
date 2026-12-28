"""What a break point looks and sounds like, for setting one by hand
(the Library's edit window): a still picture at a time in the file, and a
few seconds of it either side of the break.

Both are made by ffmpeg on the CPU when asked for and sent straight back;
nothing is kept. Only an episode's or a movie's file is opened, and only
one the library holds (a path that is not a library entry is refused, so
this is no way to read other files).
"""
from __future__ import annotations

import logging
import subprocess
from typing import List, Optional, Tuple

from krevon.db_util import connect_db
from krevon.station_manager import StationManager

_log = logging.getLogger("Krevon.break_preview")

#: The kinds of file that take break points (chapter_worker's own list).
CATEGORIES = ("shows", "movies")
#: Seconds of the programme before and after the break in a clip.
CLIP_BEFORE_S = 8.0
CLIP_AFTER_S = 4.0
_FRAME_TIMEOUT_S = 20
_CLIP_TIMEOUT_S = 60


def entry_length(realpath: str) -> Optional[float]:
    """The file's length when it is an episode or a movie the library
    holds; None for anything else."""
    conn = connect_db(StationManager().server_conf["db_path"])
    try:
        row = conn.execute(
            "SELECT category, duration FROM library_entries WHERE realpath=?",
            (realpath,)).fetchone()
    finally:
        conn.close()
    if not row or row[0] not in CATEGORIES or not row[1]:
        return None
    return float(row[1])


def frame_command(realpath: str, t: float) -> List[str]:
    """One picture at `t`, 270 lines tall, as a JPEG on stdout."""
    return ["ffmpeg", "-nostdin", "-loglevel", "error",
            "-ss", f"{max(0.0, t):.3f}", "-i", realpath,
            "-frames:v", "1", "-vf", "scale=-2:270",
            "-q:v", "5", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"]


def clip_window(t: float, duration: float) -> Tuple[float, float, float]:
    """(start, length, where the break falls in the clip) for a break at
    `t`: CLIP_BEFORE_S before it and CLIP_AFTER_S after, inside the file."""
    start = max(0.0, t - CLIP_BEFORE_S)
    end = min(float(duration), t + CLIP_AFTER_S)
    return start, max(0.5, end - start), t - start


def clip_command(realpath: str, start: float, length: float) -> List[str]:
    """`length` seconds from `start` as a small MP4 a browser plays from
    a single answer (360 lines, stereo). The CPU's encoder, by name: this
    must never be handed to the graphics card."""
    return ["ffmpeg", "-nostdin", "-loglevel", "error",
            "-ss", f"{start:.3f}", "-i", realpath, "-t", f"{length:.3f}",
            "-map", "0:v:0", "-map", "0:a:0?",
            "-vf", "scale=-2:360", "-c:v", "libx264", "-preset", "veryfast",
            "-crf", "26", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ac", "2", "-b:a", "96k",
            "-movflags", "frag_keyframe+empty_moov+default_base_moof",
            "-f", "mp4", "pipe:1"]


def _run(cmd: List[str], timeout: int) -> Optional[bytes]:
    try:
        from krevon.low_priority import nice_prefix
        cmd = [*nice_prefix(10), *cmd]
    except Exception:  # noqa: BLE001 — niceness is a courtesy
        pass
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except (subprocess.TimeoutExpired, OSError) as e:
        _log.info("break preview not made: %s", e)
        return None
    if proc.returncode != 0 or not proc.stdout:
        _log.info("break preview not made (ffmpeg %s): %s", proc.returncode,
                  (proc.stderr or b"").decode("utf-8", "replace").strip()[-200:])
        return None
    return proc.stdout


def frame(realpath: str, t: float) -> Optional[bytes]:
    return _run(frame_command(realpath, t), _FRAME_TIMEOUT_S)


def clip(realpath: str, t: float, duration: float) -> Optional[bytes]:
    start, length, _ = clip_window(t, duration)
    return _run(clip_command(realpath, start, length), _CLIP_TIMEOUT_S)
