"""TV Shows, for each person (2026-12-10, phases 2 and 3 of the TV Shows
work; the "on now" part left out):

* `airings(tag)`: when a show next airs on Krevon's channels, from the
  schedules the channels already have (built weeks ahead, to the episode).
  Only channels a person sees in the Guide: not hidden ones, not adult
  ones (and only TV episodes: adult files are never "shows").
* `for_you(user_id)`: today's pick for the TV Shows hero and "Because you
  watched …" rows, each person's, made once a day (the day turns at 03:00
  as the Krevon mixes'; the 03:00 job makes them before anyone asks). A
  pick that airs today says when.

Recommendations are by genre for now: the shows sharing the most genres
with one a person watched lately, that they haven't started.
"""
from __future__ import annotations

import datetime as dt
import logging
import random
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

_log = logging.getLogger("Krevon.tv_for_you")

_LOCK = threading.Lock()
_CACHE: Dict[str, Tuple[Any, Any]] = {}
AIRINGS_TTL = 300          # the schedules change only when programming is edited


def _db_path() -> str:
    from krevon.library_io import LibraryIO
    return LibraryIO().db_path


def _channels() -> Dict[str, Tuple[Any, str]]:
    """station name -> (channel number, name): the channels a person sees
    in the Guide (not hidden, not adult)."""
    from krevon.station_manager import StationManager
    try:
        from krevon.adult_feature import is_adult_station
    except Exception:  # noqa: BLE001
        def is_adult_station(_s, _c):
            return False
    sm = StationManager()
    conf = getattr(sm, "server_conf", {}) or {}
    out = {}
    for s in sm.stations or []:
        name = s.get("network_name")
        if not name or s.get("hidden") or is_adult_station(s, conf):
            continue
        out[name] = (s.get("channel_number"), name)
    return out


def when(start: dt.datetime, now: Optional[dt.datetime] = None) -> str:
    """'Today 9:00 PM', 'Tomorrow 8:30 PM', 'Thu 9:00 PM' (within a week),
    else 'Dec 18 9:00 PM'. Before 03:00 counts as the evening before."""
    now = now or dt.datetime.now()
    clock = start.strftime("%I:%M %p").lstrip("0")
    days = ((start - dt.timedelta(hours=3)).date() - (now - dt.timedelta(hours=3)).date()).days
    if days <= 0:
        day = "Tonight" if start.hour >= 17 or start.hour < 3 else "Today"
    elif days == 1:
        day = "Tomorrow"
    elif days < 7:
        day = start.strftime("%a")
    else:
        day = start.strftime("%b ") + str(start.day)
    return f"{day} {clock}"


def _all_airings(conn, hours: int = 168, now: Optional[dt.datetime] = None) -> Dict[str, List[Dict[str, Any]]]:
    now = now or dt.datetime.now()
    a, b = now.strftime("%Y-%m-%d %H:%M:%S"), (now + dt.timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")
    chans = _channels()
    out: Dict[str, List[Dict[str, Any]]] = {}
    try:
        rows = conn.execute(
            """SELECT b.station, b.start_time, e.derived_tag, e.season_number, e.episode_number,
                      COALESCE(NULLIF(e.episode_title, ''), e.title) AS title, e.uuid
                 FROM liquid_blocks b JOIN library_entries e ON e.id = CAST(b.content_json AS INTEGER)
                WHERE b.start_time > ? AND b.start_time < ? AND e.category = 'shows'
                  AND e.derived_tag IS NOT NULL
                ORDER BY b.start_time""", (a, b)).fetchall()
    except sqlite3.OperationalError:
        return {}
    for station, start, tag, s, e, title, uuid in rows:
        ch = chans.get(station)
        if ch is None:
            continue
        try:
            t = dt.datetime.fromisoformat(str(start)[:19])
        except ValueError:
            continue
        out.setdefault(tag, []).append({
            "channel": ch[0], "station": ch[1], "start": t.isoformat(timespec="minutes"),
            "when": when(t, now), "season_number": s, "episode_number": e, "episode_title": title,
            "entry_uuid": uuid})
    return out


def all_airings(hours: int = 168) -> Dict[str, List[Dict[str, Any]]]:
    """Every show's coming airings this week, kept five minutes."""
    with _LOCK:
        got = _CACHE.get("airings")
        if got and time.time() - got[0] < AIRINGS_TTL:
            return got[1]
    from krevon.db_util import connect_db
    with connect_db(_db_path()) as conn:
        data = _all_airings(conn, hours)
    with _LOCK:
        _CACHE["airings"] = (time.time(), data)
    return data


def airings(tag: str, limit: int = 5) -> List[Dict[str, Any]]:
    """A show's next airings (soonest first)."""
    return (all_airings().get(tag) or [])[:max(1, int(limit))]


# ---- for you -----------------------------------------------------------------

def _history(conn, user_id: str) -> List[Tuple[str, str]]:
    """(show tag, last watched) for a person, most recent first."""
    try:
        return [(r[0], r[1]) for r in conn.execute(
            """SELECT le.derived_tag, MAX(wp.updated_at) FROM watch_progress wp
                 JOIN library_entries le ON le.uuid = wp.entry_uuid
                WHERE wp.user_id = ? AND le.category = 'shows' AND le.derived_tag IS NOT NULL
                GROUP BY le.derived_tag ORDER BY MAX(wp.updated_at) DESC""", (user_id,))]
    except sqlite3.OperationalError:
        return []


def make(shows: List[Dict[str, Any]], history: List[Tuple[str, str]], my_list: List[str],
         day: str, user_id: str, airings_by_tag: Dict[str, List[Dict[str, Any]]]) -> Dict[str, Any]:
    """The hero and rows from the library, the person's history and list."""
    rnd = random.Random(f"{day}|{user_id}|for-you")
    by_tag = {s["derived_tag"]: s for s in shows if s.get("derived_tag")}
    genres = {t: set(s.get("genres") or []) for t, s in by_tag.items()}
    started = {t for t, _ in history}
    rows: List[Dict[str, Any]] = []
    used: set = set()
    for seed, _ in history:
        if len(rows) >= 2:
            break
        g = genres.get(seed)
        if not g or seed not in by_tag:
            continue
        scored = [(len(g & genres[t]), rnd.random(), t) for t in by_tag
                  if t != seed and t not in started and genres[t] & g]
        scored.sort(reverse=True)
        # Ones no earlier row showed first; then the rest.
        ranked = [t for _, _, t in scored]
        picks = ([t for t in ranked if t not in used] + [t for t in ranked if t in used])[:15]
        if len(picks) < 3:
            continue
        used.update(picks[:6])
        rows.append({"id": "because:" + seed, "title": "Because you watched " + (by_tag[seed].get("show_title") or seed),
                     "because": seed, "shows": picks})
    # The hero: one with a backdrop. A show on My List not started yet,
    # else one the rows recommend, else any; another each day.
    def pickable(t):
        return t in by_tag and by_tag[t].get("backdrop_url")
    pools = [("On your list", [t for t in my_list if t not in started and pickable(t)]),
             (None, [t for r in rows for t in r["shows"][:6] if pickable(t)]),
             ("Picked for you today", [t for t in by_tag if pickable(t) and t not in started])]
    hero = None
    for reason, pool in pools:
        if pool:
            tag = rnd.choice(pool[:12])
            if reason is None:
                row = next(r for r in rows if tag in r["shows"])
                reason = row["title"]
            hero = {"derived_tag": tag, "reason": reason}
            break
    if hero:
        soon = [a for a in airings_by_tag.get(hero["derived_tag"]) or []
                if a["when"].startswith(("Tonight", "Today"))]
        if soon:
            hero["airs"] = soon[0]
    return {"day": day, "hero": hero, "rows": rows}


def for_you(user_id: str) -> Dict[str, Any]:
    """Today's hero and rows for a person (made once a day; see module)."""
    from krevon.library_io import LibraryIO, mix_day
    from krevon.db_util import connect_db
    io = LibraryIO()
    day = mix_day()
    with connect_db(io.db_path) as conn:
        history = _history(conn, user_id)
        sig = (io.db_path, day, user_id, tuple(t for t, _ in history[:5]))
    with _LOCK:
        got = _CACHE.get("for:" + user_id)
    if got and got[0] == sig:
        # Outside the lock: the airings take it (2026-12-10: asked a second
        # time, For you waited on itself and the request never answered).
        return _fresh_airs(dict(got[1]))
    shows = io.list_shows(limit=100000)["shows"]
    out = make(shows, history, io.my_list(user_id), day, user_id, all_airings())
    with _LOCK:
        _CACHE["for:" + user_id] = (sig, out)
    return out


def _fresh_airs(out: Dict[str, Any]) -> Dict[str, Any]:
    """The hero's airing as the schedule says now (a day's cached pick
    keeps 'Tonight 9:00 PM' only while it is still to come)."""
    hero = out.get("hero")
    if hero:
        hero = dict(hero)
        hero.pop("airs", None)
        soon = [a for a in all_airings().get(hero["derived_tag"]) or []
                if a["when"].startswith(("Tonight", "Today"))]
        if soon:
            hero["airs"] = soon[0]
        out["hero"] = hero
    return out


def make_todays() -> Dict[str, Any]:
    """03:00 every day (housekeeping): everyone's For you, made before anyone asks."""
    from krevon.server.api.role_guard import is_player
    if is_player():
        return {"skipped": "a TV: the server makes For you"}
    from krevon import auth
    people = [u.id for u in auth.list_users()]
    for uid in people:
        try:
            for_you(uid)
        except Exception as e:  # noqa: BLE001 — one person's failing doesn't stop the rest
            _log.warning("for you (%s): %s", uid, e)
    return {"people": len(people)}


def register_housekeeping_tasks() -> None:
    from krevon import housekeeping_io, housekeeping_registry
    housekeeping_registry.register("tv_for_you_daily", make_todays)
    housekeeping_io.upsert_task("tv_for_you_daily", schedule_kind="daily_at",
                                schedule_value="03:05", enabled=True)
