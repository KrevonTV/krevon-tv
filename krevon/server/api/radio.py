"""What a radio channel is playing (2026-12-10): for the TVs' On air screen.

GET /radio/now?channel=N (or ?network_name=...) answers the daypart on now
(its label, description and when it ends), the song on now (title, artist,
album, year, cover, when it started and ends) and the next four songs, read
from the schedule every TV plays. A player answers from its synced copy of
the database, so it works when the server is away too.
"""
from __future__ import annotations

import datetime
import json
import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException

from krevon.db_util import connect_db

_log = logging.getLogger("Krevon.radio")

router = APIRouter(prefix="/radio", tags=["radio"])

COMING = 4


def _now() -> datetime.datetime:
    return datetime.datetime.now()


def _station(channel: Optional[int], network_name: Optional[str]) -> Dict[str, Any]:
    from krevon.station_manager import StationManager
    sm = StationManager()
    conf = None
    if network_name:
        conf = sm.station_by_name(network_name)
    elif channel is not None:
        conf = sm.station_by_channel(channel)
    if not conf:
        raise HTTPException(status_code=404, detail="no such channel")
    return conf


def _songs(db_path: str, name: str, now: datetime.datetime) -> List[Dict[str, Any]]:
    """The song blocks from the one on now: start, end, path, daypart label."""
    with connect_db(db_path) as conn:
        rows = conn.execute(
            "SELECT start_time, end_time, title, break_info, plan_json FROM liquid_blocks "
            "WHERE station = ? AND end_time > ? ORDER BY start_time LIMIT ?",
            (name, now.isoformat(sep=" "), COMING + 1)).fetchall()
    out = []
    for start, end, title, info, plan_json in rows:
        try:
            plan = json.loads(plan_json or "[]")
            info = json.loads(info) if info else {}
        except (TypeError, ValueError):
            plan, info = [], {}
        # The song is the block's feature; a station ID before it (a
        # "bump" in the same block, 2026-12-17) is not the song, and the
        # song starts when the clip is over.
        items = [p for p in plan if isinstance(p, dict) and p.get("path")]
        at = next((i for i, p in enumerate(items) if p.get("content_type") in (None, "feature")), 0 if items else None)
        path = items[at]["path"] if at is not None else None
        began = str(start)
        lead = 0.0
        for p in items[:at or 0]:
            try:
                lead += max(0.0, float(p.get("duration") or 0))
            except (TypeError, ValueError):
                pass
        if lead:
            try:
                start = (datetime.datetime.fromisoformat(str(start)) + datetime.timedelta(seconds=lead)).isoformat(sep=" ")
            except ValueError:
                pass
        out.append({"start": str(start), "end": str(end), "title": title, "path": path, "began": began,
                    "daypart": ((info or {}).get("radio") or {}).get("label")})
    return out


def _library(db_path: str, paths: List[str]) -> Dict[str, Dict[str, Any]]:
    paths = [p for p in paths if p]
    if not paths:
        return {}
    marks = ",".join("?" * len(paths))
    with connect_db(db_path) as conn:
        conn.row_factory = __import__("sqlite3").Row
        rows = conn.execute(
            "SELECT id, path, realpath, COALESCE(track_title_override, track_title, title) AS t, "
            "COALESCE(artist_override, artist, album_artist, derived_tag) AS a, "
            "COALESCE(album_override, album) AS al, release_year, image_url, duration "
            f"FROM library_entries WHERE path IN ({marks}) OR realpath IN ({marks})",
            paths + paths).fetchall()
    out = {}
    for r in rows:
        song = {"entry_id": r["id"], "title": r["t"], "artist": r["a"] or "", "album": r["al"] or "",
                "year": (str(r["release_year"] or "")[:4] or None), "art": r["image_url"],
                "duration": r["duration"]}
        for key in (r["path"], r["realpath"]):
            if key:
                out[key] = song
    return out


@router.get("/now")
def radio_now(channel: Optional[int] = None, network_name: Optional[str] = None) -> Dict[str, Any]:
    from krevon import radio_config
    from krevon.liquid_io import LiquidIO
    conf = _station(channel, network_name)
    name = conf.get("network_name")
    now = _now().replace(microsecond=0)
    db = LiquidIO().db_path
    blocks = _songs(db, name, now)
    lib = _library(db, [b["path"] for b in blocks])

    def song(b):
        from krevon.radio_pool import song_title
        s = dict(lib.get(b["path"] or "", {}))
        s["title"] = song_title(s.get("title") or b["title"] or "") or "Untitled"
        s.update(start=b["start"], end=b["end"])
        return s

    cfg = radio_config.parse(conf)
    part = cfg.daypart_at(now)
    # On now from the moment its block began: while its station ID plays
    # the song is the one on, at 0:00.
    current = blocks[0] if blocks and datetime.datetime.fromisoformat(blocks[0]["began"]) <= now else None
    upcoming = blocks[1:] if current else blocks
    return {
        "ok": True,
        "network_name": name,
        "channel": conf.get("channel_number"),
        "radio": radio_config.is_radio(conf),
        "server_time": now.isoformat(sep=" "),
        "daypart": {
            "label": (current or {}).get("daypart") or part.label,
            "description": part.description,
            "until": part.ends_after(now).isoformat(sep=" ") if part.id else None,
        },
        "now": song(current) if current else None,
        "next": [song(b) for b in upcoming[:COMING]],
    }
