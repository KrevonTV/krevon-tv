"""Krevon radio (2026-12-11): songs to keep the music going.

A queue that ended just stopped. Now a screen can ask for more like what
was playing: an artist, an album, a song, a playlist, a mix, or simply the
songs just heard. Made by rules from what the library knows of each song
(its genres' families, its year, its artist), so it needs nothing but the
library; nothing here reads who listened to what.

How a song is chosen: it shares genre families with the seed (most of the
weight), is from around the same years, may be by the same artist (a few,
never two in a row), and has not just been played. A little chance on top,
so the same seed gives another radio next time.
"""
from __future__ import annotations

import json
import math
import random
import sqlite3
from collections import Counter
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from krevon import music_mix_families

_ARTIST = "COALESCE(artist_override, album_artist, artist, derived_tag)"
_CACHE: Dict[str, Tuple[Any, List[Dict[str, Any]]]] = {}

# How much likelier a song is for being liked (krevon/music_liked.py), on
# the scale of a song's score: sharing every genre family with the seed is
# worth 4, the chance in a pick up to 1.2. A liked song about wins a coin
# toss among songs that fit as well; it never brings in a song that does
# not fit the seed.
LIKED_SONG = 0.9
LIKED_ARTIST = 0.5
LIKED_ALBUM = 0.5


def _fold(text: Any) -> str:
    from krevon.library_io import _fold as fold
    return fold(text)


def _tags(genres: Any) -> List[str]:
    """A song's genre families (a genre no family takes counts as itself)."""
    try:
        names = json.loads(genres) if isinstance(genres, str) else (genres or [])
    except ValueError:
        names = []
    out: List[str] = []
    for g in names if isinstance(names, list) else []:
        g = str(g or "").strip()
        if not g:
            continue
        fams = music_mix_families.families_of(g)
        out.extend(fams or [g.lower()])
    return sorted(set(out))


def _year(value: Any) -> Optional[int]:
    text = str(value or "")[:4]
    return int(text) if text.isdigit() and 1900 <= int(text) <= 2100 else None


def _songs(cx: sqlite3.Connection) -> List[Dict[str, Any]]:
    """Every song with what radio goes by, kept while the library is the same."""
    sig = tuple(cx.execute("""SELECT COUNT(*), MAX(id), TOTAL(LENGTH(genres)), TOTAL(LENGTH(release_year)),
                                     TOTAL(LENGTH(COALESCE(path, realpath)))
                                FROM library_entries WHERE category = 'music'""").fetchone())
    key = str(cx.execute("PRAGMA database_list").fetchone()[2])
    cached = _CACHE.get(key)
    if cached and cached[0] == sig:
        return cached[1]
    rows = cx.execute(f"""SELECT id, {_ARTIST} AS a, COALESCE(album_override, album, '') AS al,
                                 genres, release_year
                            FROM library_entries
                           WHERE category = 'music' AND COALESCE(path, realpath) IS NOT NULL""").fetchall()
    songs = [{"id": int(r[0]), "artist": (r[1] or "").strip(), "album": r[2] or "",
              "tags": _tags(r[3]), "year": _year(r[4])} for r in rows]
    _CACHE[key] = (sig, songs)
    return songs


def _seed(cx: sqlite3.Connection, songs: List[Dict[str, Any]], kind: str, ref: str,
          seed_ids: Sequence[int]) -> Tuple[List[Dict[str, Any]], str]:
    """The songs the radio is like, and its name."""
    by_id = {s["id"]: s for s in songs}
    kind, ref = (kind or "").strip().lower(), (ref or "").strip()
    picked: List[Dict[str, Any]] = []
    name = "More like this"
    if kind == "artist" and ref:
        picked = [s for s in songs if s["artist"].lower() == ref.lower()]
        name = f"{picked[0]['artist'] if picked else ref} radio"
    elif kind == "album" and ref:
        artist, _, album = ref.partition("\x1f")
        picked = [s for s in songs if s["album"].lower() == album.lower()
                  and (not artist or s["artist"].lower() == artist.lower())]
        if not picked:
            picked = [s for s in songs if s["album"].lower() == album.lower()]
        name = f"{album} radio"
    elif kind == "song" and ref.isdigit():
        picked = [by_id[int(ref)]] if int(ref) in by_id else []
        row = cx.execute("SELECT COALESCE(track_title_override, track_title, title) FROM library_entries "
                         "WHERE id = ?", (int(ref),)).fetchone()
        name = f"{row[0]} radio" if row and row[0] else name
    elif kind == "playlist" and ref.isdigit():
        ids = [int(r[0]) for r in cx.execute(
            "SELECT entry_id FROM music_playlist_tracks WHERE playlist_id = ?", (int(ref),))]
        picked = [by_id[i] for i in ids if i in by_id]
        row = cx.execute("SELECT name FROM music_playlists WHERE id = ?", (int(ref),)).fetchone()
        name = f"{row[0]} radio" if row and row[0] else name
    # The songs just heard: the seed when nothing else is, and part of it
    # otherwise (a mix or a mixed queue is what was playing, not its name).
    heard = [by_id[i] for i in seed_ids if i in by_id]
    if not picked:
        picked = heard
        if heard:
            top = Counter(s["artist"] for s in heard if s["artist"]).most_common(1)
            if top and top[0][1] >= max(2, len(heard) * 2 // 3):
                name = f"{top[0][0]} radio"
    return picked, name


def radio(db_path: str, kind: str = "", ref: str = "", seed_ids: Iterable[int] = (),
          exclude_ids: Iterable[int] = (), limit: int = 25,
          rng: Optional[random.Random] = None, user_id: Optional[str] = None) -> Dict[str, Any]:
    """{name, tracks}: up to `limit` songs like the seed, none of `exclude_ids`
    (what was just played), in the shape of a mix's tracks. No seed the
    library knows: any songs (the music still goes on)."""
    from krevon.library_io import LibraryIO, connect_db
    rng = rng or random.Random()
    limit = max(1, min(100, int(limit)))
    seed_list = [int(i) for i in seed_ids][:200]
    exclude_list = [int(i) for i in exclude_ids]
    # The person's plays (krevon/music_plays.py), when the screen says who:
    # what they heard in the last three hours is left out with what the
    # screen names, and a song they play often is a little likelier.
    played: Dict[int, int] = {}
    if user_id is not None:
        from krevon import music_plays
        try:
            lately = music_plays.heard(db_path, user_id, hours=3)
            exclude_list = [i for i in lately if i not in set(exclude_list)] + exclude_list
            played = music_plays.counts(db_path, user_id, days=90)
        except sqlite3.Error:
            played = {}
    exclude = set(exclude_list)
    # The artists this person never wants picked (krevon/music_never.py):
    # left out whatever else runs short.
    never: set = set()
    # What they like (krevon/music_liked.py, 2026-12-17): a liked song, a
    # song by a liked artist or on a liked album is likelier, among the
    # songs that fit the seed. Nothing for nobody.
    taste: Dict[str, Any] = {"songs": set(), "artists": set(), "albums": set()}
    if user_id is not None:
        from krevon import music_liked, music_never
        never = music_never.song_ids(db_path, user_id)
        taste = music_liked.leanings(db_path, user_id)
    # The last few heard never come straight back; the rest of `exclude` may,
    # when the library has too little else (the music goes on).
    recent = set(exclude_list[-max(1, min(10, len(exclude_list) // 2)):]) if exclude_list else set()
    with connect_db(db_path) as cx:
        cx.row_factory = sqlite3.Row
        songs = _songs(cx)
        seed, name = _seed(cx, songs, kind, ref, seed_list)
        tags: Counter = Counter()
        for s in seed:
            for t in s["tags"]:
                tags[t] += 1
        total = float(sum(tags.values())) or 1.0
        weight = {t: n / total for t, n in tags.items()}
        years = sorted(s["year"] for s in seed if s["year"])
        mid = years[len(years) // 2] if years else None
        artists = {s["artist"].lower() for s in seed if s["artist"]}
        # What the local LLM said of the artists (krevon/music_styles.py),
        # when there is one: the artists that sound like the seed's, either
        # way round, and the seed's moods. Nothing without it.
        from krevon import music_styles
        styles = music_styles.load(db_path)
        alike: set = set()
        moods: Counter = Counter()
        for a in artists:
            st = styles.get(a) or {}
            alike.update(str(n).lower() for n in st.get("similar") or [])
            moods.update(st.get("moods") or [])
        for other, st in styles.items():
            if artists & {str(n).lower() for n in st.get("similar") or []}:
                alike.add(other)
        alike -= artists
        mood_total = float(sum(moods.values())) or 1.0

        scored: List[Tuple[float, bool, Dict[str, Any]]] = []
        spare = sum(1 for s in songs if s["id"] not in exclude)
        for s in songs:
            if s["id"] in never:
                continue
            again = s["id"] in exclude
            if again and (spare >= limit or s["id"] in recent):
                continue
            like = sum(weight.get(t, 0.0) for t in s["tags"]) / math.sqrt(len(s["tags"])) if s["tags"] else 0.0
            near = (1 - min(abs(s["year"] - mid), 25) / 25.0) if (mid and s["year"]) else 0.3
            own = 1.0 if s["artist"].lower() in artists else 0.0
            # Heard already: after everything that wasn't.
            liked = 0.15 * min(played.get(s["id"], 0), 4)
            a = s["artist"].lower()
            # Marked as liked: the song most, its artist or album less.
            if taste["songs"] or taste["artists"] or taste["albums"]:
                if s["id"] in taste["songs"]:
                    liked += LIKED_SONG
                elif _fold(s["artist"]) in taste["artists"]:
                    liked += LIKED_ARTIST
                elif (_fold(s["artist"]) + "\x1f" + _fold(s["album"])) in taste["albums"]:
                    liked += LIKED_ALBUM
            sounds = 2.0 if a in alike else 0.0
            if moods and a not in artists:
                theirs = (styles.get(a) or {}).get("moods") or []
                sounds += 1.0 * sum(moods[m] for m in theirs) / mood_total
            scored.append((4.0 * like + 1.5 * near + own + liked + sounds + rng.random() * 1.2
                           - (10.0 if again else 0.0),
                           like > 0 or own > 0 or a in alike, s))
        scored.sort(key=lambda p: p[0], reverse=True)

        # A few of each artist (more of the seed's own). Short of songs like
        # the seed, more of each artist before anything unlike it: a punk
        # radio in a library with five punk artists is those five, not jazz.
        per_artist = max(2, limit // 8)
        per_seed_artist = max(3, limit // 4)
        counts: Counter = Counter()
        chosen: List[Dict[str, Any]] = []
        taken: set = set()

        def take(alike: bool, times: Optional[int], own_times: Optional[int] = 1) -> None:
            for _, is_like, s in scored:
                if len(chosen) >= limit:
                    return
                if is_like != alike or s["id"] in taken:
                    continue
                a = s["artist"].lower()
                if a in artists:
                    if own_times is not None and counts[a] >= per_seed_artist * own_times:
                        continue
                elif times is not None and counts[a] >= per_artist * times:
                    continue
                counts[a] += 1
                taken.add(s["id"])
                chosen.append(s)

        # More of the other artists like the seed first; then a few of the
        # rest of the library; more of the seed's own artist only after that
        # (a radio of an artist isn't that artist's songs again).
        for times in (1, 2, 4, None):
            take(True, times)
        take(False, 1)
        take(True, None, None)
        take(False, None, None)
        # No artist twice in a row where that can be helped: each time the
        # artist with the most songs left, other than the one just played.
        groups: Dict[str, List[Dict[str, Any]]] = {}
        for s in chosen:
            groups.setdefault(s["artist"].lower(), []).append(s)
        ordered: List[Dict[str, Any]] = []
        last: Optional[str] = None
        while groups:
            others = [a for a in groups if a != last] or list(groups)
            pick = max(others, key=lambda a: len(groups[a]))
            ordered.append(groups[pick].pop(0))
            if not groups[pick]:
                del groups[pick]
            last = pick

        ids = [s["id"] for s in ordered]
        tracks: List[Dict[str, Any]] = []
        if ids:
            c = cx.cursor()
            c.execute(f"SELECT {LibraryIO._MIX_SONG_COLS} FROM library_entries le "
                      f"WHERE le.id IN ({','.join('?' * len(ids))})", ids)
            found = {int(r["entry_id"]): LibraryIO._mix_song(r) for r in c.fetchall()}
            c.close()
            tracks = [found[i] for i in ids if i in found]
    return {"name": name, "kind": (kind or "").strip().lower(), "ref": ref or "",
            "tracks": tracks, "track_count": len(tracks)}
