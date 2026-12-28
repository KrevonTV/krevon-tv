"""How loud each song is, so songs play at one level (2026-12-10).

Songs are mastered at very different levels: a 1970s record can be 6-10 dB
quieter than a modern one. The house leveling (audio_leveling) evens out
peaks but doesn't lift a quiet song, so on a radio channel or a shuffle a
quiet song followed a loud one. Few libraries carry ReplayGain tags (this
one has none), so each song is measured once: its integrated loudness
(EBU R128, ffmpeg's ebur128 filter) in library_entries.loudness_lufs, and
the TVs and the phone play it `gain_db` louder or quieter, towards
TARGET_LUFS.

A measured song plays without the house leveling (2026-12-14): that is a
compressor made for a TV's ads and shows, and on a song it squeezed the
music and took about 3 dB off it (three songs measured through it: -16
in, -19 out). A song is at its level already; only the limiter follows,
for the quiet ones that are turned up.

The measuring runs in the background on the server (MusicLoudnessAgent):
newest songs first, one at a time and gently, a song it can't measure
marked UNMEASURABLE so it isn't tried again.
"""
from __future__ import annotations

import logging
import re
import shutil
import sqlite3
import subprocess
import threading
from typing import Any, Dict, Optional

from krevon.agent_supervisor import supervised

_log = logging.getLogger("Krevon.music_loudness")

TARGET_LUFS = -16.0
MAX_CUT_DB = 12.0       # the loudest masters come down at most this much
MAX_BOOST_DB = 6.0      # and the quietest go up at most this much
UNMEASURABLE = -999.0

_INTEGRATED = re.compile(r"Integrated loudness:\s*\n\s*I:\s*(-?[0-9.]+)\s*LUFS")


def gain_db(lufs: Any) -> Optional[float]:
    """How much louder (or, below 0, quieter) to play a song measured at
    `lufs`; None when it hasn't been measured."""
    try:
        v = float(lufs)
    except (TypeError, ValueError):
        return None
    if v <= UNMEASURABLE + 1 or v > 0:
        return None
    return round(max(-MAX_CUT_DB, min(MAX_BOOST_DB, TARGET_LUFS - v)), 1)


def af_option(gain: Optional[float]) -> str:
    """A measured song's loadfile option: mpv's `af` for that file alone,
    in place of the house leveling: `gain` dB louder, then the limiter.
    %n% quotes the value (it holds commas). "" for a song not measured
    yet: it plays through the house leveling, as everything else does."""
    if gain is None:
        return ""
    from krevon.audio_leveling import LIMITER
    value = f"lavfi=[volume={float(gain):.1f}dB,{LIMITER}]"
    return f"af=%{len(value.encode())}%{value}"


def gains_for(db_path: str, paths) -> Dict[str, Optional[float]]:
    """path (stored or real) -> gain, from a library database (a player's
    synced copy too)."""
    paths = [p for p in dict.fromkeys(paths or []) if p]
    if not paths:
        return {}
    out: Dict[str, Optional[float]] = {}
    con = sqlite3.connect(db_path, timeout=10)
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(library_entries)")}
        if "loudness_lufs" not in cols:
            return {}
        for i in range(0, len(paths), 400):
            chunk = paths[i:i + 400]
            marks = ",".join("?" * len(chunk))
            for path, realpath, lufs in con.execute(
                    f"SELECT path, realpath, loudness_lufs FROM library_entries "
                    f"WHERE path IN ({marks}) OR realpath IN ({marks})", chunk + chunk):
                g = gain_db(lufs)
                for k in (path, realpath):
                    if k in chunk:
                        out[k] = g
    finally:
        con.close()
    return out


def measure(path: str, timeout: float = 300.0) -> Optional[float]:
    """A file's integrated loudness (LUFS), or None."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    cmd = [ffmpeg, "-hide_banner", "-nostats", "-nostdin", "-i", path,
           "-map", "0:a:0", "-af", "ebur128=framelog=quiet", "-f", "null", "-"]
    nice = shutil.which("nice")
    if nice:
        cmd = [nice, "-n", "15"] + cmd
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        _log.debug("loudness of %s not measured: %s", path, e)
        return None
    m = _INTEGRATED.search(proc.stderr or "")
    if not m:
        return None
    v = float(m.group(1))
    return v if v < 0 else None


def measure_some(db_path: str, limit: int = 20, stop: Optional[threading.Event] = None) -> Dict[str, int]:
    """Measure up to `limit` songs not measured yet, newest first."""
    con = sqlite3.connect(db_path, timeout=30)
    measured = failed = 0
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(library_entries)")}
        if "loudness_lufs" not in cols:
            return {"measured": 0, "failed": 0, "left": 0}
        rows = con.execute(
            "SELECT id, realpath FROM library_entries WHERE category = 'music' "
            "AND loudness_lufs IS NULL AND realpath IS NOT NULL ORDER BY id DESC LIMIT ?",
            (int(limit),)).fetchall()
        for rid, realpath in rows:
            if stop is not None and stop.is_set():
                break
            v = measure(realpath)
            if v is None:
                failed += 1
            else:
                measured += 1
            con.execute("UPDATE library_entries SET loudness_lufs = ? WHERE id = ?",
                        (UNMEASURABLE if v is None else round(v, 2), rid))
            con.commit()
        left = con.execute("SELECT count(*) FROM library_entries WHERE category = 'music' "
                           "AND loudness_lufs IS NULL AND realpath IS NOT NULL").fetchone()[0]
    finally:
        con.close()
    return {"measured": measured, "failed": failed, "left": int(left)}


class MusicLoudnessAgent:
    """Measures the library's songs in the background, a batch at a time."""

    STARTUP_DELAY_S = 120.0
    BUSY_WAIT_S = 30.0       # between batches while songs are left
    IDLE_WAIT_S = 1800.0     # once all are measured (a scan may add more)
    BATCH = 20

    def __init__(self):
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = threading.Thread(target=supervised(self._run, "music_loudness_agent", self),
                                        name="music-loudness-agent", daemon=True)

    def start(self) -> None:
        if not self._thread.is_alive():
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def nudge(self) -> None:
        self._wake.set()

    def _run(self) -> None:
        if self._stop.wait(self.STARTUP_DELAY_S):
            return
        if not shutil.which("ffmpeg"):
            _log.info("music loudness: no ffmpeg here, songs are not measured")
            return
        from krevon.library_io import LibraryIO
        quiet = False
        while not self._stop.is_set():
            self._wake.clear()
            try:
                out = measure_some(LibraryIO().db_path, self.BATCH, self._stop)
            except Exception as e:  # noqa: BLE001
                _log.warning("music loudness batch failed: %s", e)
                out = {"measured": 0, "failed": 0, "left": 0}
            if out["measured"] or out["failed"]:
                quiet = False
                _log.info("music loudness: %d song(s) measured, %d couldn't be, %d left",
                          out["measured"], out["failed"], out["left"])
            elif not quiet:
                quiet = True
                _log.info("music loudness: every song measured")
            self._wake.wait(self.BUSY_WAIT_S if out["left"] else self.IDLE_WAIT_S)


class _Singleton:
    instance: Optional[MusicLoudnessAgent] = None
    lock = threading.Lock()


def start_singleton() -> MusicLoudnessAgent:
    with _Singleton.lock:
        if _Singleton.instance is None:
            _Singleton.instance = MusicLoudnessAgent()
        _Singleton.instance.start()
        return _Singleton.instance


def nudge() -> None:
    """A scan added songs: measure them soon."""
    if _Singleton.instance is not None:
        _Singleton.instance.nudge()
