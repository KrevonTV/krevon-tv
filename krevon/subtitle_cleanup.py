"""Subtitle clean-up: subtitle text kept as web code, made plain in the
library's files (2026-12-08).

Subtitles made from TV captions (a streaming service's, here) store ">>"
as "&gt;&gt;" in their SRT tracks. A player shows an SRT track as it is
written, so a TV showed "&gt;&gt; OKAY, WAKE UP." (Krevon's own Apple
engine now reads them as characters; a Linux or Windows player, or any
other app, doesn't). This finds the files and fixes them:

  * check: every library video's SRT tracks (in an MKV) and the .srt files
    beside it, looked through for entities (&gt; &lt; &amp; &quot; &apos;
    &nbsp; and numbered ones). The first CHECK_SECONDS of an embedded
    track are read (a file made from captions has them every few lines;
    reading the whole file would take hours across a library). Results
    are kept in runtime/subtitle_check.json by path, size and time, so a
    second check only reads what changed. Nothing is written to media.
  * clean: an embedded track is fixed by a conversion job
    (transcode_worker, video_codec SUBTITLES): the same file with every
    such SRT track's text made plain, video, audio and the rest copied as
    they are, swapped in when the file isn't on the air, the original to
    media/.Trash. A .srt beside the file is fixed at once, its original to
    media/.Trash.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import subprocess
import threading
import time
from typing import Dict, List, Optional, Tuple

from krevon.subtitle_text import plain

_log = logging.getLogger("Krevon.subtitle_cleanup")

# The conversion job's "video codec": the subtitle clean-up.
SUBTITLES = "subtitles"
CHECK_SECONDS = 1200
STATE_PATH = os.path.join("runtime", "subtitle_check.json")
# Containers whose SRT tracks the clean-up rewrites.
_EMBED_EXTS = (".mkv",)
_VIDEO_EXTS = (".mkv", ".mp4", ".m4v", ".avi", ".mov", ".wmv", ".mpg", ".mpeg", ".ts", ".webm")

_ENTITY = re.compile(r"&(?:gt|lt|amp|quot|apos|nbsp|#\d{1,6}|#x[0-9a-f]{1,5});", re.I)
_TIMING = re.compile(r"^\s*\d{1,2}:\d{2}:\d{2}[,.]\d{1,3}\s*-->")


# ---------------------------------------------------------------------
# Text
# ---------------------------------------------------------------------


def clean_srt(text: str) -> Tuple[str, int, Optional[Tuple[str, str]]]:
    """An SRT's text lines made plain (numbers and timings untouched).
    Returns (text, lines changed, first change as (before, after))."""
    out: List[str] = []
    changed = 0
    sample: Optional[Tuple[str, str]] = None
    for line in text.split("\n"):
        if _TIMING.match(line) or line.strip().isdigit() or not _ENTITY.search(line):
            out.append(line)
            continue
        fixed = plain(line)
        if fixed != line:
            changed += 1
            if sample is None:
                sample = (line.strip(), fixed.strip())
        out.append(fixed)
    return "\n".join(out), changed, sample


# ---------------------------------------------------------------------
# Reading a file's tracks
# ---------------------------------------------------------------------


def _nice() -> List[str]:
    from krevon.low_priority import idle_io_prefix, nice_prefix
    return list(idle_io_prefix()) + list(nice_prefix(19))


def srt_tracks(path: str) -> List[Dict[str, object]]:
    """A file's SRT tracks: subtitle ordinal, stream index, language,
    title, default and forced."""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "s",
             "-show_entries", "stream=index,codec_name:stream_tags=language,title"
             ":stream_disposition=default,forced", "-of", "json", path],
            capture_output=True, text=True, timeout=60).stdout
        streams = json.loads(out or "{}").get("streams", [])
    except (subprocess.SubprocessError, OSError, ValueError):
        return []
    tracks = []
    for ordinal, st in enumerate(streams):
        if st.get("codec_name") != "subrip":
            continue
        tags = st.get("tags") or {}
        disp = st.get("disposition") or {}
        tracks.append({"ordinal": ordinal, "index": st.get("index"),
                       "lang": tags.get("language", ""), "title": tags.get("title", ""),
                       "default": bool(disp.get("default")), "forced": bool(disp.get("forced"))})
    return tracks


def read_track(path: str, ordinal: int, seconds: Optional[int] = None) -> Optional[str]:
    """An SRT track's text as it is stored (no conversion)."""
    cmd = [*_nice(), "ffmpeg", "-nostdin", "-v", "error"]
    if seconds:
        cmd += ["-t", str(seconds)]       # on the input: reads only that much of the file
    cmd += ["-i", path, "-map", f"0:s:{ordinal}", "-c:s", "copy", "-f", "srt", "-"]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=3600)
    except (subprocess.SubprocessError, OSError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.decode("utf-8", errors="replace")


def srt_sidecars(path: str) -> List[str]:
    from krevon.library_retire import sidecars
    try:
        return [s for s in sidecars(path) if s.lower().endswith(".srt")]
    except Exception:  # noqa: BLE001
        return []


def check_file(path: str, seconds: int = CHECK_SECONDS) -> Optional[Dict[str, object]]:
    """What the clean-up would change in one file, or None."""
    tracks: List[Dict[str, object]] = []
    if path.lower().endswith(_EMBED_EXTS):
        for t in srt_tracks(path):
            text = read_track(path, int(t["ordinal"]), seconds)
            if not text:
                continue
            _, n, sample = clean_srt(text)
            if n:
                tracks.append({**t, "lines": n, "before": sample[0], "after": sample[1]})
    sides: List[Dict[str, object]] = []
    for side in srt_sidecars(path):
        try:
            with open(side, encoding="utf-8", errors="replace") as f:
                _, n, sample = clean_srt(f.read())
        except OSError:
            continue
        if n:
            sides.append({"path": side, "lines": n, "before": sample[0], "after": sample[1]})
    if not tracks and not sides:
        return None
    return {"path": path, "tracks": tracks, "sidecars": sides}


# ---------------------------------------------------------------------
# The check across the library
# ---------------------------------------------------------------------


class Check:
    """One background check at a time; its findings kept in STATE_PATH."""

    def __init__(self, state_path: str = STATE_PATH) -> None:
        self.state_path = state_path
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self.state = self._load()
        self.state.update({"running": False})

    def _load(self) -> Dict[str, object]:
        try:
            with open(self.state_path) as f:
                data = json.load(f)
            if isinstance(data, dict):
                data.setdefault("files", {})
                return data
        except (OSError, ValueError):
            pass
        return {"files": {}, "checked": 0, "total": 0, "finished_at": None}

    def _save(self) -> None:
        os.makedirs(os.path.dirname(self.state_path) or ".", exist_ok=True)
        tmp = self.state_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.state, f)
        os.replace(tmp, self.state_path)

    def start(self, paths: List[str]) -> bool:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return False
            self._stop.clear()
            self.state.update({"running": True, "checked": 0, "total": len(paths),
                               "started_at": time.time(), "finished_at": None})
            self._thread = threading.Thread(target=self._run, args=(paths,),
                                            name="subtitle-check", daemon=True)
            self._thread.start()
            return True

    def stop(self) -> None:
        self._stop.set()

    def _run(self, paths: List[str]) -> None:
        files: Dict[str, dict] = self.state["files"]           # type: ignore[assignment]
        seen = set()
        try:
            for n, path in enumerate(paths, start=1):
                if self._stop.is_set():
                    break
                seen.add(path)
                # The findings are read by the page (report) and changed by
                # a clean-up (forget) while this runs: every change and read
                # under the lock, the slow check outside it (review
                # 2026-12-09: "dictionary changed size during iteration").
                try:
                    st = os.stat(path)
                except OSError:
                    with self._lock:
                        files.pop(path, None)
                    continue
                with self._lock:
                    known = files.get(path)
                if not (known and known.get("size") == st.st_size and known.get("mtime") == st.st_mtime):
                    entry = {"size": st.st_size, "mtime": st.st_mtime, "finding": check_file(path)}
                    with self._lock:
                        files[path] = entry
                self.state["checked"] = n
                if n % 25 == 0:
                    with self._lock:
                        self._save()
            if not self._stop.is_set():
                with self._lock:
                    for gone in [p for p in files if p not in seen]:
                        files.pop(gone, None)
        except Exception:  # noqa: BLE001
            _log.exception("subtitle check stopped")
        finally:
            self.state.update({"running": False, "finished_at": time.time()})
            with self._lock:
                self._save()
                found = sum(1 for f in files.values() if f.get("finding"))
            _log.info("subtitle check: %d of %d files have subtitle text to clean",
                      found, len(files))

    def report(self) -> Dict[str, object]:
        files: Dict[str, dict] = self.state.get("files", {})    # type: ignore[assignment]
        with self._lock:
            findings = [f["finding"] for f in list(files.values()) if f.get("finding")]
        findings.sort(key=lambda f: f["path"].lower())
        return {"running": bool(self.state.get("running")),
                "checked": self.state.get("checked", 0), "total": self.state.get("total", 0),
                "finished_at": self.state.get("finished_at"), "files": findings}

    def forget(self, path: str) -> None:
        """A file was cleaned: checked again next time."""
        files: Dict[str, dict] = self.state.get("files", {})    # type: ignore[assignment]
        with self._lock:
            files.pop(path, None)
            self._save()


_check: Optional[Check] = None
_check_lock = threading.Lock()


def get_check() -> Check:
    global _check
    with _check_lock:
        if _check is None:
            _check = Check()
        return _check


def library_videos(db_path: str) -> List[str]:
    """Every library file on disk that is a video."""
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = con.execute("SELECT DISTINCT COALESCE(realpath, path) FROM library_entries").fetchall()
    finally:
        con.close()
    out = []
    for (p,) in rows:
        if p and p.lower().endswith(_VIDEO_EXTS) and os.path.isfile(p):
            out.append(p)
    return sorted(out)


# ---------------------------------------------------------------------
# Cleaning
# ---------------------------------------------------------------------


def clean_sidecar(path: str) -> bool:
    """A .srt beside a video made plain; the original to media/.Trash."""
    from krevon.library_retire import move, trash_path
    # Read in the file's own encoding and write it back in it: read as
    # UTF-8 with replacement, a Windows-1252 .srt came back with every
    # accented letter turned to U+FFFD (review 2026-12-09).
    with open(path, "rb") as f:
        raw = f.read()
    encoding = None
    for enc in ("utf-8-sig", "cp1252"):
        try:
            original = raw.decode(enc)
            encoding = enc
            break
        except UnicodeDecodeError:
            continue
    if encoding is None:
        _log.info("subtitle clean-up: %s left as it is (its encoding is not UTF-8 or Windows-1252)", path)
        return False
    text, n, _ = clean_srt(original)
    if not n:
        return False
    try:
        data = text.encode(encoding)
    except UnicodeEncodeError:
        # A character the old encoding has no room for (an entity became
        # one): UTF-8 with its mark, which players read.
        data = text.encode("utf-8-sig")
    tmp = path + ".clean.tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    move(path, trash_path(path))
    os.replace(tmp, path)
    _log.info("subtitle clean-up: %s (%d lines), original to .Trash", path, n)
    return True


def prepare_tracks(src: str, workdir: str) -> Dict[int, str]:
    """Every SRT track of `src` with text to clean, written plain into
    `workdir`: {subtitle ordinal: .srt path}. Empty when nothing changes."""
    os.makedirs(workdir, exist_ok=True)
    out: Dict[int, str] = {}
    for t in srt_tracks(src):
        text = read_track(src, int(t["ordinal"]))
        if not text:
            continue
        fixed, n, _ = clean_srt(text)
        if not n:
            continue
        p = os.path.join(workdir, f"{t['ordinal']}.srt")
        with open(p, "w", encoding="utf-8") as f:
            f.write(fixed)
        out[int(t["ordinal"])] = p
    return out


def build_command(src: str, out_path: str, replaced: Dict[int, str],
                  nice_level: int = 19) -> List[str]:
    """ffmpeg's arguments: every stream of `src` in its order, copied, but
    each replaced SRT track taken from its plain file, with the track's
    language, title and default/forced kept."""
    from krevon.low_priority import nice_prefix
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=index,codec_type", "-of", "json", src],
        capture_output=True, text=True, timeout=60).stdout
    streams = json.loads(probe or "{}").get("streams", [])
    cmd = [*nice_prefix(nice_level), "ffmpeg", "-nostdin", "-hide_banner", "-y", "-i", src]
    inputs: Dict[int, int] = {}
    for ordinal, p in sorted(replaced.items()):
        inputs[ordinal] = len(inputs) + 1
        cmd += ["-i", p]
    maps: List[str] = []
    meta: List[str] = []
    sub_ordinal = -1
    for out_idx, st in enumerate(streams):
        idx = st["index"]
        # Each stream's tags from its own original (naming one stream's
        # source turns ffmpeg's copying of the rest off).
        meta += [f"-map_metadata:s:{out_idx}", f"0:s:{idx}"]
        if st.get("codec_type") == "subtitle":
            sub_ordinal += 1
            if sub_ordinal in inputs:
                maps += ["-map", f"{inputs[sub_ordinal]}:s:0"]
                meta += [f"-disposition:{out_idx}", _disposition(src, sub_ordinal)]
                continue
        maps += ["-map", f"0:{idx}"]
    cmd += maps + ["-map_metadata", "0", "-map_chapters", "0", "-c", "copy", *meta,
                   "-progress", "pipe:1", "-loglevel", "error", out_path]
    return cmd


def _disposition(src: str, ordinal: int) -> str:
    for t in srt_tracks(src):
        if int(t["ordinal"]) == ordinal:
            flags = [k for k in ("default", "forced") if t.get(k)]
            return "+".join(flags) if flags else "0"
    return "0"


# ---------------------------------------------------------------------
# Plain copies for players that show an SRT track as it is written
# ---------------------------------------------------------------------
#
# Krevon's Apple players read web code as characters (their engine is
# patched). The Linux and Windows players use an mpv Krevon doesn't
# build, so an MKV whose SRT track has "&gt;&gt;" shows it as written
# until the file is cleaned. Those players already ask for the subtitle
# files beside each video (/media/subs); asked with plain=1, the list
# also has a plain copy of each of the file's own tracks that needs one,
# which the player shows in place of the track. No file in the library
# changes.
#
# Made to be cheap on a small server (a NAS, a Pi): a file's first look
# reads only the first QUICK_LOOK_SECONDS of its tracks; only a file with
# web code in them is read through, by one worker at a time, at the
# lowest processor and disk priority; each copy (a few dozen KB of text)
# is kept, so a file is done once (again only if it changes).

QUICK_LOOK_SECONDS = 180
PLAIN_ROOT = os.path.join("runtime", "subtitle_plain")
PLAIN_KEEP_DAYS = 120


class PlainCopies:
    def __init__(self, root: str = PLAIN_ROOT) -> None:
        self.root = root
        self._lock = threading.Lock()
        self._queue: List[str] = []
        self._busy: set = set()
        self._worker: Optional[threading.Thread] = None
        self._index_path = os.path.join(root, "index.json")
        self._index: Dict[str, dict] = self._load()

    # the index: {realpath: {size, mtime, tracks: {ordinal: {lang, file}}, used}}

    def _load(self) -> Dict[str, dict]:
        try:
            with open(self._index_path) as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self) -> None:
        os.makedirs(self.root, exist_ok=True)
        tmp = self._index_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self._index, f)
        os.replace(tmp, self._index_path)

    @staticmethod
    def key(realpath: str) -> str:
        import hashlib
        return hashlib.sha1(realpath.encode("utf-8", "surrogateescape")).hexdigest()[:20]

    def offer(self, realpath: str) -> Tuple[List[Dict[str, object]], bool]:
        """The plain copies of a file's tracks that need one (ordinal,
        language, file name), and whether they are still being made."""
        if not realpath.lower().endswith(_EMBED_EXTS):
            return [], False
        try:
            st = os.stat(realpath)
        except OSError:
            return [], False
        with self._lock:
            known = self._index.get(realpath)
            if known and known.get("size") == st.st_size and known.get("mtime") == st.st_mtime:
                known["used"] = time.time()
                tracks = [{"ordinal": int(o), "lang": t.get("lang", ""), "file": t["file"]}
                          for o, t in sorted(known.get("tracks", {}).items(), key=lambda kv: int(kv[0]))
                          if os.path.isfile(os.path.join(self.root, t["file"]))]
                return tracks, False
            if realpath not in self._busy and realpath not in self._queue:
                self._queue.append(realpath)
                if self._worker is None or not self._worker.is_alive():
                    self._worker = threading.Thread(target=self._run, name="subtitle-plain",
                                                    daemon=True)
                    self._worker.start()
            return [], True

    def path_of(self, name: str) -> Optional[str]:
        """A copy's file, by the name offer() gave (nothing else)."""
        if not re.fullmatch(r"[0-9a-f]{20}_\d{1,3}\.srt", name):
            return None
        p = os.path.join(self.root, name)
        return p if os.path.isfile(p) else None

    def _run(self) -> None:
        while True:
            with self._lock:
                if not self._queue:
                    self._worker = None
                    return
                path = self._queue.pop(0)
                self._busy.add(path)
            try:
                self._make(path)
            except Exception:  # noqa: BLE001
                _log.exception("plain subtitles for %s", path)
            finally:
                with self._lock:
                    self._busy.discard(path)

    def _make(self, realpath: str) -> None:
        st = os.stat(realpath)
        made: Dict[str, dict] = {}
        for t in srt_tracks(realpath):
            ordinal = int(t["ordinal"])
            look = read_track(realpath, ordinal, QUICK_LOOK_SECONDS)
            if not look or not clean_srt(look)[1]:
                continue                       # nothing written as web code
            # The whole track: through the file's index when it has one
            # (krevon/mkv_subs.py, about a second), else by reading the
            # whole file.
            from krevon import mkv_subs
            text = mkv_subs.read_srt(realpath, ordinal) or read_track(realpath, ordinal)
            if not text:
                continue
            fixed, n, _ = clean_srt(text)
            if not n:
                continue
            os.makedirs(self.root, exist_ok=True)
            name = f"{self.key(realpath)}_{ordinal}.srt"
            tmp = os.path.join(self.root, name + ".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(fixed)
            os.replace(tmp, os.path.join(self.root, name))
            made[str(ordinal)] = {"lang": t.get("lang", ""), "file": name}
        with self._lock:
            self._index[realpath] = {"size": st.st_size, "mtime": st.st_mtime,
                                     "tracks": made, "used": time.time()}
            self._sweep()
            self._save()
        if made:
            _log.info("plain subtitles for %s: %d track(s)", os.path.basename(realpath), len(made))

    def _sweep(self) -> None:
        """Copies of files gone, changed or unplayed for PLAIN_KEEP_DAYS
        (lock held)."""
        cutoff = time.time() - PLAIN_KEEP_DAYS * 86400
        for path, entry in list(self._index.items()):
            if os.path.isfile(path) and entry.get("used", 0) >= cutoff:
                continue
            for t in entry.get("tracks", {}).values():
                try:
                    os.remove(os.path.join(self.root, t["file"]))
                except OSError:
                    pass
            del self._index[path]


_plain: Optional[PlainCopies] = None


def get_plain() -> PlainCopies:
    global _plain
    with _check_lock:
        if _plain is None:
            _plain = PlainCopies()
        return _plain
