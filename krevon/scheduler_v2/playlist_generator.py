"""Scheduler V2 — playlist-station generator.

Port of V1's `LiquidSchedule._playlist_fill` (plus
`_build_playlist_override_block` helper) into the V2 module tree.
The actual algorithm is unchanged — playlist generation is
fundamentally different from V2's day-block walk (variable-length
blocks, no slot grid, no per-block break/bump injection), so there's
no V2-specific re-architecting to do here. The point of the move is
to let V1 (`krevon/liquid_schedule.py`) be deleted entirely.

Algorithm (per V1 _playlist_fill, line 1300+):
  1. Load the station's library pool from `library_entries` rows
     under the configured `playlist_dir`.
  2. Filter to playable rows (media_type in {video, audio} with
     duration > 0).
  3. Pre-fetch override start times in [start_dt, end_dt) so the
     variable-length cursor walk can snap forward when an upcoming
     video would skip a scheduled override.
  4. Walk cursor through the window:
       a. If cursor is at/past an override start: build a playlist-
          native override block (single-entry plan, no break wrap)
          and advance.
       b. If bumps are enabled and cadence has elapsed since the
          last bump-end: try to insert a bump (capped to fit
          remaining window).
       c. Otherwise: pick from the least-played cohort (random
          within cohort), build a single-block-one-video block,
          optionally truncating its end_time if an override is
          coming up mid-video.
  5. Persist via `LiquidAPI.add_blocks`.

Tracks per-generation play counts in-memory (`scheduled_extra`) so
a window that schedules a file 5 times in one pass doesn't keep
picking the same file (the rotation table only updates after
airtime credit, not at schedule time).

Caller responsibilities (unchanged from V1):
  * `start_dt` / `end_dt` are pre-snapped to whatever boundary the
    caller requires. This module doesn't hour-snap (playlists have
    no slot grid).
  * `replace_existing=True` (default) clears `[start_dt, end_dt)`
    before generation; False appends gap-filling only.
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import random
from typing import Optional

from krevon.block_plan import BlockPlanEntry
from krevon.db_util import connect_db
from krevon.dst_utils import advance_local_naive
from krevon.liquid_api import LiquidAPI
from krevon.liquid_blocks import LiquidBlock
from krevon.liquid_io import LiquidIO

_l = logging.getLogger("Liquid.playlist_v2")


def _end_after(cursor: datetime.datetime, seconds: float) -> datetime.datetime:
    """Naive local end of a block of `seconds` starting at `cursor`.

    The DST-aware step skips the missing hour on spring-forward night.
    On fall-back night it walks real time, so across the repeated hour
    it comes back with a naive label EARLIER than the block's start (a
    20-minute video at 01:50 "ended" at 01:10): the block ended before
    it began and the next one overlapped the blocks already written.
    Same guard as the main generator: the naive timeline holds the
    repeated hour once, so an end is never before start + seconds."""
    end = advance_local_naive(cursor, seconds)
    naive = cursor + datetime.timedelta(seconds=seconds)
    return end if end >= naive else naive


def generate_playlist_range(
    station_conf: dict,
    start_dt: datetime.datetime,
    end_dt: datetime.datetime,
    *,
    replace_existing: bool = True,
    catalog=None,
) -> None:
    """V2-side entry point for playlist station generation.

    `catalog` is the station's ShowCatalog if the caller has one
    (used for bump lookups via `catalog.find_bump`). When None,
    bumps are skipped — playlist stations without a catalog still
    schedule fine, they just won't get bumps even if configured.
    """
    # Nothing is written in the past, and the video on the air stays: a
    # replace began at the hour (or the block on the air) and swapped the
    # video playing, writing up to an hour of blocks behind now, which the
    # credit agent then counted as played (review 2026-12-09).
    now = _now().replace(microsecond=0)
    if start_dt < now:
        on_air_end = _on_air_end(station_conf.get("network_name"), now)
        start_dt = max(on_air_end or now, start_dt)
        if start_dt >= end_dt:
            return
    if replace_existing:
        deleted = LiquidAPI.delete_blocks_in_range(
            station_conf, start_dt, end_dt,
        )
        _l.info(
            "playlist generate_range: cleared %d existing block(s) "
            "in [%s, %s)",
            deleted, start_dt, end_dt,
        )
    else:
        # Gaps only: carry on after what is already scheduled in the
        # window. It used to fill the whole window regardless, so two
        # builds of one empty playlist (the schedule extender's and a
        # loop station's conversion, 2026-12-08) laid two schedules over
        # each other.
        # Every hole in the window is filled, not only after the last
        # block: one in the middle (a block removed, a pass cut short)
        # stayed dead air (review 2026-12-09).
        for gap_start, gap_end in _gaps_in(station_conf.get("network_name"), start_dt, end_dt):
            _playlist_fill(station_conf, gap_start, gap_end, catalog=catalog)
        return

    _playlist_fill(station_conf, start_dt, end_dt, catalog=catalog)


_MIN_GAP_SECONDS = 60


def _is_adult_folder(abs_prefix: str) -> bool:
    """Is this folder the library's adult folder, or inside it?"""
    try:
        from krevon.station_manager import StationManager
        root = ((StationManager().server_conf or {}).get("library_roots") or {}).get("adult") or ""
    except Exception:  # noqa: BLE001
        return False
    if not root:
        return False
    root = os.path.normcase(os.path.realpath(root)).rstrip(os.sep)
    here = os.path.normcase(os.path.realpath(abs_prefix)).rstrip(os.sep)
    return here == root or here.startswith(root + os.sep)


def _last_feature_before(network_name, when: datetime.datetime) -> set:
    """The last video scheduled before `when`: its plan path and its real
    path (empty when none)."""
    try:
        with connect_db(LiquidIO().db_path) as conn:
            row = conn.execute(
                "SELECT plan_json FROM liquid_blocks WHERE station = ? AND start_time < ? "
                "ORDER BY start_time DESC LIMIT 1",
                (network_name, when.isoformat(sep=" "))).fetchone()
        plan = json.loads(row[0] or "[]") if row else []
    except Exception:  # noqa: BLE001
        return set()
    for item in reversed(plan if isinstance(plan, list) else []):
        if isinstance(item, dict) and item.get("content_type") == "feature" and item.get("path"):
            names = {item["path"]}
            try:
                names.add(os.path.realpath(item["path"]))
            except (OSError, ValueError):
                pass
            return names
    return set()


def _real_seconds(a: datetime.datetime, b: datetime.datetime) -> float:
    """Seconds that really pass from `a` to `b` (naive local times): an
    hour fewer across spring-forward, so a limit that night isn't an
    hour too generous (a video then ran into the next block; review
    2026-12-09). Across fall-back the naive count (the repeated hour is
    held once)."""
    from krevon.scheduler_v2.back_to_back import _room
    return _room(a, b)


def _now() -> datetime.datetime:
    """The clock (tests set it)."""
    return datetime.datetime.now()


def _gaps_in(network_name, start_dt: datetime.datetime,
             end_dt: datetime.datetime) -> list:
    """The stretches of [start_dt, end_dt) no block covers, a minute or
    longer, in order."""
    try:
        with connect_db(LiquidIO().db_path) as conn:
            rows = conn.execute(
                "SELECT start_time, end_time FROM liquid_blocks WHERE station = ? "
                "AND end_time > ? AND start_time < ? ORDER BY start_time",
                (network_name, start_dt.isoformat(sep=" "), end_dt.isoformat(sep=" "))).fetchall()
    except Exception as e:  # noqa: BLE001
        _l.debug("playlist %s: existing blocks unknown: %s", network_name, e)
        return []
    gaps, cursor = [], start_dt
    for a, b in rows:
        try:
            s = datetime.datetime.fromisoformat(str(a)).replace(tzinfo=None)
            e = datetime.datetime.fromisoformat(str(b)).replace(tzinfo=None)
        except ValueError:
            continue
        if (s - cursor).total_seconds() >= _MIN_GAP_SECONDS:
            gaps.append((cursor, min(s, end_dt)))
        cursor = max(cursor, e)
    if (end_dt - cursor).total_seconds() >= _MIN_GAP_SECONDS:
        gaps.append((cursor, end_dt))
    return gaps


def _on_air_end(network_name, now: datetime.datetime) -> Optional[datetime.datetime]:
    """The end of the block on the air now, or None."""
    try:
        with connect_db(LiquidIO().db_path) as conn:
            row = conn.execute(
                "SELECT max(end_time) FROM liquid_blocks WHERE station = ? "
                "AND start_time <= ? AND end_time > ?",
                (network_name, now.isoformat(sep=" "), now.isoformat(sep=" "))).fetchone()
    except Exception as e:  # noqa: BLE001
        _l.debug("playlist %s: block on the air unknown: %s", network_name, e)
        return None
    if not row or not row[0]:
        return None
    try:
        return datetime.datetime.fromisoformat(str(row[0])).replace(tzinfo=None)
    except ValueError:
        return None


def _playlist_fill(
    station_conf: dict,
    start_dt: datetime.datetime,
    end_dt: datetime.datetime,
    *,
    catalog,
) -> None:
    """Generate playlist blocks across [start_dt, end_dt). Each
    block is one video, duration = video's natural duration. Bumps
    optionally injected between videos at configured cadence.
    Overrides honored via `_build_playlist_override_block`.

    Persists via `LiquidAPI.add_blocks` at the end of the loop.
    """
    # Late imports to avoid module-level circular deps; same shape
    # V1 used.
    from krevon.catalog import ShowCatalog as _SC
    from krevon.library_io import LibraryIO

    playlist_dir = (station_conf.get("playlist_dir") or "").strip()
    if not playlist_dir:
        _l.warning(
            "playlist station %r has no playlist_dir configured "
            "— nothing to schedule",
            station_conf.get("network_name"),
        )
        return

    # Resolve the configured relative path against the runtime CWD
    # to get the absolute prefix the scanner stored in realpath
    # (e.g. `media/foo` → `/app/media/foo` inside the container).
    try:
        abs_prefix = os.path.realpath(playlist_dir)
    except Exception:
        abs_prefix = playlist_dir
    if not abs_prefix.endswith(os.sep):
        abs_prefix = abs_prefix + os.sep

    lib = LibraryIO()
    pool = lib.list_entries_under_path(abs_prefix)
    if not pool:
        _l.warning(
            "playlist station %r: no library_entries under %r — "
            "did the scanner index this folder yet?",
            station_conf.get("network_name"), abs_prefix,
        )
        return

    # Filter to playable media (video / audio); skip ROMs / unknowns.
    # Adult videos only on a channel of the adult folder itself: a
    # playlist of a folder above it took them too, and such a channel is
    # one Plex is offered (review 2026-12-09).
    adult_ok = _is_adult_folder(abs_prefix)
    pool = [
        r for r in pool
        if (r.get("media_type") or "video") in ("video", "audio")
        and float(r.get("duration") or 0) > 0
        and (adult_ok or (r.get("category") or "") != "adult")
    ]
    if not pool:
        _l.warning(
            "playlist station %r: pool under %r has no playable rows",
            station_conf.get("network_name"), abs_prefix,
        )
        return

    rotation = lib.get_rotation(station_conf["network_name"])

    # "In order" (playlist_order, 2026-12-08; what a loop station could
    # be): by file name, numbers as numbers (2 before 10), carrying on
    # after the last video already scheduled and round again at the end.
    # Otherwise (the default) the least-played first: the whole folder
    # plays before anything repeats.
    in_order = (station_conf.get("playlist_order") or "shuffle") == "in_order"
    ordered = sorted(pool, key=lambda r: _natural_key(
        os.path.basename(r.get("realpath") or r.get("path") or ""))) if in_order else []
    next_index = _next_in_order(station_conf["network_name"], ordered, start_dt) if in_order else 0

    def play_count(row):
        r = rotation.get(row["realpath"])
        return int(r["play_count"]) if r else 0

    # Shuffle fairness (review 2026-12-09). Plays are counted when they
    # air, so (1) a video scheduled but not aired yet counts here too: a
    # later pass used to pick it again at the seam; and (2) a video new to
    # the folder (or renamed) joins the least-played ones, in this round:
    # at 0 among videos played ~100 times it was the only least-played one
    # for its next ~100 picks, about 30 hours of the same video.
    scheduled_extra: dict = _unaired_counts(station_conf["network_name"], pool)
    # The floor is the lower quarter of the counts, not the lowest: once a
    # newcomer had aired one time, its 1 was the lowest, the floor fell to
    # 1 and it was picked ~99 times in a row anyway (review 2026-12-09).
    # In a fair rotation the counts are within one of each other, so this
    # is about the lowest; a newcomer or a video far behind is counted as
    # level with the least played, never far below them.
    aired = sorted(play_count(r) for r in pool if play_count(r) > 0)
    floor = aired[len(aired) // 4] if aired else 0
    # The video just before this fill (a pass boundary): not picked first.
    last_pick = [_last_feature_before(station_conf["network_name"], start_dt)]   # names it goes by

    def effective_count(row):
        return max(play_count(row), floor) + scheduled_extra.get(row["realpath"], 0)

    # Existing blocks after the start (a window that ends where they begin,
    # a replace that leaves the rest): videos are cut at the first one, not
    # laid over it (review 2026-12-09, same class as 2026-12-08's overlaps).
    wall = _next_start_at_or_after(station_conf["network_name"], start_dt)

    bumps_enabled = bool(station_conf.get("playlist_bumps_enabled"))
    try:
        bump_cadence_min = int(
            station_conf.get("playlist_bump_cadence_minutes") or 0
        )
    except (TypeError, ValueError):
        bump_cadence_min = 0
    bump_cadence_seconds = max(0, bump_cadence_min * 60)
    bumps_on = bumps_enabled and bump_cadence_seconds > 0
    # No "Bump folder" set is still bumps: the catalog then takes the
    # folder named after the channel, else the loose bumps, else the
    # Station ID, as the station form says. Before, a channel with bumps
    # switched on and no folder named got none (2026-12-11).
    bump_dir = (station_conf.get("bump_dir") or "").strip() or None

    last_bump_end = start_dt - datetime.timedelta(
        seconds=bump_cadence_seconds
    )

    cursor = start_dt
    scheduled_count = 0
    bumps_count = 0
    max_blocks = 100_000  # sanity cap
    new_blocks: list = []

    # In-flight override-pick tracking (per V2 picker contract: see
    # generator.py's analogous logic). LRU-tiebreak via the historical
    # window read below.
    override_picks_in_flight: dict = {}

    # Pre-fetch override start times in the window. Playlist's
    # variable-length cursor walk can JUMP OVER an override start
    # time (e.g. cursor=20:24, next-video=42m → cursor jumps to
    # 21:06, missing a 21:00 override). Standard's fixed
    # schedule_increment walk doesn't have this problem. Snap
    # forward when needed.
    override_starts = _collect_override_starts_in_window(
        station_conf["network_name"], start_dt, end_dt,
    )

    def _next_override_at_or_after(when):
        for s in override_starts:
            if s >= when:
                return s
        return None

    while cursor < end_dt and scheduled_count < max_blocks:
        next_ovr = _next_override_at_or_after(cursor)
        remaining_to_override: Optional[float] = None
        if next_ovr is not None and next_ovr > cursor:
            remaining_to_override = _real_seconds(cursor, next_ovr)
            if remaining_to_override <= 0:
                remaining_to_override = None

        # Override window? Looked up only where a scheduled show starts
        # (within its minute's tolerance): it was a database lookup for
        # every video (review 2026-12-09).
        override_block = _build_playlist_override_block(
            station_conf, cursor, override_picks_in_flight,
        ) if any(abs((s - cursor).total_seconds()) <= 60 for s in override_starts) else None
        if override_block is not None and wall is not None and override_block.end_time > wall:
            # A scheduled show in a gap shorter than it: it ends where the
            # next block begins (it overlapped it; review 2026-12-09).
            if wall <= cursor:
                break
            override_block.end_time = wall
        if override_block is not None:
            new_blocks.append(override_block)
            cursor = override_block.end_time
            scheduled_count += 1
            # Reset bump cadence so we don't bump immediately on
            # resume after the override.
            last_bump_end = cursor
            continue

        # Bump injection?
        if bumps_on and (
            (cursor - last_bump_end).total_seconds() >= bump_cadence_seconds
        ):
            bump = None
            try:
                if catalog and hasattr(catalog, "find_bump"):
                    # Cap the bump duration so it can't itself run past
                    # end_dt.
                    cap = _real_seconds(cursor, min(end_dt, wall) if wall else end_dt)
                    if cap > 1:
                        bump = catalog.find_bump(
                            cap, cursor, None, bump_tag=bump_dir,
                        )
            except Exception as ex:  # noqa: BLE001
                _l.debug("playlist bump lookup failed (non-fatal): %s", ex)
                from krevon.catalog_entry import (
                    MatchingContentNotFound, NoFillerContentFound,
                )
                if isinstance(ex, (MatchingContentNotFound, NoFillerContentFound)):
                    # no bumps to play: the Station ID stands in
                    # (catalog.station_id_bump, 2026-12-08)
                    from krevon.catalog import station_id_bump
                    bump = station_id_bump()
                    bump.title = "Station ID"
            if bump is not None and bump.duration > 0:
                bend = _end_after(cursor, bump.duration)
                if bend <= end_dt:
                    bblock = LiquidBlock(
                        bump, cursor, bend,
                        title=bump.title or "Bump",
                    )
                    bblock.plan = [BlockPlanEntry(
                        bump.path, 0, bump.duration,
                        content_type=getattr(bump, "content_type", "bump"),
                        media_type=getattr(bump, "media_type", "video"),
                    )]
                    new_blocks.append(bblock)
                    cursor = bend
                    last_bump_end = cursor
                    bumps_count += 1
                    scheduled_count += 1
                    continue

        # Pick from least-played cohort (random within cohort →
        # equal-distribution-over-time as min advances).
        if in_order:
            pick = ordered[next_index % len(ordered)]
            next_index += 1
        else:
            min_count = min(effective_count(r) for r in pool)
            cohort = [r for r in pool if effective_count(r) == min_count]
            if len(cohort) > 1 and last_pick[0]:
                cohort = [r for r in cohort if r["realpath"] not in last_pick[0]
                          and r.get("path") not in last_pick[0]] or cohort
            pick = random.choice(cohort)
        last_pick[0] = {pick["realpath"], pick.get("path")}

        ce = _SC._library_row_to_catalog_entry(pick, rotation)
        natural_duration_s = float(pick["duration"])

        # If an override is coming up and this video would cross its
        # start time, truncate the video so the override fires exactly
        # on schedule. Design decision (2026-05-04): an override beats
        # the scheduled content and starts exactly at its set time.
        duration_s = natural_duration_s
        if wall is not None:
            room = _real_seconds(cursor, wall)
            if room < 1:
                break
            if natural_duration_s > room and (remaining_to_override is None or room < remaining_to_override):
                remaining_to_override = room
        if (remaining_to_override is not None
                and natural_duration_s > remaining_to_override):
            duration_s = remaining_to_override
            _l.debug(
                "playlist: truncated %s from %.1fs to %.1fs to honor "
                "override at %s",
                ce.path, natural_duration_s, duration_s, next_ovr,
            )

        block_end = _end_after(cursor, duration_s)
        block = LiquidBlock(
            ce, cursor, block_end,
            title=ce.title or pick.get("title"),
        )
        # Single-entry plan with NATURAL duration for seek semantics
        # — the block's end_time reflects the (possibly-truncated)
        # air time, but the plan entry's duration is the file's full
        # natural duration so the player can mid-cut correctly.
        block.plan = [BlockPlanEntry(
            ce.path, 0, natural_duration_s,
            content_type=ce.content_type or "feature",
            media_type=getattr(ce, "media_type", "video"),
        )]
        new_blocks.append(block)
        cursor = block_end
        scheduled_extra[pick["realpath"]] = (
            scheduled_extra.get(pick["realpath"], 0) + 1
        )
        scheduled_count += 1

    if new_blocks:
        LiquidAPI.add_blocks(station_conf, new_blocks)
    _l.info(
        "playlist station %r: generated %d blocks (%d bumps) across %s → %s",
        station_conf.get("network_name"),
        scheduled_count, bumps_count,
        start_dt, cursor,
    )


def _natural_key(name: str):
    """File-name order with numbers as numbers: "2 x" before "10 x"."""
    import re
    return [(0, int(t), "") if t.isdigit() else (1, 0, t.lower())
            for t in re.split(r"(\d+)", name) if t != ""]


def _next_start_at_or_after(network_name, when: datetime.datetime) -> Optional[datetime.datetime]:
    """The start of the first block of this station at or after `when`."""
    try:
        with connect_db(LiquidIO().db_path) as conn:
            row = conn.execute(
                "SELECT min(start_time) FROM liquid_blocks WHERE station = ? AND start_time >= ?",
                (network_name, when.isoformat(sep=" "))).fetchone()
    except Exception as e:  # noqa: BLE001
        _l.debug("playlist %s: later blocks unknown: %s", network_name, e)
        return None
    if not row or not row[0]:
        return None
    try:
        return datetime.datetime.fromisoformat(str(row[0])).replace(tzinfo=None)
    except ValueError:
        return None


def _unaired_counts(network_name, pool: list) -> dict:
    """realpath -> how many times it is scheduled from now on (not aired, so
    not in the play counts yet)."""
    by_path = {}
    for r in pool:
        for key in ("realpath", "path"):
            if r.get(key):
                by_path[r[key]] = r["realpath"]
    out: dict = {}
    try:
        with connect_db(LiquidIO().db_path) as conn:
            rows = conn.execute(
                "SELECT plan_json FROM liquid_blocks WHERE station = ? AND start_time >= ?",
                (network_name, datetime.datetime.now().isoformat(sep=" "))).fetchall()
    except Exception as e:  # noqa: BLE001
        _l.debug("playlist %s: scheduled videos unknown: %s", network_name, e)
        return out
    for (plan_json,) in rows:
        try:
            plan = json.loads(plan_json or "[]")
        except (TypeError, ValueError):
            continue
        for item in plan if isinstance(plan, list) else []:
            if not isinstance(item, dict) or item.get("content_type") not in (None, "feature"):
                continue
            rp = by_path.get(item.get("path") or "")
            if rp is None and item.get("path"):
                rp = by_path.get(os.path.realpath(item["path"]))
            if rp is not None:
                out[rp] = out.get(rp, 0) + 1
    return out


def _next_in_order(network_name: str, ordered: list, before: datetime.datetime) -> int:
    """Where an in-order playlist carries on: after the last video
    scheduled before `before` (0 when none, or it isn't there any more)."""
    if not ordered:
        return 0
    try:
        with connect_db(LiquidIO().db_path) as conn:
            rows = conn.execute(
                "SELECT plan_json FROM liquid_blocks WHERE station = ? AND start_time < ? "
                "ORDER BY start_time DESC LIMIT 20",
                (network_name, before.isoformat(sep=" "))).fetchall()
    except Exception as e:  # noqa: BLE001
        _l.debug("in-order playlist %s: last scheduled video unknown: %s", network_name, e)
        return 0
    where = {}
    for i, r in enumerate(ordered):
        for key in ("realpath", "path"):
            if r.get(key):
                where[r[key]] = i
    for (plan_json,) in rows:
        try:
            plan = json.loads(plan_json or "[]")
        except (TypeError, ValueError):
            continue
        for item in reversed(plan if isinstance(plan, list) else []):
            if isinstance(item, dict) and item.get("content_type") == "feature":
                i = where.get(item.get("path")) if item.get("path") in where else None
                if i is None and item.get("path"):
                    i = where.get(os.path.realpath(item["path"]))
                if i is not None:
                    return i + 1
                if item.get("path"):
                    # The last video scheduled is gone (removed, renamed):
                    # carry on after where its name falls in the order. It
                    # went back to an earlier one, or to the first file
                    # (review 2026-12-09).
                    import bisect
                    keys = [_natural_key(os.path.basename(r.get("realpath") or r.get("path") or ""))
                            for r in ordered]
                    return bisect.bisect_right(keys, _natural_key(os.path.basename(item["path"])))
    return 0


def _collect_override_starts_in_window(
    station_name: str,
    start_dt: datetime.datetime,
    end_dt: datetime.datetime,
) -> list:
    """Walk each calendar day in [start_dt, end_dt) and collect the
    absolute datetime of every enabled override that starts in the
    window. Sorted ascending. Returns [] on any error (non-fatal:
    overrides just won't be snapped onto)."""
    starts: list = []
    try:
        from krevon.programming_io import ProgrammingIO
        prog = ProgrammingIO()
        day = start_dt.date()
        end_day = end_dt.date()
        while day <= end_day:
            at = datetime.datetime.combine(day, datetime.time(0, 0))
            # Tolerance big enough to catch any time of day on this
            # calendar date.
            day_overrides = prog.find_overrides_starting_at(
                station_name, at,
                tolerance_minutes=24 * 60,
            )
            for ov in day_overrides:
                hh_mm = ov.get("start_time") or ""
                try:
                    h, m = hh_mm.split(":")
                    ovr_dt = datetime.datetime.combine(
                        day, datetime.time(int(h), int(m)),
                    )
                except Exception:
                    continue
                if start_dt <= ovr_dt < end_dt:
                    starts.append(ovr_dt)
            day = day + datetime.timedelta(days=1)
        starts.sort()
    except Exception as ex:  # noqa: BLE001
        _l.debug("playlist override pre-fetch failed (non-fatal): %s", ex)
    return starts


def _build_playlist_override_block(
    station_conf: dict,
    current_mark: datetime.datetime,
    override_picks_in_flight: dict,
):
    """Playlist-native override block builder. Mirrors V2's standard-
    path override picker but skips `block.make_plan(catalog)` —
    playlist blocks have no commercials/bumps wrapping (those would
    need a populated catalog the playlist station typically doesn't
    have). Returns a LiquidBlock with a single-entry plan, or None
    if no override applies / picker found nothing.
    """
    try:
        from krevon.programming_io import ProgrammingIO
        from krevon.programming.picker import pick_for_slot
    except Exception as e:
        _l.debug("Programming overlay imports failed: %s", e)
        return None

    # Lookup with small tolerance — caller already snapped cursor to
    # the override start, so exact match should work; tolerance is
    # defensive.
    try:
        overrides = ProgrammingIO().find_overrides_starting_at(
            station_conf["network_name"], current_mark,
            tolerance_minutes=1,
        )
    except Exception as e:
        _l.warning(
            "Playlist override lookup failed for %s @ %s: %s",
            station_conf["network_name"], current_mark, e,
        )
        return None
    if not overrides:
        return None
    override = overrides[0]
    if override["source_type"] != "tag_pool":
        _l.warning(
            "Playlist override %d has source_type=%s; skipping",
            override["id"], override["source_type"],
        )
        return None

    duration_min = override["duration_minutes"]
    end_time = current_mark + datetime.timedelta(minutes=duration_min)
    slot_seconds = duration_min * 60

    # LRU tie-break: track in-flight picks across this generation
    # pass + seed from already-committed liquid_blocks within the
    # repeat window. Same logic V1 used (mirrored from V2's standard
    # path picker fix).
    min_days = int(override.get("min_days_between_repeats") or 7)
    recent: dict = dict(override_picks_in_flight)
    try:
        lo = (current_mark - datetime.timedelta(days=min_days)).strftime(
            "%Y-%m-%d %H:%M:%S")
        hi = (current_mark + datetime.timedelta(days=min_days)).strftime(
            "%Y-%m-%d %H:%M:%S")
        with connect_db(LiquidIO().db_path) as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT plan_json, start_time FROM liquid_blocks "
                "WHERE station = ? AND override_id IS NOT NULL "
                "AND start_time >= ? AND start_time <= ?",
                (station_conf["network_name"], lo, hi),
            )
            for (pj, start_str) in cur.fetchall():
                if not pj or not start_str:
                    continue
                try:
                    plan = json.loads(pj)
                    block_dt = datetime.datetime.fromisoformat(start_str)
                except Exception:
                    continue
                if isinstance(plan, list) and plan and isinstance(plan[0], dict):
                    p = plan[0].get("path")
                    if p:
                        prev = recent.get(p)
                        if prev is None or block_dt > prev:
                            recent[p] = block_dt
            cur.close()
    except Exception as exc:
        _l.debug("override-picks history load failed: %s", exc)

    content = pick_for_slot(
        tag_name=override["source_ref"],
        slot_duration_seconds=slot_seconds,
        when=current_mark,
        min_days_between_repeats=min_days,
        recent_picks=recent,
        station_name=station_conf.get("network_name"),
    )
    if content is not None:
        override_picks_in_flight[content.path] = current_mark
    if content is None:
        _l.warning(
            "Playlist override %d: pool '%s' produced nothing for %s",
            override["id"], override["source_ref"], current_mark,
        )
        return None

    title = override.get("label") or content.title

    block = LiquidBlock(
        content=content,
        start_time=current_mark,
        end_time=end_time,
        title=title,
        break_strategy="standard",
        break_info=None,
    )
    # Single-entry plan, same shape as a regular playlist video.
    block.plan = [BlockPlanEntry(
        content.path, 0, slot_seconds,
        content_type=getattr(content, "content_type", "feature"),
        media_type=getattr(content, "media_type", "video"),
    )]
    # Carry override metadata so put_liquid_blocks persists override_id
    # correctly (airtime_credit_agent's tag-vs-catalog dispatch + v2
    # consumers depend on this).
    block._override_id = override["id"]
    block._override_source_type = override["source_type"]
    block._override_source_ref = override["source_ref"]
    return block
