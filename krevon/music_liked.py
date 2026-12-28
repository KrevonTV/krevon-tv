"""What a person likes in the music library (schema 16, 2026-12-17).

A person marks a song they like (the + on a Now Playing screen, a song's
menu) and it is kept for them, the newest first: their Liked. It is a
thing of its own, not a playlist: it is not listed among their playlists,
renamed, shared or deleted, and a mark comes off the way it went on.

The table takes four kinds from the start, so a liked artist, album or
playlist is one more row and no new shape: `kind` is song, artist, album
or playlist, and `ref` is what it is known by (a song's library id; an
artist's name without case or accents; an album as artist and album the
same way, a unit separator between; a playlist's id), with `title` as it
was said. Each kind is listed back as the library has it now (an artist
with their picture and how many albums, an album with its cover and year,
a playlist with its songs' count), for a Liked page that sorts by kind.
"""
from __future__ import annotations

import sqlite3
from typing import Any, Dict, Iterable, List, Optional, Tuple

from krevon.library_io import LibraryIO, _fold, _gain, connect_db

# The artist a song is filed under, as the library's lists have it.
_KEY = LibraryIO._RECENT_KEY

KINDS = ("song", "artist", "album", "playlist")
_SEP = "\x1f"


def _words(value, what: str) -> str:
    said = " ".join(str(value or "").split())[:200]
    if not said:
        raise ValueError(what)
    return said


def _ref(cx, kind: str, about: Dict[str, Any], on: bool) -> Tuple[str, str]:
    """(ref, title) of what is being marked; ValueError when it is not
    something the library has (checked for a mark going on; one coming off
    only has to be well formed, so a mark outlives nothing)."""
    if kind == "song":
        try:
            eid = int(about.get("entry_id"))
        except (TypeError, ValueError):
            raise ValueError("a song's id") from None
        if on and cx.execute("SELECT 1 FROM library_entries WHERE id = ? AND category = 'music'",
                             (eid,)).fetchone() is None:
            raise ValueError("no such song")
        return str(eid), ""
    if kind == "artist":
        name = _words(about.get("artist"), "an artist's name")
        if on:
            name = _artists(cx).get(_fold(name), {}).get("artist") or ""
            if not name:
                raise ValueError("no such artist")
        return _fold(name), name
    if kind == "album":
        # The album as the library files it (its own name there, which a
        # rename for show does not change), under its artist.
        album = _words(about.get("album"), "an album's name")
        artist = " ".join(str(about.get("artist") or "").split())[:200]
        ref = _fold(artist) + _SEP + _fold(album)
        if on:
            has = _albums(cx).get(ref)
            if has is None:
                raise ValueError("no such album")
            artist, album = has["artist"], has["album_raw"]
        return ref, artist + _SEP + album
    if kind == "playlist":
        try:
            pid = int(about.get("playlist_id"))
        except (TypeError, ValueError):
            raise ValueError("a playlist's id") from None
        row = cx.execute("SELECT name FROM music_playlists WHERE id = ?", (pid,)).fetchone()
        if on and row is None:
            raise ValueError("no such playlist")
        return str(pid), str(row[0]) if row else ""
    raise ValueError("kind: song, artist, album or playlist")


def mark(db_path: str, user_id: str, kind: str = "song", on: bool = True, **about) -> Dict[str, Any]:
    """This person likes this (on) or no longer does. A thing liked twice
    stays where it was; a mark taken off something not liked changes
    nothing. {on, kind, counts}."""
    kind = str(kind or "song").strip().lower()
    with connect_db(db_path) as cx:
        ref, title = _ref(cx, kind, about, on)
        if on:
            cx.execute("INSERT OR IGNORE INTO music_liked (user_id, kind, ref, title) VALUES (?, ?, ?, ?)",
                       (user_id or "", kind, ref, title))
        else:
            cx.execute("DELETE FROM music_liked WHERE user_id = ? AND kind = ? AND ref = ?",
                       (user_id or "", kind, ref))
        cx.commit()
        return {"on": bool(on), "kind": kind, "counts": _counts(cx, user_id)}


def _artists(cx) -> Dict[str, Dict[str, Any]]:
    """The library's artists by name without case or accents, as its
    Artists list has them."""
    out: Dict[str, Dict[str, Any]] = {}
    for name, tracks, albums, poster in cx.execute(
            f"""SELECT MAX({_KEY}), COUNT(*), COUNT(DISTINCT COALESCE(album, '')),
                       COALESCE(MAX(poster_override_url), MAX(image_url))
                  FROM library_entries WHERE category = 'music' GROUP BY {_KEY}"""):
        if name:
            out.setdefault(_fold(name), {"artist": name, "track_count": int(tracks),
                                         "album_count": int(albums), "poster_url": poster})
    return out


def _albums(cx) -> Dict[str, Dict[str, Any]]:
    """The library's albums by artist and album without case or accents,
    as its Albums list has them."""
    out: Dict[str, Dict[str, Any]] = {}
    for artist, raw, shown, tracks, poster, year in cx.execute(
            f"""SELECT MAX({_KEY}), album, COALESCE(MAX(album_override), album), COUNT(*), MAX(image_url),
                       MIN(NULLIF(SUBSTR(release_year, 1, 4), ''))
                  FROM library_entries
                 WHERE category = 'music' AND album IS NOT NULL AND album <> ''
                 GROUP BY {_KEY}, album"""):
        out.setdefault(_fold(artist or "") + _SEP + _fold(raw),
                       {"artist": artist or "", "album": shown, "album_raw": raw,
                        "track_count": int(tracks), "poster_url": poster, "year": year})
    return out


def _counts(cx, user_id: str) -> Dict[str, int]:
    """How many of each kind this person has marked (songs: the ones the
    library still has)."""
    got = {k: 0 for k in KINDS}
    for kind, n in cx.execute("SELECT kind, COUNT(*) FROM music_liked WHERE user_id = ? AND kind != 'song' "
                              "GROUP BY kind", (user_id or "",)):
        if kind in got:
            got[kind] = int(n)
    got["song"] = int(cx.execute(
        "SELECT COUNT(*) FROM music_liked l JOIN library_entries le ON le.id = CAST(l.ref AS INTEGER) "
        "WHERE l.user_id = ? AND l.kind = 'song' AND le.category = 'music'", (user_id or "",)).fetchone()[0])
    return got


def song_ids(db_path: str, user_id: str) -> List[int]:
    """The songs this person likes (library ids), the newest first."""
    try:
        with connect_db(db_path) as cx:
            return [int(r[0]) for r in cx.execute(
                "SELECT le.id FROM music_liked l JOIN library_entries le ON le.id = CAST(l.ref AS INTEGER) "
                "WHERE l.user_id = ? AND l.kind = 'song' AND le.category = 'music' ORDER BY l.rowid DESC",
                (user_id or "",))]
    except sqlite3.OperationalError:
        return []


def leanings(db_path: str, user_id: str) -> Dict[str, Any]:
    """What this person's Liked says of their taste, for what Krevon picks
    (radio, the mixes): {songs: library ids, artists: names without case
    or accents, albums: artist and album the same way, artist_names: the
    liked artists as the library names them}. Empty sets for nobody, or a
    database from before Liked."""
    out: Dict[str, Any] = {"songs": set(), "artists": set(), "albums": set(), "artist_names": []}
    try:
        with connect_db(db_path) as cx:
            for kind, ref, title in cx.execute(
                    "SELECT kind, ref, title FROM music_liked WHERE user_id = ? ORDER BY rowid DESC", (user_id or "",)):
                if kind == "song" and str(ref).isdigit():
                    out["songs"].add(int(ref))
                elif kind == "artist":
                    out["artists"].add(str(ref))
                    if title:
                        out["artist_names"].append(str(title))
                elif kind == "album":
                    out["albums"].add(str(ref))
    except sqlite3.Error:
        pass
    return out


def album_ref(artist: Any, album: Any) -> str:
    """An album as Liked knows it (leanings()["albums"])."""
    return _fold(artist or "") + _SEP + _fold(album or "")


def artist_ref(artist: Any) -> str:
    """An artist as Liked knows them (leanings()["artists"])."""
    return _fold(artist or "")


def total(db_path: str, user_id: str) -> int:
    """How many things this person has marked (0 for nobody, or a database
    from before Liked): what tells the mixes made for them to be made again."""
    try:
        with connect_db(db_path) as cx:
            row = cx.execute("SELECT COUNT(*), COALESCE(MAX(rowid), 0) FROM music_liked WHERE user_id = ?",
                             (user_id or "",)).fetchone()
            return int(row[0]) * 1000003 + int(row[1])
    except sqlite3.Error:
        return 0


def liked(db_path: str, user_id: str, playlists: Optional[Iterable[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Everything this person likes, the newest first within each kind:
    {counts, ids, songs, artists, albums, playlists}, each as the library
    has it now (what it lost is left out, and not counted). `songs` are as
    a playlist's tracks are (what a screen plays), each with liked_at;
    `ids` their library ids. `artists` and `albums` are as the library's
    own lists give them (artist, album_count, poster_url; artist, album,
    album_raw, year, poster_url). `playlists`: the liked ones among the
    playlists given (the ones this person may see, as their list of
    playlists has them); none given, none listed."""
    with connect_db(db_path) as cx:
        cx.row_factory = sqlite3.Row
        songs = []
        for r in cx.execute("""
                SELECT le.id, le.uuid, le.realpath, le.path, le.track_number,
                       COALESCE(le.track_title_override, le.track_title, le.title) AS track_title,
                       le.artist, le.derived_tag, le.album, le.album_override, le.duration,
                       le.image_url, le.loudness_lufs, l.added_at
                  FROM music_liked l
                  JOIN library_entries le ON le.id = CAST(l.ref AS INTEGER)
                 WHERE l.user_id = ? AND l.kind = 'song' AND le.category = 'music'
                 ORDER BY l.rowid DESC""", (user_id or "",)):
            songs.append({
                "entry_id": r["id"], "uuid": r["uuid"], "realpath": r["realpath"], "path": r["path"],
                "track_number": r["track_number"], "track_title": r["track_title"] or "Untitled",
                "artist": r["artist"] or r["derived_tag"], "album": r["album_override"] or r["album"],
                "duration": r["duration"], "art": r["image_url"], "gain": _gain(r["loudness_lufs"]),
                "liked_at": r["added_at"],
            })
        marks = [(r["kind"], r["ref"], r["added_at"]) for r in cx.execute(
            "SELECT kind, ref, added_at FROM music_liked WHERE user_id = ? AND kind != 'song' ORDER BY rowid DESC",
            (user_id or "",))]
        cx.row_factory = None
        got: Dict[str, List[Dict[str, Any]]] = {"artist": [], "album": [], "playlist": []}
        if marks:
            by_kind = {
                "artist": _artists(cx) if any(k == "artist" for k, _, _ in marks) else {},
                "album": _albums(cx) if any(k == "album" for k, _, _ in marks) else {},
                "playlist": {str(p.get("id")): {"id": p.get("id"), "name": p.get("name"),
                                                "track_count": p.get("track_count"), "poster_url": p.get("poster_url")}
                             for p in (playlists or [])},
            }
            for kind, ref, at in marks:
                has = by_kind.get(kind, {}).get(ref)
                if has is not None:
                    got[kind].append(dict(has, liked_at=at))
    return {"counts": {"song": len(songs), "artist": len(got["artist"]), "album": len(got["album"]),
                       "playlist": len(got["playlist"])},
            "ids": [s["entry_id"] for s in songs], "songs": songs,
            "artists": got["artist"], "albums": got["album"], "playlists": got["playlist"]}
