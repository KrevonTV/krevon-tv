"""The year an album came out, for music (2026-12-10).

Read from the song's own tags: the original release first (a remaster or a
reissue keeps the album's own year), then the release date, across ID3
(MP3), MP4 (M4A) and Vorbis comments (FLAC, Ogg). Kept in the library's
``release_year`` column, which movies already use, so albums can be shown
newest to oldest and with their year.

Songs added before this was read get it from ``fill_missing``: one file per
album is read (an album's songs share its year), and a song with no year in
its tags is marked "" so it isn't read again on every scan.
"""
from __future__ import annotations

import logging
import re
import sqlite3
from typing import Any, Dict, Optional

_log = logging.getLogger("Krevon.music_year")

# Original release first, then the release itself.
_KEYS = (
    "TDOR", "TORY",                                   # ID3 original release
    "originaldate", "ORIGINALDATE", "originalyear", "ORIGINALYEAR",
    "TDRC", "TYER", "TDRL",                           # ID3 recording / release
    "date", "DATE", "year", "YEAR",                   # Vorbis
    "\xa9day",                                        # MP4
)
_YEAR = re.compile(r"(?<!\d)(1[89]\d{2}|20\d{2})(?!\d)")


def year_of(audio: Any) -> Optional[str]:
    """The four-digit year in a mutagen file's tags, or None."""
    tags = getattr(audio, "tags", None)
    if not tags:
        return None
    for key in _KEYS:
        try:
            value = tags.get(key)
        except Exception:  # noqa: BLE001
            continue
        if value is None:
            continue
        if isinstance(value, list):
            value = value[0] if value else None
        text = getattr(value, "text", None)       # ID3 frames carry a text list
        if isinstance(text, list) and text:
            value = text[0]
        m = _YEAR.search(str(value or ""))
        if m:
            return m.group(1)
    return None


def year_of_file(path: str) -> Optional[str]:
    try:
        import mutagen  # type: ignore
        audio = mutagen.File(path)
    except Exception:  # noqa: BLE001
        return None
    return year_of(audio) if audio is not None else None


def fill_missing(db_path: str, limit: int = 2000) -> Dict[str, Any]:
    """Give music rows with no year one from their files (one file read
    per album). At most `limit` files a pass; the next scan carries on."""
    read = filled = 0
    con = sqlite3.connect(db_path, timeout=30)
    try:
        con.row_factory = sqlite3.Row
        rows = con.execute(
            "SELECT id, realpath, album, "
            "COALESCE(artist_override, album_artist, artist, derived_tag) AS a "
            "FROM library_entries WHERE category = 'music' AND release_year IS NULL "
            "ORDER BY a, album, id").fetchall()
        done: Dict[tuple, str] = {}
        updates = []
        for r in rows:
            key = (r["a"], r["album"]) if r["album"] else None
            if key is not None and key in done:
                year = done[key]
            else:
                if read >= limit:
                    break
                year = year_of_file(r["realpath"]) or ""
                read += 1
                if key is not None:
                    done[key] = year
            updates.append((year, r["id"]))
            if year:
                filled += 1
        if updates:
            con.executemany("UPDATE library_entries SET release_year = ? WHERE id = ?", updates)
            con.commit()
    finally:
        con.close()
    if filled:
        _log.info("music years: %d song(s) given their album's year (%d file(s) read)", filled, read)
    return {"files_read": read, "songs_with_year": filled}
