"""Which episode a file really is, said by its owner (2026-12-13).

A file is filed by the number in its name, and takes the title TMDB has
for that number. That goes wrong whenever a source counts differently
from TMDB: Metalocalypse season 2 arrived as 18 files, its two
double-length stories each one file (E16 "Snakes N Barrels II", E17
"Black Fire Upon Us"), where TMDB lists 20 halves. Filed by number, the
finale became "Snakes N' Barrels II (2)", and the show's page had no way
to say otherwise: the pieces existed (a file that holds several episodes,
episode_segments; renaming a file to its true number, episode_renumber;
Incoming's "this episode, through that one"), but only before a file was
filed, or from a script.

This is that, for a file already in the library: its owner picks the
episode it is, and the last one it holds when it holds more than one.
The file is renamed on disk to say so (the golden rule: a fresh import
of the same files gives the same result), its title and description
follow, and it is remembered so a refresh doesn't undo it.

    choices(show_tag, realpath)            what the picker shows
    set_identity(show_tag, realpath, first, last=None)

It stays inside the file's season, and never takes an episode another
file holds: that one is fixed first, so nothing is ever two things.
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
from typing import Any, Dict, List, Optional

_log = logging.getLogger("Krevon.episode_identity")

# The most episodes one file may be said to hold.
MAX_HELD = 6

_RANGE = re.compile(r"([Ss]\d{1,2}[ ._\-]?[Ee])(\d{2,3})(?:-[Ee]?\d{2,3})+")


class Problem(Exception):
    """Something its owner can act on: the words are shown as they are."""


def own_title(realpath: str) -> str:
    """The title the file carries inside itself, "" when it has none. A
    hint only: it is what gave Metalocalypse's finale away."""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format_tags=title",
             "-of", "default=noprint_wrappers=1:nokey=1", realpath],
            capture_output=True, text=True, timeout=15).stdout
        return (out or "").strip().splitlines()[0][:160] if (out or "").strip() else ""
    except Exception:  # noqa: BLE001
        return ""


def _row(conn, show_tag: str, realpath: str) -> Dict[str, Any]:
    r = conn.execute(
        "SELECT realpath, season_number, episode_number, episode_title, "
        "tmdb_show_id, duration FROM library_entries WHERE realpath = ? "
        "AND derived_tag = ? AND category = 'shows'",
        (realpath, show_tag)).fetchone()
    if not r:
        raise Problem("That file isn't one of this show's episodes any more. Reload the page.")
    row = dict(r)
    if row["season_number"] is None or row["episode_number"] is None:
        raise Problem("This file has no season and episode number yet, so there is nothing to change it from.")
    if not row["tmdb_show_id"]:
        raise Problem("This show isn't matched to TMDB yet. Match the show first, then say which episode this is.")
    return row


def _season(conn, row: Dict[str, Any]) -> Dict[int, Dict[str, Any]]:
    from krevon.content_verify import _season_episodes
    try:
        eps = _season_episodes(conn, int(row["tmdb_show_id"]), int(row["season_number"])) or []
    except Exception as e:  # noqa: BLE001
        raise Problem(f"TMDB's list of this season couldn't be read just now ({type(e).__name__}). Try again in a moment.")
    if not eps:
        raise Problem("TMDB has no episodes for this season, so there is nothing to pick from.")
    return {int(e["episode"]): e for e in eps if e.get("episode") is not None}


def _held(conn, show_tag: str, season: int) -> Dict[str, List[int]]:
    """Every file of the season and the episodes it holds: its segments
    in this season when it has them, else its own number."""
    from krevon import episode_segments as es
    out: Dict[str, List[int]] = {}
    for r in conn.execute(
            "SELECT realpath, episode_number FROM library_entries WHERE derived_tag = ? "
            "AND season_number = ? AND category = 'shows'", (show_tag, season)):
        segs = [e for s, e in es.get(conn, r["realpath"]) if s == int(season)]
        if segs:
            out[r["realpath"]] = segs
        elif r["episode_number"] is not None:
            out[r["realpath"]] = [int(r["episode_number"])]
    return out


def choices(show_tag: str, realpath: str) -> Dict[str, Any]:
    """For the picker: the season as TMDB lists it, which file holds each
    episode now, and what this file calls itself."""
    from krevon.content_verify import _conn
    from krevon.episode_renumber import _is_locked
    conn = _conn()
    try:
        row = _row(conn, show_tag, realpath)
        season = int(row["season_number"])
        tmdb = _season(conn, row)
        held = _held(conn, show_tag, season)
    finally:
        conn.close()
    by: Dict[int, str] = {}
    for rp, eps in held.items():
        if rp != realpath:
            for e in eps:
                by.setdefault(e, os.path.basename(rp))
    mine = held.get(realpath) or [int(row["episode_number"])]
    return {
        "season": season,
        "file": os.path.basename(realpath),
        "own_title": own_title(realpath),
        "minutes": round(float(row["duration"] or 0) / 60) or None,
        "is_now": [min(mine), max(mine)],
        "max_held": MAX_HELD,
        "locked": bool(_is_locked(show_tag, season)),
        "episodes": [{"episode": n, "name": e.get("name") or "",
                      "held_by": by.get(n), "mine": n in mine}
                     for n, e in sorted(tmdb.items())],
    }


def _range_name(basename: str, season: int, first: int, last: int, title: Optional[str]) -> Optional[str]:
    """The file's name with the standard several-episode token
    ("S02E19-E20", what Kodi, Plex and Jellyfin read), its own prefix
    and separator kept."""
    from krevon.episode_rename import _fitted_title
    from krevon.episode_renumber import _SE
    stem, ext = os.path.splitext(basename)
    m = _SE.search(stem)
    if not m:
        return None
    width = max(2, len(m.group(5)))
    token = (f"{m.group(1)}{season:02d}{m.group(3)}{m.group(4)}{first:0{width}d}"
             f"-{m.group(4)}{last:0{width}d}")
    name = stem[:m.start()] + token
    fitted = _fitted_title(title, name + " - " + ext) if title else ""
    if fitted:
        name += " - " + fitted
    return name + ext


def set_identity(show_tag: str, realpath: str, first: int,
                 last: Optional[int] = None) -> Dict[str, Any]:
    """This file is episode `first` of its season, through `last` when it
    holds more than one. Renames it, and its records follow."""
    try:
        return _set_identity(show_tag, realpath, first, last)
    except OSError as e:
        # The disk said no: on Windows a file that is playing (or open in
        # another program) can't be renamed; a share may be read-only.
        # The renumber tool has already put back what it had moved; a
        # rename that failed after the number was changed leaves the
        # number changed, so the page is the place to look.
        _log.info("episode_identity: %s could not be renamed: %s", os.path.basename(realpath), e)
        raise Problem("The file couldn't be renamed just now"
                      + (": it is in use (playing on a TV, or open in another program). "
                         if isinstance(e, PermissionError) else f" ({e.strerror or type(e).__name__}). ")
                      + "Reload the page to see what it is now, and try again in a moment.")


def _set_identity(show_tag: str, realpath: str, first: int,
                  last: Optional[int] = None) -> Dict[str, Any]:
    from krevon import episode_nfo, episode_renumber, episode_segments as es
    from krevon.content_verify import _conn

    first = int(first)
    last = int(last) if last else first
    if last < first:
        raise Problem("The last episode it holds can't come before the first.")
    if last - first + 1 > MAX_HELD:
        raise Problem(f"One file can be said to hold {MAX_HELD} episodes at most.")
    conn = _conn()
    try:
        row = _row(conn, show_tag, realpath)
        season = int(row["season_number"])
        tmdb = _season(conn, row)
        held = _held(conn, show_tag, season)
    finally:
        conn.close()
    if episode_renumber._is_locked(show_tag, season):
        raise Problem("This season's numbering is locked as yours (its filenames are the truth), "
                      "so files in it aren't renamed. Unlock it first if you want this changed.")
    want = list(range(first, last + 1))
    for n in want:
        if n not in tmdb:
            raise Problem(f"TMDB has no episode {n} in season {season}.")
    for rp, eps in held.items():
        if rp == realpath:
            continue
        clash = sorted(set(eps) & set(want))
        if clash:
            raise Problem(f"Episode {clash[0]} is {os.path.basename(rp)} at the moment. "
                          "Say which episode that file really is first, then come back to this one.")

    was = sorted(held.get(realpath) or [int(row["episode_number"])])
    path = realpath
    # 1. Its number. The renumber tool renames it to the episode's own
    #    name and carries every record (sequences, plans, stills, pins).
    if first != int(row["episode_number"]):
        # What it held before no longer says anything about it.
        c = es._conn()
        try:
            es.set_segments(c, path, [])
            c.execute("DELETE FROM episode_pins WHERE path = ? AND source = 'segments'", (path,))
            c.commit()
        except Exception:  # noqa: BLE001 — no pins table yet
            c.rollback()
        finally:
            c.close()
        r = episode_renumber.apply(show_tag, season, {path: first})
        if r.get("locked"):
            raise Problem("This season's numbering is locked as yours, so files in it aren't renamed.")
        if r.get("clashes"):
            n, files = sorted(r["clashes"].items())[0]
            raise Problem(f"Episode {n} is claimed by more than one file ({', '.join(files)}). "
                          "Say which episode each of those really is first.")
        if r.get("error"):
            raise Problem(f"The file couldn't be renamed: {r['error']}.")
        c = es._conn()
        try:
            moved = c.execute(
                "SELECT realpath FROM library_entries WHERE derived_tag = ? AND season_number = ? "
                "AND episode_number = ? AND category = 'shows'", (show_tag, season, first)).fetchall()
            if len(moved) == 1:
                path = moved[0][0]
            else:
                # Its name already said so (nothing to rename): the number follows.
                t = tmdb[first]
                c.execute(
                    "UPDATE library_entries SET episode_number = ?, episode_title = ?, title = ?, "
                    "episode_overview = ?, episode_air_date = ?, updated_at = CURRENT_TIMESTAMP "
                    "WHERE realpath = ?",
                    (first, t.get("name"), t.get("name"), t.get("overview") or None,
                     t.get("air_date") or None, path))
                c.commit()
        finally:
            c.close()

    # 2. Its name: the standard several-episode token when it holds more
    #    than one, a single number when it holds one.
    base = os.path.basename(path)
    if last > first:
        title = es.combine([tmdb[n] for n in want])["episode_title"]
        new = _range_name(base, season, first, last, title)
    else:
        title = tmdb[first].get("name")
        # A name that still says several episodes is put back to one.
        new = (episode_renumber._new_name(_RANGE.sub(r"\g<1>\g<2>", base), season, first, title)
               if _RANGE.search(base) else None)
    if new and new != base:
        target = os.path.join(os.path.dirname(path), new)
        if os.path.lexists(target):
            raise Problem(f"There is already a file named {new} beside it.")
        episode_renumber._move_file(show_tag, path, target)
        path = target

    # 3. What it holds, written against the name it has now.
    pool = [{**e, "season": season, "episode": n} for n, e in tmdb.items()]
    c = es._conn()
    try:
        if last > first:
            es.set_segments(c, path, [(season, n) for n in want])
            c.commit()
        else:
            # One episode: nothing of a several-episode file is left.
            es.set_segments(c, path, [])
            try:
                c.execute("DELETE FROM episode_pins WHERE path = ? AND source = 'segments'", (path,))
            except Exception:  # noqa: BLE001 — no pins table yet
                pass
            t = tmdb[first]
            c.execute(
                "UPDATE library_entries SET episode_title = ?, title = ?, episode_overview = ?, "
                "episode_air_date = ?, metadata_source = 'tmdb', updated_at = CURRENT_TIMESTAMP "
                "WHERE realpath = ?",
                (t.get("name"), t.get("name"), t.get("overview") or None, t.get("air_date") or None, path))
            c.commit()
    finally:
        c.close()
    if last > first:
        es.apply(path, pool, int(row["tmdb_show_id"]))      # title, description, pin, .nfo
    else:
        # The .nfo Krevon wrote for it as a several-episode file would go
        # on saying so (to Kodi, Jellyfin, and a fresh import): its name
        # is the truth now, so that file goes. One somebody else wrote
        # is theirs and stays.
        try:
            n = episode_nfo.read_nfo(path)
            if n and n.get("ours"):
                os.remove(episode_nfo.nfo_path(path))
            episode_nfo.sync(realpath=path)
        except Exception as e:  # noqa: BLE001
            _log.info("episode_identity: .nfo for %s: %s", os.path.basename(path), e)
    _log.info("episode_identity: %s S%02d: %s was E%s, is E%s",
              show_tag, season, os.path.basename(path),
              "-".join(f"{n:02d}" for n in (was[0], was[-1])) if len(was) > 1 else f"{was[0]:02d}",
              f"{first:02d}-{last:02d}" if last > first else f"{first:02d}")
    return {"ok": True, "file": os.path.basename(path), "realpath": path,
            "season": season, "first": first, "last": last, "title": title}
