"""The album's artist: what the music library groups artists and albums by
(2026-12-09).

The library grouped by each song's own artist, so a song credited to more
people than its album ("Buffy the Vampire Slayer Cast, Kai Cole, Joss
Whedon" on the cast album) made an artist of its own with a one-song
album, beside the real one. Music apps group by the album's artist:

  * album_artist_tag: the file's album-artist tag (ID3 TPE2, MP4 aART,
    Vorbis ALBUMARTIST / "ALBUM ARTIST"), "" when it has none. The scanner
    reads it with the other tags; files already in the library are read
    once here, a batch at a time (refresh's backfill).
  * album_artist: the album's artist, the same for every song of an album
    (the songs of one album name in one folder): its tag when a song has
    one, else the artist of at least half its songs, else "Various
    Artists" (a compilation). Songs without an album keep their own.

The library's artist key is ARTIST_KEY: a pinned artist (artist_override,
from the portal) first, then the album's artist, the song's, the folder's.
Each song still shows its own artist.
"""
from __future__ import annotations

import logging
import os
import time
from collections import Counter
from typing import Any, Dict, Optional

_log = logging.getLogger("Krevon.music_album_artist")

ARTIST_KEY = "COALESCE(artist_override, album_artist, artist, derived_tag)"
VARIOUS = "Various Artists"
_TAG_KEYS = ("TPE2", "aART", "albumartist", "ALBUMARTIST", "album artist", "ALBUM ARTIST",
             "album_artist", "ALBUM_ARTIST")


def read_tag(path: str) -> str:
    """The file's album-artist tag, "" when it has none or can't be read."""
    try:
        import mutagen  # type: ignore
        audio = mutagen.File(path)
    except Exception:  # noqa: BLE001
        return ""
    return tag_of(audio)


def tag_of(audio) -> str:
    tags = getattr(audio, "tags", None) or {}
    for k in _TAG_KEYS:
        try:
            v = tags.get(k)
        except Exception:  # noqa: BLE001
            v = None
        if v is None:
            continue
        if isinstance(v, list) and v:
            v = v[0]
        s = str(v).strip()
        if s:
            return s
    return ""


def album_artist_for(songs) -> Optional[str]:
    """The album's artist from its songs [(tag, artist)]."""
    tags = Counter(t for t, _a in songs if t)
    if tags:
        return tags.most_common(1)[0][0]
    artists = Counter(a for _t, a in songs if a)
    if not artists:
        return None
    artist, n = artists.most_common(1)[0]
    if len(artists) == 1 or n * 2 >= len(songs):
        return artist
    return VARIOUS


def refresh(db_path: Optional[str] = None, *, budget_seconds: float = 120.0) -> Dict[str, Any]:
    """Read the tags of songs not read yet (as many as fit the budget),
    then set every album's artist. Returns counts."""
    from krevon.db_util import connect_db
    if db_path is None:
        from krevon.station_manager import StationManager
        db_path = StationManager().server_conf["db_path"]
    read = changed = 0
    deadline = time.monotonic() + budget_seconds
    with connect_db(db_path) as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(library_entries)")}
        if "album_artist" not in cols or "album_artist_tag" not in cols:
            return {"read": 0, "changed": 0}
        todo = conn.execute(
            "SELECT id, realpath FROM library_entries WHERE category = 'music' "
            "AND album_artist_tag IS NULL").fetchall()
    # Read in batches, each written in one short transaction, with a
    # breath between: the first pass on a big library read every song,
    # and writing each on its own (with the disk busy reading) slowed
    # what was playing (2026-12-09).
    batch = []

    def _write(rows):
        with connect_db(db_path) as conn:
            conn.executemany("UPDATE library_entries SET album_artist_tag = ? WHERE id = ?", rows)
            conn.commit()

    for row_id, realpath in todo:
        if time.monotonic() > deadline:
            break
        tag = read_tag(realpath) if realpath and os.path.isfile(realpath) else ""
        batch.append((tag, row_id))
        read += 1
        if len(batch) >= 100:
            _write(batch)
            batch = []
            time.sleep(0.5)
    if batch:
        _write(batch)
    with connect_db(db_path) as conn:
        rows = conn.execute(
            "SELECT id, realpath, album, album_artist_tag, artist, derived_tag, album_artist "
            "FROM library_entries WHERE category = 'music'").fetchall()
        groups: Dict[tuple, list] = {}
        for row_id, realpath, album, tag, artist, tag_dir, current in rows:
            album = (album or "").strip()
            if not album:
                if current is not None:
                    conn.execute("UPDATE library_entries SET album_artist = NULL WHERE id = ?", (row_id,))
                    changed += 1
                continue
            key = (os.path.dirname(realpath or ""), album.lower())
            groups.setdefault(key, []).append((row_id, tag or "", artist or tag_dir or "", current))
        for songs in groups.values():
            want = album_artist_for([(t, a) for _i, t, a, _c in songs])
            for row_id, _t, _a, current in songs:
                if current != want:
                    conn.execute("UPDATE library_entries SET album_artist = ? WHERE id = ?",
                                 (want, row_id))
                    changed += 1
        conn.commit()
    if read or changed:
        _log.info("album artists: %d tag(s) read, %d song(s) regrouped%s", read, changed,
                  f", {len(todo) - read} tag(s) still to read" if len(todo) > read else "")
    return {"read": read, "changed": changed, "left": max(0, len(todo) - read)}
