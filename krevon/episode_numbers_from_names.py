"""Season and episode numbers from a file's own name, where no lookup
will give them (2026-12-15).

An episode's season and episode number were only ever set by the TMDB
lookup. A server with no TMDB key, and any show TMDB doesn't know (home
videos, a rare series), had none: its show page had no seasons, nothing
came up next when an episode ended, and a season couldn't be marked
watched, though every file was named ``Show - S01E02``.

Here the numbers are read from the name (the parser the lookup itself
uses) for rows that are still without them and that no lookup is going
to number:

* no TMDB key is set at all, or
* the lookup has been tried for the row and found no show.

A row the lookup has not reached yet is left alone while a key is set:
other code takes "has numbers" to mean "the lookup has matched it" (a
show in file-name-title mode stamps such rows as fetched, and the lookup
then skips them for good). Only the two numbers are written. The row
stays "not looked up", so a key added later, or a show identified by
hand, numbers it properly: every way the lookup stamps a row sets both
numbers itself (to nothing, where it knows the show but not the
episode), and no row of a show that has an identity is touched here.

The episode's title is taken from the name as well when it has one
("Show - S01E02 - Pilot"), never over a title already there.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from krevon.db_util import connect_db

_log = logging.getLogger("Krevon.episode_numbers_from_names")


def fill(*, tmdb_key_set: bool, db_path: Optional[str] = None) -> Dict[str, Any]:
    """Number the show rows that have no numbers and won't get them from
    a lookup. Returns ``{"examined": n, "numbered": n}``; never raises."""
    out = {"examined": 0, "numbered": 0}
    try:
        from krevon.metadata.episode_parser import parse_episode_info
        from krevon.episode_title_match import filename_title
        if db_path is None:
            from krevon.station_manager import StationManager
            db_path = StationManager().server_conf["db_path"]
        where = (
            "category = 'shows' "
            "AND COALESCE(content_type, 'feature') = 'feature' "
            "AND season_number IS NULL AND episode_number IS NULL "
            "AND tmdb_show_id IS NULL "
            # A show that has an identity keeps its stragglers for the
            # lookup or the owner: a file of another series in its folder
            # must not take one of its episode numbers.
            "AND derived_tag NOT IN (SELECT derived_tag FROM library_entries "
            "WHERE category = 'shows' AND tmdb_show_id IS NOT NULL "
            "AND derived_tag IS NOT NULL)"
        )
        if tmdb_key_set:
            # Tried, and no show was found. Not yet tried: the lookup's.
            where += " AND metadata_fetched_at IS NOT NULL"
        with connect_db(db_path) as conn:
            rows = conn.execute(
                f"SELECT realpath, path FROM library_entries WHERE {where}").fetchall()
            for realpath, path in rows:
                out["examined"] += 1
                info = parse_episode_info(path or realpath or "")
                if info is None or info.season is None or info.episode is None:
                    continue
                # The episode's own title too, when the name carries one
                # ("Show - S01E02 - Pilot"): the list then reads "2. Pilot",
                # not "2. S01E02". Never over a title already there.
                try:
                    named = filename_title(path or realpath or "")
                except Exception:  # noqa: BLE001
                    named = None
                # The same conditions again: nothing a lookup wrote in the
                # meantime is written over.
                cur = conn.execute(
                    "UPDATE library_entries SET season_number = ?, episode_number = ?, "
                    "episode_title = COALESCE(episode_title, ?), "
                    f"updated_at = CURRENT_TIMESTAMP WHERE realpath = ? AND {where}",
                    (int(info.season), int(info.episode), named, realpath))
                out["numbered"] += cur.rowcount or 0
            conn.commit()
        if out["numbered"]:
            _log.info("Episode numbers from file names: %d of %d rows",
                      out["numbered"], out["examined"])
    except Exception as e:  # noqa: BLE001
        _log.warning("Episode numbers from file names failed: %s", e)
    return out
