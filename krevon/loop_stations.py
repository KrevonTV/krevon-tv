"""Loop stations become playlist stations (2026-12-08).

A loop station played its folder with no schedule: each TV shuffled the
folder itself whenever it was tuned to, so tuning away and back always
brought a different video, two TVs were never on the same one, and there
was nothing for a guide or the Plex/Jellyfin tuner to show. A playlist
station is the same idea scheduled by the server: a block per video, the
same on every TV, the channel carrying on while you're away. So a loop
station is a playlist station now:

  * as_playlist(conf): a station loaded with network_type "loop" (a file
    not yet converted, a TV's synced copy) becomes a playlist of its
    content_dir; loop_shuffle false becomes playlist_order "in_order".
  * convert_files(): at the server's start, every loop station's file is
    rewritten as a playlist once (the previous file kept as .bak by the
    station writer), and the station's schedule is made up to as far
    ahead as the other channels go, so it doesn't go dark until someone
    builds one.

The order (playlist_order): "shuffle" (the default: the least-played
first, so the whole folder plays before anything repeats) or "in_order"
(by file name, numbers counted as numbers, then round again).
"""
from __future__ import annotations

import datetime
import json
import logging
import os
from typing import List, Optional

_log = logging.getLogger("Krevon.loop_stations")

ORDERS = ("shuffle", "in_order")


def as_playlist(conf: dict) -> bool:
    """Turn a loop station's settings into a playlist's, in place. True
    if it was a loop station."""
    if (conf.get("network_type") or "").strip().lower() != "loop":
        return False
    conf["network_type"] = "playlist"
    if not conf.get("playlist_dir") and conf.get("content_dir"):
        conf["playlist_dir"] = conf["content_dir"]
    if conf.get("playlist_order") not in ORDERS:
        conf["playlist_order"] = "in_order" if conf.get("loop_shuffle") is False else "shuffle"
    conf.pop("loop_shuffle", None)
    return True


def convert_files(confs_dir: Optional[str] = None) -> List[str]:
    """Rewrite every loop station's file as a playlist station's; the
    names converted. The master only (a TV's confs are the master's)."""
    from krevon.station_io import StationIO
    io = StationIO()
    if confs_dir:
        io.confs_dir = confs_dir.rstrip("/") + "/"
    converted: List[str] = []
    for path in io._listed_files():
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        conf = data.get("station_conf") if isinstance(data, dict) else None
        if not isinstance(conf, dict) or not as_playlist(conf):
            continue
        ok, message = io.write_station_config(path, data)
        if ok:
            converted.append(conf.get("network_name") or os.path.basename(path))
            _log.info("loop station %s is a playlist station now (%s, %s)",
                      conf.get("network_name"), conf.get("playlist_order"), path)
        else:
            _log.warning("loop station in %s not converted: %s", path, message)
    return converted


def schedule_in_background(name: str, replace: bool = False) -> None:
    """A station just made (or whose folder changed): its schedule, made
    in the background."""
    import threading
    threading.Thread(target=schedule_converted, args=([name],), kwargs={"replace": replace},
                     name="playlist-schedule", daemon=True).start()


def schedule_converted(names: List[str], replace: bool = False) -> None:
    """Give each station a schedule from now to as far ahead as the other
    channels go (at least a day, at most two weeks): gaps only, or (when
    its folder changed) all of it from now."""
    if not names:
        return
    from krevon import scheduler
    from krevon.station_manager import StationManager
    sm = StationManager()
    now = datetime.datetime.now().replace(second=0, microsecond=0)
    end = now + datetime.timedelta(days=7)
    try:
        from krevon import db_util
        from krevon.exports import program_guide
        with db_util.connect_db(program_guide._db_path()) as conn:
            row = conn.execute("SELECT max(end_time) FROM liquid_blocks").fetchone()
        if row and row[0]:
            furthest = datetime.datetime.fromisoformat(str(row[0])).replace(tzinfo=None)
            end = min(max(furthest, now + datetime.timedelta(days=1)), now + datetime.timedelta(days=14))
    except Exception as e:  # noqa: BLE001
        _log.debug("schedule horizon unknown, a week: %s", e)
    for name in names:
        station = sm.station_by_name(name)
        if station is None or not station.get("_has_schedule"):
            continue
        try:
            # Under the station's lock, and only if nothing is scheduled
            # yet: the schedule extender fills an empty schedule too
            # (when it's on), and the two must not both build one.
            with scheduler.station_lock(name):
                if not replace and _has_blocks(name, now):
                    continue
                scheduler.generate_range(station, now, end, replace_existing=replace)
            if _has_blocks(name, now):
                _log.info("schedule made for %s until %s", name, end.strftime("%Y-%m-%d %H:%M"))
            else:
                _log.warning("no schedule for %s: no videos in the library under its folder "
                             "(is the folder in a library folder, and scanned?)", name)
        except Exception as e:  # noqa: BLE001
            _log.warning("schedule for %s not made (build one from Studio): %s", name, e)


def _has_blocks(name: str, after: datetime.datetime) -> bool:
    """Is anything scheduled for the station from `after` on?"""
    try:
        from krevon import db_util
        from krevon.exports import program_guide
        with db_util.connect_db(program_guide._db_path()) as conn:
            return conn.execute("SELECT 1 FROM liquid_blocks WHERE station = ? AND end_time > ? LIMIT 1",
                                (name, after.isoformat(sep=" "))).fetchone() is not None
    except Exception:  # noqa: BLE001
        return False


def convert_at_start() -> None:
    """The master's start: convert, reload the stations, schedule them."""
    names = convert_files()
    if not names:
        return
    from krevon.station_manager import StationManager
    sm = StationManager()
    try:
        sm._reload_stations()
    except Exception as e:  # noqa: BLE001
        _log.warning("stations not reloaded after converting loops: %s", e)
    schedule_converted(names)
