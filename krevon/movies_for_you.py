"""Movies, for each person (2026-12-12): the pick across the top of the
Movies hub and "Because you watched …" rows, as TV Shows has
(krevon/tv_for_you.py), in both of channel 3's looks (the Movies hub, and
the rental channel with PPV on).

A person's history is what they watched, kept over time:

* their saved spots (watch_progress): a movie finished, or one stopped
  partway;
* the spots they cleared (continue_cleared): a movie taken off Continue
  watching is reset to play from its start, and still counts as watched.

A movie seeds a row when it was finished, or watched for ten minutes or a
fifth of its length (opening one for a few seconds is not watching it).
Recommendations are by genre, as the shows': the movies sharing the most
genres with one watched lately, the nearest in year first, that the person
has not started. Made once a day for each person (the day turns at 03:00,
as the Krevon mixes').
"""
from __future__ import annotations

import logging
import os
import random
import sqlite3
import threading
from typing import Any, Dict, List, Optional, Set, Tuple

_log = logging.getLogger("Krevon.movies_for_you")

_LOCK = threading.Lock()
_CACHE: Dict[str, Tuple[Any, Any]] = {}

# Watched enough to say "you watched it": this long, or this much of it.
WATCHED_SECONDS = 600.0
WATCHED_PART = 0.2
# A saved spot under this is no spot (the players' rule): opened, not started.
STARTED_SECONDS = 10.0
ROWS = 2
ROW_LENGTH = 15


def watched(position: float, duration: Optional[float], completed: bool) -> bool:
    if completed:
        return True
    position = float(position or 0)
    if position >= WATCHED_SECONDS:
        return True
    return bool(duration) and position >= float(duration) * WATCHED_PART


def history(conn, user_id: str) -> Tuple[List[str], Set[str]]:
    """(movies watched, most recent first; every movie started) for a
    person, as entry uuids."""
    seen: Dict[str, str] = {}          # uuid -> when, for the watched ones
    started: Set[str] = set()
    try:
        rows = conn.execute(
            """SELECT wp.entry_uuid, wp.position_seconds, COALESCE(wp.duration_seconds, le.duration),
                      wp.completed_at, wp.updated_at
                 FROM watch_progress wp JOIN library_entries le ON le.uuid = wp.entry_uuid
                WHERE wp.user_id = ? AND le.category = 'movies'""", (user_id,)).fetchall()
    except sqlite3.OperationalError:
        rows = []
    for uuid, pos, dur, done, at in rows:
        if done or float(pos or 0) > STARTED_SECONDS:
            started.add(uuid)
        if watched(pos, dur, bool(done)):
            seen[uuid] = str(at or "")
    try:
        cleared = conn.execute(
            """SELECT cc.entry_uuid, cc.position_seconds, le.duration, cc.cleared_at
                 FROM continue_cleared cc JOIN library_entries le ON le.uuid = cc.entry_uuid
                WHERE cc.user_id = ? AND le.category = 'movies'""", (user_id,)).fetchall()
    except sqlite3.OperationalError:
        cleared = []                    # no table yet: nothing was cleared
    for uuid, pos, dur, at in cleared:
        if watched(pos, dur, False) and str(at or "") > seen.get(uuid, ""):
            seen[uuid] = str(at or "")
    return [u for u, _ in sorted(seen.items(), key=lambda kv: kv[1], reverse=True)], started


def _year(movie: Dict[str, Any]) -> int:
    try:
        return int(str(movie.get("year") or "")[:4])
    except ValueError:
        return 0


def make(movies: List[Dict[str, Any]], seen: List[str], started: Set[str], my_list: List[str],
         day: str, user_id: str) -> Dict[str, Any]:
    """The hero and rows from the channel's movies ({uuid, title, genres,
    year, backdrop}), the person's history and their list."""
    rnd = random.Random(f"{day}|{user_id}|movies-for-you")
    by = {m["uuid"]: m for m in movies if m.get("uuid")}
    genres = {u: set(m.get("genres") or []) for u, m in by.items()}
    rows: List[Dict[str, Any]] = []
    used: Set[str] = set()
    for seed in seen:
        if len(rows) >= ROWS:
            break
        g = genres.get(seed)
        if not g:
            continue
        year = _year(by[seed])
        scored = []
        for u in by:
            if u == seed or u in started or not (genres[u] & g):
                continue
            gap = abs(year - _year(by[u])) if year and _year(by[u]) else 99
            scored.append((-len(g & genres[u]), gap, rnd.random(), u))
        scored.sort()
        ranked = [u for *_x, u in scored]
        picks = ([u for u in ranked if u not in used] + [u for u in ranked if u in used])[:ROW_LENGTH]
        if len(picks) < 3:
            continue
        used.update(picks[:6])
        rows.append({"id": "because:" + seed, "title": "Because you watched " + (by[seed].get("title") or ""),
                     "because": seed, "movies": picks})

    def pickable(u):
        return u in by and by[u].get("backdrop")
    pools = [("On your list", [u for u in my_list if u not in started and pickable(u)]),
             (None, [u for r in rows for u in r["movies"][:6] if pickable(u)]),
             ("Picked for you today", [u for u in by if pickable(u) and u not in started])]
    hero = None
    for reason, pool in pools:
        if pool:
            u = rnd.choice(pool[:12])
            if reason is None:
                reason = next(r for r in rows if u in r["movies"])["title"]
            hero = {"entry_uuid": u, "reason": reason}
            break
    return {"day": day, "hero": hero, "rows": rows}


def channel_movies() -> List[Dict[str, Any]]:
    """The movies on channel 3 (those ticked for it on the Movies page)."""
    from krevon.library_io import LibraryIO
    from krevon.server.api.ppv import _parse_genres
    out = []
    for r in LibraryIO().list_entries(category="movies"):
        if not r.get("ppv_available") or not r.get("uuid"):
            continue
        out.append({"uuid": r["uuid"], "title": r.get("title") or os.path.basename(r.get("realpath") or ""),
                    "genres": _parse_genres(r.get("genres")), "year": r.get("release_year"),
                    "backdrop": r.get("movie_backdrop_path")})
    return out


def for_you(user_id: str) -> Dict[str, Any]:
    """Today's hero and rows for a person (made once a day; see module)."""
    from krevon.library_io import LibraryIO, mix_day
    from krevon.db_util import connect_db
    io = LibraryIO()
    day = mix_day()
    with connect_db(io.db_path) as conn:
        seen, started = history(conn, user_id)
    mine = io.movie_my_list(user_id)
    sig = (io.db_path, day, user_id, tuple(seen[:5]), len(started), tuple(mine[:12]))
    with _LOCK:
        got = _CACHE.get(user_id)
    if got and got[0] == sig:
        return got[1]
    out = make(channel_movies(), seen, started, mine, day, user_id)
    with _LOCK:
        _CACHE[user_id] = (sig, out)
    return out
