"""Artists a person never wants picked for them (schema 15, 2026-12-14).

Taking an artist out of a person's listening history (krevon/
music_plays.py) stops their plays of that artist from counting, but radio
could still pick the artist as one that sounds like something else they
play, and a mix of a decade or a kind of music still held their songs. A
person can now say "never pick this artist for me": Krevon radio, Keep
playing, the Krevon mixes and a mix asked for in words leave that artist's
songs out, for that person only.

It is about what Krevon picks. The artist's own page, their albums, a
playlist with their songs and a search for them play as before; so does a
mix asked for in words that names them.
"""
from __future__ import annotations

import sqlite3
from typing import Any, Dict, List, Set, Tuple

from krevon.library_io import LibraryIO, _fold, connect_db

# The artist a song is filed under, as the library's lists have it.
_KEY = LibraryIO._RECENT_KEY
_CACHE: Dict[Tuple[str, str], Tuple[Any, Set[int]]] = {}


def never(db_path: str, user_id: str, artist: str, on: bool = True) -> None:
    """This person never wants this artist picked for them (on), or may
    have them picked again (off). Accents and case don't matter."""
    name = " ".join(str(artist or "").split())[:200]
    if not name:
        raise ValueError("an artist's name")
    with connect_db(db_path) as cx:
        if on:
            cx.execute("""INSERT INTO music_never (user_id, fold, artist) VALUES (?, ?, ?)
                          ON CONFLICT(user_id, fold) DO UPDATE SET artist = excluded.artist""",
                       (user_id or "", _fold(name), name))
        else:
            cx.execute("DELETE FROM music_never WHERE user_id = ? AND fold = ?", (user_id or "", _fold(name)))
        cx.commit()


def artists(db_path: str, user_id: str) -> List[Dict[str, str]]:
    """The artists this person never wants picked, by name."""
    try:
        with connect_db(db_path) as cx:
            rows = cx.execute("SELECT artist, added_at FROM music_never WHERE user_id = ? ORDER BY fold",
                              (user_id or "",)).fetchall()
    except sqlite3.Error:
        return []
    return [{"artist": str(r[0]), "added_at": str(r[1] or "")} for r in rows]


def song_ids(db_path: str, user_id: str) -> Set[int]:
    """The songs of the artists this person never wants picked: those filed
    under the artist and those that name the artist themselves. Empty for
    most people, at the cost of one small query; otherwise kept while the
    list and the library are the same."""
    try:
        with connect_db(db_path) as cx:
            names = {str(r[0]) for r in cx.execute("SELECT fold FROM music_never WHERE user_id = ?",
                                                   (user_id or "",))}
            if not names:
                return set()
            sig = (tuple(sorted(names)),
                   tuple(cx.execute("SELECT COUNT(*), MAX(id) FROM library_entries WHERE category = 'music'").fetchone()))
            cached = _CACHE.get((db_path, user_id or ""))
            if cached and cached[0] == sig:
                return cached[1]
            ids = {int(r[0]) for r in cx.execute(
                f"SELECT id, {_KEY}, artist FROM library_entries WHERE category = 'music'")
                if _fold(r[1]) in names or _fold(r[2]) in names}
    except sqlite3.Error:
        return set()
    _CACHE[(db_path, user_id or "")] = (sig, ids)
    return ids
