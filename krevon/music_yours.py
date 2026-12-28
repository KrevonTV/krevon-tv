"""The Krevon mixes made for one person from what they played (2026-12-15).

"Your most played" (krevon/library_io.py) is the songs a person plays, the
most played first. These are picked by what they play and what they like:

  Heavy rotation   their favourites, a different forty each day: the songs
                   they like (krevon/music_liked.py) and the ones they
                   keep coming back to (2026-12-17)
  Back catalogue   songs they have not played, by the artists they play
                   or like
  Never aired      songs from anywhere in the library they have never played
  Because you      songs like an artist they play, by other artists; two
  played ...       artists a day (2026-12-17; the songs are Krevon radio's,
                   krevon/music_radio.py, asked for by krevon/library_io.py)

They go by the plays the server keeps (krevon/music_plays.py, 400 days), so
"not played" means not in that time. None holds an artist the person
never wants picked (krevon/music_never.py). Each is the same all day and
another tomorrow: the caller gives the day's `salt`, and a song's place
comes from the salt and the song alone, so a song played out of the mix
leaves it without the rest changing places. Each is left out when there is
too little to go by or too little to offer.
"""
from __future__ import annotations

import hashlib
import sqlite3
from typing import Dict, Iterable, List, Set

from krevon.db_util import connect_db

# The mixes, as the list of mixes names them.
HEAVY = ("heavy-rotation", "Heavy rotation", "The songs you like and keep coming back to")
BACK = ("back-catalogue", "Back catalogue", "More from the artists you play")
NEVER = ("never-aired", "Never aired", "Songs you haven't played")
# "Because you played <artist>": its id is made from the artist (because_id).
BECAUSE_DETAIL = "Songs like theirs, by other artists"

# Heavy rotation: the songs liked, and the ones played at least this often
# in the last HEAVY_DAYS; a few by any one artist in a day's forty.
HEAVY_DAYS = 90
HEAVY_MIN_PLAYS = 3
HEAVY_PER_ARTIST = 3
# Because you played: this many artists a day, of the ones Back catalogue
# goes by.
BECAUSE_ARTISTS = 2

# Back catalogue: the artists a person played at least this often in the
# last RECENT_DAYS, the most played first.
RECENT_DAYS = 90
ARTIST_MIN_PLAYS = 3
ARTISTS_MOST = 12
PER_ARTIST = 5
# Never aired: only once a person has played enough for "never" to mean
# something, and no more than two songs by one artist.
NEVER_MIN_PLAYS = 30
NEVER_PER_ARTIST = 2
# Either mix: how many songs, and the fewest worth showing.
SONGS = 40
SONGS_MIN = 12

_MUSIC = ("FROM library_entries le WHERE le.category = 'music' "
          "AND COALESCE(le.path, le.realpath) IS NOT NULL")
def _artist_col(cx) -> str:
    """The artist a song is filed under, as the Artists pages have it: the
    name set by hand, else its album's artist, else its own (of those, the
    columns this library has)."""
    cols = {r[1] for r in cx.execute("PRAGMA table_info(library_entries)")}
    parts = [f"NULLIF(le.{c}, '')" for c in ("artist_override", "album_artist", "artist") if c in cols]
    return "COALESCE(" + ", ".join(parts + ["le.derived_tag"]) + ")"


def _place(salt: str, song) -> str:
    """Where a song (or an artist) falls in the day's order."""
    return hashlib.sha1(f"{salt}|{song}".encode()).hexdigest()


def _played_ever(cx, user_id: str) -> Set[int]:
    return {int(r[0]) for r in cx.execute("SELECT DISTINCT entry_id FROM music_plays WHERE user_id = ?",
                                          (user_id or "",))}


def _played_artists(cx, user_id: str) -> List[str]:
    """The artists this person plays: at least ARTIST_MIN_PLAYS plays in the
    last RECENT_DAYS, the most played first, ARTISTS_MOST at most."""
    artist = _artist_col(cx)
    rows = cx.execute(
        f"""SELECT {artist} AS a, COUNT(*) AS n FROM music_plays p
              JOIN library_entries le ON le.id = p.entry_id
             WHERE p.user_id = ? AND p.played_at >= datetime('now', ?) AND le.category = 'music'
             GROUP BY a HAVING n >= ? ORDER BY n DESC, a LIMIT ?""",
        (user_id or "", f"-{RECENT_DAYS} days", ARTIST_MIN_PLAYS, ARTISTS_MOST)).fetchall()
    return [str(r[0]) for r in rows if r[0]]


def heavy_rotation(db_path: str, user_id: str, salt: str, never: Iterable[int] = (),
                   liked: Iterable[int] = ()) -> List[int]:
    """Song ids for Heavy rotation, in today's order: the songs this person
    likes and the ones they played at least HEAVY_MIN_PLAYS times in the
    last HEAVY_DAYS, forty of them a day, a few by any one artist and no
    artist twice running where that can be helped. Empty with too few."""
    skip = set(int(i) for i in never)
    try:
        with connect_db(db_path) as cx:
            pool = {int(r[0]) for r in cx.execute(
                """SELECT entry_id FROM music_plays WHERE user_id = ? AND played_at >= datetime('now', ?)
                    GROUP BY entry_id HAVING COUNT(*) >= ?""",
                (user_id or "", f"-{HEAVY_DAYS} days", HEAVY_MIN_PLAYS))}
            pool |= {int(i) for i in liked}
            pool -= skip
            if len(pool) < SONGS_MIN:
                return []
            artist = _artist_col(cx)
            ids = sorted(pool)
            rows: List = []
            for at in range(0, len(ids), 500):
                part = ids[at:at + 500]
                rows += cx.execute(f"SELECT le.id, {artist} {_MUSIC} AND le.id IN ({','.join('?' * len(part))})",
                                   part).fetchall()
    except sqlite3.Error:
        return []
    picked: List[tuple] = []
    per: Dict[str, int] = {}
    for i, a in sorted(((int(i), str(a or "")) for i, a in rows), key=lambda p: _place(salt, p[0])):
        if per.get(a, 0) >= HEAVY_PER_ARTIST:
            continue
        per[a] = per.get(a, 0) + 1
        picked.append((i, a))
        if len(picked) >= SONGS:
            break
    if len(picked) < SONGS_MIN:
        return []
    return [i for i, _a in _no_artist_twice(picked)]


def _can_follow(left: Dict[str, int], last) -> bool:
    """Whether the songs left (how many by each artist) can be put in a
    row with no artist twice running, the first of them not by `last`."""
    n = sum(left.values())
    return all(c <= (n // 2 if a == last else (n + 1) // 2) for a, c in left.items())


def _no_artist_twice(picked: List[tuple]) -> List[tuple]:
    """(song, artist) pairs in their order, moved as little as keeps an
    artist from playing twice running. Each time it is the first song
    left that is not by the artist just heard AND leaves a rest that can
    still be spread: taking the first one alone left an artist's last
    two songs side by side at the end on the days the order fell that
    way (a test of sixteen songs by six artists failed on one such
    day). When no order can do it (one artist has more than half), the
    first song by someone else, as far as they last."""
    left: Dict[str, int] = {}
    for _i, a in picked:
        left[a] = left.get(a, 0) + 1
    rest = list(picked)
    out: List[tuple] = []
    last = None
    while rest:
        at = None
        tried: Set[str] = set()
        for n, (_i, a) in enumerate(rest):
            if a == last or a in tried:
                continue
            tried.add(a)
            after = dict(left)
            after[a] -= 1
            if _can_follow(after, a):
                at = n
                break
        if at is None:
            at = next((n for n, p in enumerate(rest) if p[1] != last), 0)
        i, last = rest.pop(at)
        left[last] -= 1
        out.append((i, last))
    return out


def because_id(artist: str) -> str:
    """The id of "Because you played <artist>" in the list of mixes."""
    folded = " ".join(str(artist or "").split()).casefold()
    return "because-" + hashlib.sha1(folded.encode()).hexdigest()[:10]


def because_artists(db_path: str, user_id: str, salt: str) -> List[str]:
    """The artists today's "Because you played" mixes are for: BECAUSE_ARTISTS
    of the ones this person plays, others tomorrow."""
    try:
        with connect_db(db_path) as cx:
            names = _played_artists(cx, user_id)
    except sqlite3.Error:
        return []
    return sorted(names, key=lambda a: _place(salt, "because:" + a))[:BECAUSE_ARTISTS]


def back_catalogue(db_path: str, user_id: str, salt: str, never: Iterable[int] = (),
                   liked_artists: Iterable[str] = ()) -> List[int]:
    """Song ids for Back catalogue, in today's order: the artists this
    person plays, and the ones they like (`liked_artists`, as the library
    names them), taking turns, each with songs of theirs the person has
    not played. Empty when there is not enough of either."""
    skip = set(int(i) for i in never)
    try:
        with connect_db(db_path) as cx:
            artist = _artist_col(cx)
            names = _played_artists(cx, user_id)
            for a in liked_artists:
                if a and a not in names and len(names) < ARTISTS_MOST + 6:
                    names.append(str(a))
            if not names:
                return []
            played = _played_ever(cx, user_id)
            by_artist: Dict[str, List[int]] = {}
            marks = ",".join("?" * len(names))
            for a, i in cx.execute(f"SELECT {artist} AS a, le.id {_MUSIC} AND {artist} IN ({marks}) ORDER BY le.id",
                                   names):
                i = int(i)
                if i not in played and i not in skip:
                    by_artist.setdefault(str(a), []).append(i)
    except sqlite3.Error:
        return []
    out: List[int] = []
    picks = []
    # The artists in the day's order too (not by how much each was played:
    # one more play would move an artist up and re-deal the whole mix).
    for a in sorted(names, key=lambda a: _place(salt, "artist:" + a)):
        songs = sorted(by_artist.get(a) or [], key=lambda i: _place(salt, i))
        picks.append(songs[:PER_ARTIST])
    # Taking turns, so the mix is not one artist's songs in a block.
    for turn in range(PER_ARTIST):
        for songs in picks:
            if turn < len(songs) and len(out) < SONGS:
                out.append(songs[turn])
    return out if len(out) >= SONGS_MIN else []


def never_aired(db_path: str, user_id: str, salt: str, never: Iterable[int] = ()) -> List[int]:
    """Song ids for Never aired, in today's order: songs this person has
    not played, from the whole library, a couple by any one artist. Empty
    until they have played enough for it to mean something."""
    skip = set(int(i) for i in never)
    try:
        with connect_db(db_path) as cx:
            plays = int(cx.execute("SELECT COUNT(*) FROM music_plays WHERE user_id = ?",
                                   (user_id or "",)).fetchone()[0])
            if plays < NEVER_MIN_PLAYS:
                return []
            artist = _artist_col(cx)
            played = _played_ever(cx, user_id)
            rows = [(int(i), str(a or "")) for i, a in cx.execute(f"SELECT le.id, {artist} {_MUSIC} ORDER BY le.id")]
    except sqlite3.Error:
        return []
    left = sorted(((i, a) for i, a in rows if i not in played and i not in skip),
                  key=lambda p: _place(salt, p[0]))
    out: List[int] = []
    per: Dict[str, int] = {}
    for i, a in left:
        if per.get(a, 0) >= NEVER_PER_ARTIST:
            continue
        per[a] = per.get(a, 0) + 1
        out.append(i)
        if len(out) >= SONGS:
            break
    return out if len(out) >= SONGS_MIN else []
