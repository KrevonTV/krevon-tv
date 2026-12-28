"""Scheduler V2 — the radio channel (2026-12-10).

A playlist channel of the music folder with ``playlist_mode: "radio"``
(krevon/radio_config.py): songs chosen ahead of time by the daypart on at
each moment, under radio rotation rules, written like a playlist's (one
block a song, its plan the one file), so every TV plays the same song at
the same second and a TV that doesn't know radio still plays it right.

Each pick, at the cursor:
  1. The daypart on then, and the songs its rules allow (none: every song).
  2. The rules: no artist within the last 8 songs, no song within 6 hours,
     no album within 3 songs (the channel's numbers). Kept across fills,
     days and rebuilds: the songs already scheduled before the window (and,
     filling a gap, those after it) count.
  3. The least played of what is left (air-time counts, plus what is
     scheduled but not aired), the one heard longest ago first; a seeded
     choice among equals, so a rebuild of the same moment picks alike.
  4. Nothing left: the rules give a little at a time (the album rule, then
     artist separation down to 4, then half the song separation, then only
     "not the same artist twice running"), and the log says so.
  A song that started in one daypart finishes there (soft boundaries).
  Before a scheduled show (an override) or a block already written, a song
  that fits the time left is chosen; when none fits, the last is cut.

Each block keeps its daypart in break_info ({"radio": {"daypart", "label"}})
for the Guide and the TVs' On air screen; its title is the song's.
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import random
from typing import Dict, List, Optional, Tuple

from krevon import radio_config, radio_pool
from krevon.block_plan import BlockPlanEntry
from krevon.db_util import connect_db
from krevon.liquid_api import LiquidAPI
from krevon.liquid_blocks import LiquidBlock
from krevon.liquid_io import LiquidIO
from krevon.scheduler_v2 import playlist_generator as pg

_l = logging.getLogger("Liquid.radio_v2")


def generate_radio_range(
    station_conf: dict,
    start_dt: datetime.datetime,
    end_dt: datetime.datetime,
    *,
    replace_existing: bool = True,
) -> None:
    """The radio channel's songs across [start_dt, end_dt). As the playlist
    generator: nothing written in the past, the song on the air kept, and
    without replace only the holes filled."""
    now = pg._now().replace(microsecond=0)
    if start_dt < now:
        on_air_end = pg._on_air_end(station_conf.get("network_name"), now)
        start_dt = max(on_air_end or now, start_dt)
        if start_dt >= end_dt:
            return
    if replace_existing:
        deleted = LiquidAPI.delete_blocks_in_range(station_conf, start_dt, end_dt)
        _l.info("radio generate_range: cleared %d block(s) in [%s, %s)", deleted, start_dt, end_dt)
        _radio_fill(station_conf, start_dt, end_dt)
        return
    for gap_start, gap_end in pg._gaps_in(station_conf.get("network_name"), start_dt, end_dt):
        _radio_fill(station_conf, gap_start, gap_end)


def _music_rows(station_conf: dict) -> List[dict]:
    from krevon.library_io import LibraryIO
    folder = (station_conf.get("playlist_dir") or "").strip()
    if not folder:
        _l.warning("radio station %r has no playlist_dir (the music folder)", station_conf.get("network_name"))
        return []
    try:
        prefix = os.path.realpath(folder)
    except (OSError, ValueError):
        prefix = folder
    if not prefix.endswith(os.sep):
        prefix += os.sep
    adult_ok = pg._is_adult_folder(prefix)
    return [r for r in LibraryIO().list_entries_under_path(prefix)
            if (r.get("category") or "") == "music" or (adult_ok and (r.get("media_type") or "") == "audio")]


def _station_id_clips(station_conf: dict, cfg: radio_config.RadioConfig) -> List[dict]:
    """The station's ID clips (2026-12-17): the audio files in the bumps
    library's folder named after the station, or the one its settings
    name. A station's own only: the bumps loose in the bumps library are
    the TV channels', and a radio station with no clips plays none."""
    ids = cfg.station_ids
    if not ids.every_songs and not ids.top_of_hour:
        return []
    from krevon.catalog import ShowCatalog
    from krevon.library_io import LibraryIO
    wanted = [w.casefold() for w in (ShowCatalog.bump_folder_named(ids.folder) if ids.folder else None,
                                     station_conf.get("network_name")) if w]
    try:
        rows = LibraryIO().list_entries(category="bumps")
    except Exception as e:  # noqa: BLE001
        _l.warning("radio station %r: its station IDs couldn't be read: %s", station_conf.get("network_name"), e)
        return []
    for folder in wanted:
        own = [r for r in rows
               if (r.get("derived_tag") or "").casefold() == folder
               and (r.get("media_type") or "") == "audio"
               and (r.get("realpath") or r.get("path"))
               and float(r.get("duration") or 0) > 0]
        if own:
            return sorted(own, key=lambda r: str(r.get("realpath") or r.get("path")))
    return []


def _allowed_ids(rules: radio_config.Rules) -> Optional[set]:
    """The entry ids of a daypart's mix or playlist (None: no such rule)."""
    if not rules.mix and not rules.playlist_id:
        return None
    from krevon.library_io import LibraryIO
    lib, ids = LibraryIO(), set()
    try:
        if rules.mix:
            m = lib.get_mix(rules.mix, limit=1000)
            ids |= {int(t["entry_id"]) for t in (m or {}).get("tracks", []) if t.get("entry_id") is not None}
        if rules.playlist_id:
            p = lib.get_playlist(rules.playlist_id)
            ids |= {int(t["entry_id"]) for t in (p or {}).get("tracks", []) if t.get("entry_id") is not None}
    except Exception as e:  # noqa: BLE001
        _l.warning("radio: a daypart's mix or playlist couldn't be read: %s", e)
    return ids


def _scheduled(network_name: str, a: datetime.datetime, b: datetime.datetime) -> List[Tuple[datetime.datetime, str]]:
    """(start, plan path) of the songs scheduled in [a, b), in order."""
    out = []
    try:
        with connect_db(LiquidIO().db_path) as conn:
            rows = conn.execute(
                "SELECT start_time, plan_json FROM liquid_blocks WHERE station = ? "
                "AND start_time >= ? AND start_time < ? ORDER BY start_time",
                (network_name, a.isoformat(sep=" "), b.isoformat(sep=" "))).fetchall()
    except Exception as e:  # noqa: BLE001
        _l.debug("radio %s: scheduled songs unknown: %s", network_name, e)
        return out
    for start, plan_json in rows:
        try:
            when = datetime.datetime.fromisoformat(str(start)).replace(tzinfo=None)
            plan = json.loads(plan_json or "[]")
        except (TypeError, ValueError):
            continue
        for item in plan if isinstance(plan, list) else []:
            if isinstance(item, dict) and item.get("path") and item.get("content_type") in (None, "feature"):
                out.append((when, item["path"]))
                break
    return out


class _Ladder:
    """The rules, and how they give when nothing passes them."""

    def __init__(self, rot: radio_config.Rotation):
        a, s, b = rot.artist_separation, rot.song_separation_hours, rot.album_separation
        self.levels = [
            ("all rules", a, s, b),
            ("album rule set aside", a, s, 0),
            ("artists closer together", min(a, 4), s, 0),
            ("songs sooner again", min(a, 4), s / 2, 0),
            ("only not the same artist twice running", min(a, 1), 0, 0),
            ("anything but the song just played", 0, 0, 0),
        ]


def _radio_fill(station_conf: dict, start_dt: datetime.datetime, end_dt: datetime.datetime) -> None:
    from krevon.catalog import ShowCatalog as _SC
    from krevon.library_io import LibraryIO

    name = station_conf["network_name"]
    cfg, problems = radio_config.parse_with_problems(station_conf)
    for p in problems:
        _l.warning("radio station %r: %s", name, p)
    songs = radio_pool.songs_from(_music_rows(station_conf), cfg.prefer_formats)
    if not songs:
        _l.warning("radio station %r: no songs under its music folder yet", name)
        return
    by_file: Dict[str, radio_pool.Song] = {}
    for s in songs:
        for f in s.files:
            by_file[f] = s

    def song_of(path: str) -> Optional[radio_pool.Song]:
        s = by_file.get(path)
        if s is None and path:
            try:
                s = by_file.get(os.path.realpath(path))
            except (OSError, ValueError):
                s = None
        return s

    rot = cfg.rotation
    look = datetime.timedelta(hours=max(rot.song_separation_hours, 1.0))
    # What came before (and, filling a hole, what comes after): the rules
    # hold across the seams.
    before = [(t, song_of(p)) for t, p in pg_scheduled(name, start_dt - look, start_dt)]
    history: List[Tuple[datetime.datetime, radio_pool.Song]] = [(t, s) for t, s in before if s]
    after = [(t, song_of(p)) for t, p in pg_scheduled(name, end_dt, end_dt + look)]
    later: List[Tuple[datetime.datetime, radio_pool.Song]] = [(t, s) for t, s in after if s]

    lib = LibraryIO()
    rotation = lib.get_rotation(name)
    pool_rows = [s.row for s in songs]
    unaired = pg._unaired_counts(name, pool_rows)

    def aired(s: radio_pool.Song) -> int:
        return sum(int((rotation.get(f) or {}).get("play_count") or 0) for f in set(s.files))
    counts = sorted(aired(s) for s in songs if aired(s) > 0)
    floor = counts[len(counts) // 4] if counts else 0
    extra: Dict[str, int] = {}

    def effective(s: radio_pool.Song) -> int:
        return max(aired(s), floor) + unaired.get(s.realpath, 0) + extra.get(s.key, 0)

    ladder = _Ladder(rot).levels
    on_cache: Dict[str, List[radio_pool.Song]] = {}

    def on_now(part: radio_config.Daypart) -> List[radio_pool.Song]:
        if part.id not in on_cache:
            if part.rules.empty():
                on_cache[part.id] = songs
            else:
                allowed = _allowed_ids(part.rules)
                folders = radio_pool.folder_prefixes(part.rules.folders) if part.rules.folders else None
                chosen = [s for s in songs if radio_pool.matches(s, part.rules, allowed_ids=allowed, folders=folders)]
                if not chosen:
                    _l.warning("radio station %r: no song fits %r's rules; it plays the whole library",
                               name, part.label)
                on_cache[part.id] = chosen or songs
        return on_cache[part.id]

    def passes(s: radio_pool.Song, at: datetime.datetime, level) -> bool:
        _, a_sep, s_sep, b_sep = level
        recent = history[-max(a_sep, b_sep, 1):]
        if history and history[-1][1].key == s.key:
            return False
        if a_sep and any(h.artist_key == s.artist_key and s.artist_key for _, h in history[-a_sep:]):
            return False
        if b_sep and s.album and any(h.album_key == s.album_key for _, h in recent[-b_sep:]):
            return False
        if s_sep:
            gap = datetime.timedelta(hours=s_sep)
            if any(h.key == s.key and at - t < gap for t, h in history):
                return False
            if any(h.key == s.key and t - at < gap for t, h in later):
                return False
        return True

    def heard(s: radio_pool.Song) -> datetime.datetime:
        for t, h in reversed(history):
            if h.key == s.key:
                return t
        return datetime.datetime.min

    # Station IDs: a clip before a song, in the song's own block (so the
    # Guide, "on now" and the song counts see the song as they did; the
    # block is the clip and then the song). Due before every Nth song and
    # before the first song of each hour; where the songs before this
    # stretch stand is not known, so the count starts here.
    clips = _station_id_clips(station_conf, cfg)
    id_every, id_hourly = cfg.station_ids.every_songs, cfg.station_ids.top_of_hour
    songs_since_id = 0
    hour_of_last = (history[-1][0].date(), history[-1][0].hour) if history else None
    last_clip = None
    ids_played = 0

    override_starts = pg._collect_override_starts_in_window(name, start_dt, end_dt)
    wall = pg._next_start_at_or_after(name, start_dt)
    overrides_in_flight: dict = {}
    cursor, blocks, gave = start_dt, [], {}
    while cursor < end_dt and len(blocks) < 100_000:
        if any(abs((s - cursor).total_seconds()) <= 60 for s in override_starts):
            ob = pg._build_playlist_override_block(station_conf, cursor, overrides_in_flight)
            if ob is not None:
                if wall is not None and ob.end_time > wall:
                    if wall <= cursor:
                        break
                    ob.end_time = wall
                blocks.append(ob)
                cursor = ob.end_time
                continue
        limit = None
        nxt = next((s for s in override_starts if s > cursor), None)
        for stop in (nxt, wall):
            if stop is not None:
                room = pg._real_seconds(cursor, stop)
                limit = room if limit is None else min(limit, room)
        if limit is not None and limit < 1:
            break

        part = cfg.daypart_at(cursor)
        choices = on_now(part)
        pick, level_name = None, ""
        for level in ladder:
            ok = [s for s in choices if passes(s, cursor, level)]
            if not ok:
                continue
            if limit is not None:
                fits = [s for s in ok if s.duration <= limit]
                ok = fits or ok
            low = min(effective(s) for s in ok)
            cohort = [s for s in ok if effective(s) == low]
            oldest = min(heard(s) for s in cohort)
            cohort = sorted((s for s in cohort if heard(s) == oldest), key=lambda s: s.key)
            pick = random.Random(f"{name}|{cursor.isoformat()}").choice(cohort)
            level_name = level[0]
            break
        if pick is None:
            pick = random.Random(f"{name}|{cursor.isoformat()}").choice(choices)
            level_name = "anything"
        if level_name != "all rules":
            gave[level_name] = gave.get(level_name, 0) + 1

        natural = pick.duration
        from krevon.music_loudness import gain_db

        # A station ID before this song, when one is due and there is room
        # for both before whatever comes next.
        clip = None
        this_hour = (cursor.date(), cursor.hour)
        if clips:
            due = (id_every and songs_since_id >= id_every) or (id_hourly and this_hour != hour_of_last)
            if due:
                others = [c for c in clips if c is not last_clip] or clips
                clip = random.Random(f"{name}|id|{cursor.isoformat()}").choice(others)
                if limit is not None and float(clip["duration"]) + natural > limit:
                    clip = None
        hour_of_last = this_hour
        lead = float(clip["duration"]) if clip else 0.0

        seconds = min(natural, limit) if limit is not None else natural
        end = pg._end_after(cursor, lead + seconds)
        ce = _SC._library_row_to_catalog_entry(pick.row, rotation)
        block = LiquidBlock(ce, cursor, end, title=pick.title,
                            break_info={"radio": {"daypart": part.id, "label": part.label}})
        block.plan = [BlockPlanEntry(ce.path, 0, natural, content_type="feature",
                                     media_type=getattr(ce, "media_type", None) or "audio",
                                     gain_db=gain_db(pick.row.get("loudness_lufs")))]
        if clip:
            block.plan.insert(0, BlockPlanEntry(clip.get("realpath") or clip.get("path"), 0, lead,
                                                content_type="bump", media_type="audio",
                                                gain_db=gain_db(clip.get("loudness_lufs"))))
            last_clip, songs_since_id = clip, 0
            ids_played += 1
        else:
            songs_since_id += 1
        blocks.append(block)
        history.append((cursor, pick))
        extra[pick.key] = extra.get(pick.key, 0) + 1
        cursor = end

    if blocks:
        LiquidAPI.add_blocks(station_conf, blocks)
    _l.info("radio station %r: %d song(s) across %s → %s from %d song(s)%s%s", name, len(blocks),
            start_dt, cursor, len(songs),
            "" if not gave else "; the rules gave: " + ", ".join(f"{k} ×{v}" for k, v in gave.items()),
            "" if not clips else f"; {ids_played} station ID(s) from {len(clips)} clip(s)")


def pg_scheduled(name, a, b):
    """(start, path) of the songs scheduled in [a, b) (kept apart for tests)."""
    return _scheduled(name, a, b)
