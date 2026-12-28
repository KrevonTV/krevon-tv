"""A TV show's backdrop, logo and years, from TMDB (TV Shows, 2026-12-10).

The library kept a show's poster but no backdrop (a movie's it kept), so a
show page and the TV Shows hero had nothing wide to show. This fills
`show_art` for every show the library has a TMDB id for: one call each,
`/tv/{id}` with its images. A show filled is asked again after 30 days (a
show still airing gets a new year, now and then new art); one TMDB has no
art for keeps its empty row and is asked again then too.

Runs on the server only: at 04:00 (housekeeping, `show_art_daily`) and a
minute after start, so a library from before has its art the same day.
A TV reads the server's database copy, art included.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Dict, List, Optional

_log = logging.getLogger("Krevon.show_art")

API = "https://api.themoviedb.org/3"
REFRESH_DAYS = 30
PAUSE = 0.15        # between TMDB calls: well under its rate limit


def _logo(images: Dict[str, Any]) -> Optional[str]:
    """The best logo: English (or no language), then TMDB's votes."""
    logos = [x for x in (images or {}).get("logos") or [] if x.get("file_path")]
    if not logos:
        return None
    def rank(x):
        lang = x.get("iso_639_1")
        return (0 if lang == "en" else 1 if lang in (None, "", "xx") else 2,
                -(x.get("vote_average") or 0), -(x.get("width") or 0))
    best = sorted(logos, key=rank)[0]
    return best["file_path"] if rank(best)[0] < 2 else None


def wanted(conn, limit: int = 0) -> List[int]:
    """The shows' TMDB ids with no art yet, or art older than REFRESH_DAYS."""
    rows = conn.execute(
        """SELECT DISTINCT le.tmdb_show_id FROM library_entries le
             LEFT JOIN show_art sa ON sa.tmdb_show_id = le.tmdb_show_id
            WHERE le.category = 'shows' AND le.tmdb_show_id IS NOT NULL
              AND (sa.tmdb_show_id IS NULL OR sa.fetched_at < datetime('now', ?))
            ORDER BY sa.fetched_at IS NOT NULL, le.tmdb_show_id""",
        (f"-{REFRESH_DAYS} days",)).fetchall()
    ids = [int(r[0]) for r in rows]
    return ids[:limit] if limit else ids


def fetch(tmdb_id: int, key: str, session=None) -> Optional[Dict[str, Any]]:
    """TMDB's answer for one show (None: not reachable, or no such show)."""
    import requests
    s = session or requests
    try:
        r = s.get(f"{API}/tv/{int(tmdb_id)}", timeout=15,
                  params={"api_key": key, "append_to_response": "images",
                          "include_image_language": "en,null"})
    except Exception as e:  # noqa: BLE001
        _log.info("show art: TMDB not reachable (%s)", type(e).__name__)
        return None
    if r.status_code == 404:
        return {}
    if r.status_code != 200:
        return None
    try:
        return r.json() or {}
    except ValueError:
        return None


def save(conn, tmdb_id: int, raw: Dict[str, Any]) -> None:
    first = (raw.get("first_air_date") or "")[:4] or None
    last = None if raw.get("in_production") else ((raw.get("last_air_date") or "")[:4] or None)
    conn.execute(
        """INSERT INTO show_art (tmdb_show_id, backdrop_path, logo_path, first_year, last_year, fetched_at)
           VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
           ON CONFLICT(tmdb_show_id) DO UPDATE SET backdrop_path = excluded.backdrop_path,
               logo_path = excluded.logo_path, first_year = excluded.first_year,
               last_year = excluded.last_year, fetched_at = CURRENT_TIMESTAMP""",
        (int(tmdb_id), raw.get("backdrop_path") or None, _logo(raw.get("images") or {}), first, last))


def fill(limit: int = 0, session=None, pause: float = PAUSE) -> Dict[str, Any]:
    """Every show that wants art, from TMDB. Stops at the first sign TMDB
    can't be reached (the next run carries on)."""
    from krevon import secrets_store
    from krevon.db_util import connect_db
    from krevon.library_io import LibraryIO
    key = secrets_store.get_tmdb_key()
    if not key:
        return {"skipped": "no TMDB key"}
    done = 0
    with connect_db(LibraryIO().db_path) as conn:
        ids = wanted(conn, limit)
        for tid in ids:
            raw = fetch(tid, key, session)
            if raw is None:
                break
            save(conn, tid, raw)
            conn.commit()
            done += 1
            if pause:
                time.sleep(pause)
    if done:
        _log.info("show art: %d of %d shows filled from TMDB", done, len(ids))
    return {"filled": done, "wanted": len(ids)}


def _handler() -> dict:
    from krevon.server.api.role_guard import is_player
    if is_player():
        return {"skipped": "a TV: the server fills show art"}
    return fill()


def register_housekeeping_tasks() -> None:
    """04:00 every day, and once a minute after start (headless_server's
    housekeeping bootstrap)."""
    from krevon import housekeeping_io, housekeeping_registry
    housekeeping_registry.register("show_art_daily", _handler)
    housekeeping_io.upsert_task("show_art_daily", schedule_kind="daily_at",
                                schedule_value="04:00", enabled=True)

    def soon():
        time.sleep(60)
        try:
            _handler()
        except Exception as e:  # noqa: BLE001 — the 04:00 run tries again
            _log.warning("show art at start: %s", e)
    threading.Thread(target=soon, name="show-art-start", daemon=True).start()
