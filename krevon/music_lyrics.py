"""A song's lyrics, from the files in the music folder (2026-12-09).

Krevon shows the lyrics that are in the library. Nothing is looked up
unless the owner turns "Lyrics lookup" on (Server > Features, off as
installed; krevon/music_lyrics_lookup.py), and what that finds is written
beside the songs as the same ``.lrc`` files read here, marked as Krevon's
with LRC's own header line ``[re:Krevon]``. Two places, in this order:

1. A ``.lrc`` file beside the song, with the same name (``Song.mp3`` ->
   ``Song.lrc``), as lyrics tools and many rips leave them.
2. Lyrics in the song's own tags: ID3 synced (SYLT) or plain (USLT) in an
   MP3, ``\\xa9lyr`` in an M4A, LYRICS / UNSYNCEDLYRICS / SYNCEDLYRICS in
   FLAC and Ogg.

Timed lyrics ("[01:02.50]a line", LRC) come back as lines with their start
in seconds, so a player can follow the song; plain lyrics as lines without
times. LRC details handled: several times on one line (a chorus), the
[offset:] tag, metadata tags ([ar:], [ti:] ...) left out, word timings
("<01:02.50>") taken out of the text.
"""
from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Optional

MAX_FILE_BYTES = 512 * 1024
MAX_LINES = 3000

_TIME = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
_WORD_TIME = re.compile(r"<\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?>")
_TAG = re.compile(r"^\[([a-zA-Z#]+):(.*)\]\s*$")

# The line that marks a .lrc Krevon wrote (LRC's "the tool that made this
# file"): found lyrics can be told from the owner's own by any server.
MARK = "[re:Krevon]"


def made_by_krevon(text: str) -> bool:
    """Does this .lrc text carry Krevon's mark among its first lines?"""
    for line in (text or "").lstrip("\ufeff").split("\n")[:12]:
        if line.strip() == MARK:
            return True
    return False


def _seconds(m: "re.Match[str]") -> float:
    frac = m.group(3) or "0"
    # ".5" is half a second, ".50" too, ".500" too.
    return int(m.group(1)) * 60 + int(m.group(2)) + int(frac) / (10 ** len(frac))


def _clean(text: str) -> str:
    return _WORD_TIME.sub("", text).replace(" ", " ").strip()


def parse(text: str) -> Optional[Dict[str, Any]]:
    """{"synced": bool, "lines": [{"t": seconds or None, "text": str}]},
    or None when there is nothing to show."""
    if not text or not text.strip():
        return None
    text = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("﻿")
    offset = 0.0
    timed: List[tuple] = []
    plain: List[str] = []
    for raw in text.split("\n"):
        line = raw.strip()
        stamps = []
        while True:
            m = _TIME.match(line)
            if not m:
                break
            stamps.append(_seconds(m))
            line = line[m.end():].lstrip()
        if stamps:
            for t in stamps:
                timed.append((t, _clean(line)))
            continue
        tag = _TAG.match(raw.strip())
        if tag:
            if tag.group(1).lower() == "offset":
                try:
                    # LRC: a positive offset shows the lyrics sooner.
                    offset = int(tag.group(2).strip()) / 1000.0
                except ValueError:
                    pass
            continue
        plain.append(_clean(raw))
    if len(timed) >= 2:
        timed.sort(key=lambda x: x[0])
        lines = [{"t": round(max(0.0, t - offset), 2), "text": s} for t, s in timed[:MAX_LINES]]
        return {"synced": True, "lines": lines}
    # Plain: keep the verse breaks, drop blank lines at the ends.
    while plain and not plain[0]:
        plain.pop(0)
    while plain and not plain[-1]:
        plain.pop()
    if not plain:
        return None
    return {"synced": False, "lines": [{"t": None, "text": s} for s in plain[:MAX_LINES]]}


def _read_text(path: str) -> Optional[str]:
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags)
        with os.fdopen(fd, "rb") as f:
            import stat
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode) or \
                    os.fstat(f.fileno()).st_size > MAX_FILE_BYTES:
                return None
            data = f.read(MAX_FILE_BYTES)
    except OSError:
        return None
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def _sidecar(song: str) -> Optional[str]:
    """The song's .lrc: a plain file beside it, never a link (a link
    named like a song's lyrics could show any file the server can read;
    review 2026-12-09)."""
    stem = os.path.splitext(song)[0]
    for ext in (".lrc", ".LRC", ".Lrc"):
        p = stem + ext
        if os.path.islink(p) or not os.path.isfile(p):
            continue
        if os.path.dirname(os.path.realpath(p)) != os.path.dirname(os.path.realpath(song)):
            continue
        return p
    return None


def _from_tags(song: str) -> Optional[Dict[str, Any]]:
    tags = None
    try:
        import mutagen
        tags = getattr(mutagen.File(song), "tags", None)
    except Exception:  # noqa: BLE001 — an unreadable file has no lyrics to show
        pass
    if tags is None and song.lower().endswith(".mp3"):
        # An MP3 whose audio mutagen can't find may still carry ID3 tags.
        try:
            from mutagen.id3 import ID3
            tags = ID3(song)
        except Exception:  # noqa: BLE001
            return None
    if not tags:
        return None
    try:
        keys = list(tags.keys())
    except Exception:  # noqa: BLE001
        return None
    # ID3 synced lyrics: (text, milliseconds) pairs.
    for k in keys:
        if str(k).startswith("SYLT"):
            frame = tags[k]
            pairs = [(ms / 1000.0, _clean(str(t))) for t, ms in getattr(frame, "text", [])
                     if getattr(frame, "format", 2) == 2]
            if len(pairs) >= 2:
                return {"synced": True,
                        "lines": [{"t": round(t, 2), "text": s} for t, s in sorted(pairs)[:MAX_LINES]]}
    texts = []
    for k in keys:
        name = str(k)
        if name.startswith("USLT"):
            texts.append(str(tags[k]))
        elif name == "\xa9lyr" or name.upper() in ("SYNCEDLYRICS", "LYRICS", "UNSYNCEDLYRICS"):
            v = tags[k]
            texts.append("\n".join(str(x) for x in v) if isinstance(v, list) else str(v))
    # A tag may hold LRC text itself: parse() finds its times.
    parsed = [p for p in (parse(t) for t in texts) if p]
    parsed.sort(key=lambda p: not p["synced"])
    return parsed[0] if parsed else None


def for_file(song: str) -> Optional[Dict[str, Any]]:
    """The lyrics of the song at ``song`` (a path on this server), or None."""
    side = _sidecar(song)
    if side:
        text = _read_text(side) or ""
        got = parse(text)
        if got:
            got["source"] = "lrc"
            if made_by_krevon(text):
                got["from"] = "lrclib"          # looked up, not the owner's own
            return got
        # A .lrc with nothing to show (the marker "Wrong lyrics" leaves is
        # one): the song's own tags, as if it were not there.
    got = _from_tags(song)
    if got:
        got["source"] = "tags"
    return got
