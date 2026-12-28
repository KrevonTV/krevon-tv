"""A song's genres, for music (2026-12-10).

Read from the song's own tags (ID3 TCON, MP4 (c)gen, Vorbis GENRE) into the
library's ``genres`` column, which movies already use: a JSON list of names.
The radio channel's dayparts choose songs by them ("soft rock and folk in the
mornings").

Tags are messy: "Rock; Pop", "Rock/Pop", "(17)" (an ID3v1 number: Rock),
"(17)Rock", "rock". Each becomes names, numbers resolved, the case of the
first spelling kept, no duplicates.

Songs already in the library get theirs from ``fill_missing`` after each
scan (unchanged files take the scanner's fast path and are never read
again): one file per album is read (an album's songs nearly always share its
genre), and a song with none gets "[]" so it isn't read again.
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
from typing import Any, Dict, List

_log = logging.getLogger("Krevon.music_genre")

_KEYS = ("TCON", "genre", "GENRE", "\xa9gen", "gnre")
_SPLIT = re.compile(r"\s*(?:;|/|\||\x00|,(?=\s*[A-Z(]))\s*")
_NUMBER = re.compile(r"^\((\d{1,3})\)\s*(.*)$")


def _id3v1(n: int) -> str:
    try:
        from mutagen._constants import GENRES  # type: ignore
        return GENRES[n] if 0 <= n < len(GENRES) else ""
    except Exception:  # noqa: BLE001
        return ""


def _names(raw: str) -> List[str]:
    out: List[str] = []
    for part in _SPLIT.split(raw or ""):
        part = part.strip()
        while part:
            m = _NUMBER.match(part)
            if not m:
                break
            name = _id3v1(int(m.group(1)))
            if name:
                out.append(name)
            part = m.group(2).strip()
        if part.isdigit():
            part = _id3v1(int(part))
        if part and part.lower() not in ("unknown", "other", "genre", "none"):
            out.append(part)
    return out


def tidy(values: List[str]) -> List[str]:
    """Names, each once (case aside), in their first spelling."""
    seen, out = set(), []
    for v in values:
        for name in _names(str(v)):
            key = name.casefold()
            if key not in seen:
                seen.add(key)
                out.append(name)
    return out


def genres_of(audio: Any) -> List[str]:
    """The genres in a mutagen file's tags ([] when none)."""
    tags = getattr(audio, "tags", None)
    if not tags:
        return []
    found: List[str] = []
    for key in _KEYS:
        try:
            value = tags.get(key)
        except Exception:  # noqa: BLE001
            continue
        if value is None:
            continue
        # ID3 TCON resolves its own numbers ("(17)" → Rock).
        resolved = getattr(value, "genres", None)
        if isinstance(resolved, list) and resolved:
            found.extend(str(g) for g in resolved)
            continue
        text = getattr(value, "text", None)
        if isinstance(text, list):
            value = text
        if not isinstance(value, list):
            value = [value]
        for v in value:
            if isinstance(v, int):              # MP4 "gnre": an ID3v1 number + 1
                v = _id3v1(v - 1)
            found.append(str(v))
    return tidy(found)


def genres_of_file(path: str) -> List[str]:
    try:
        import mutagen  # type: ignore
        audio = mutagen.File(path)
    except Exception:  # noqa: BLE001
        return []
    return genres_of(audio) if audio is not None else []


def fill_missing(db_path: str, limit: int = 2000) -> Dict[str, Any]:
    """Give music rows not read yet their genres (one file per album). At
    most `limit` files a pass; the next scan carries on."""
    read = filled = 0
    con = sqlite3.connect(db_path, timeout=30)
    try:
        con.row_factory = sqlite3.Row
        cols = {r[1] for r in con.execute("PRAGMA table_info(library_entries)")}
        if "genres" not in cols:
            return {"files_read": 0, "songs_with_genre": 0}
        rows = con.execute(
            "SELECT id, realpath, album, "
            "COALESCE(artist_override, album_artist, artist, derived_tag) AS a "
            "FROM library_entries WHERE category = 'music' AND genres IS NULL "
            "ORDER BY a, album, id").fetchall()
        done: Dict[tuple, str] = {}
        updates = []
        for r in rows:
            key = (r["a"], r["album"]) if r["album"] else None
            if key is not None and key in done:
                value = done[key]
            else:
                if read >= limit:
                    break
                value = json.dumps(genres_of_file(r["realpath"]))
                read += 1
                if key is not None:
                    done[key] = value
            updates.append((value, r["id"]))
            if value != "[]":
                filled += 1
        if updates:
            con.executemany("UPDATE library_entries SET genres = ? WHERE id = ?", updates)
            con.commit()
    finally:
        con.close()
    if filled:
        _log.info("music genres: %d song(s) given their genres (%d file(s) read)", filled, read)
    return {"files_read": read, "songs_with_genre": filled}


def genres(row_value: Any) -> List[str]:
    """A row's genres column as a list ([] when unread or none)."""
    if not row_value:
        return []
    try:
        v = json.loads(row_value)
    except (TypeError, ValueError):
        return []
    return [str(x) for x in v] if isinstance(v, list) else []
