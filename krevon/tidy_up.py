"""Leftovers: records the server still keeps about things that are gone
(2026-12-14).

A library that has been scanned, renamed and re-identified for months
keeps records nothing reads any more: a show's first record from before
TMDB knew it (one server had 136 of them beside its 203 shows), play
counts and checks of files that were deleted, what was looked up about a
show that left. Nothing removed them, and nothing showed them.

`find` lists them by kind, with what would go, and `clear` removes one
kind's. Only database records go: no file is touched, and nothing about a
file or a show the library still has. Library Admin, Health shows the list
and asks before clearing (krevon/server/api/library_health.py).

Each kind is careful in its own way:

- A show's record is a leftover only when the library, as it is now, would
  not make it again (krevon/library_io.py show_identity_plan), and when a
  tag that names it can be pointed at the record that replaced it.
- A file counts as gone only when the library has no entry for it AND it
  is not on disk AND the folder it would be in can be reached (an
  unmounted drive makes every file on it look gone; krevon/
  catalog_prune.py). A table more than half of which looks gone, past a
  few, is left alone and said so.
- What was looked up about a show goes only when the library has shows
  at all and none of its episodes is that show's.
"""
from __future__ import annotations

import logging
import os
import sqlite3
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

_log = logging.getLogger("Krevon.tidy_up")

# What a kind lists of what would go (the count is always the whole).
SAMPLE = 200
BATCH = 500
# A table with more rows than this that looks more than half gone is left
# alone (a drive problem, or a table keyed in a way this doesn't know).
FEW = 20

# Per-file records that are only bookkeeping or a check's result: made
# again if the file ever came back. (table, the column that holds the
# file's path). Left out on purpose: transcripts, break points and
# subtitle translations (hours of work), and the commercials' tables
# (they hold what a person decided).
FILE_TABLES: Tuple[Tuple[str, str], ...] = (
    ("station_rotation", "realpath"),
    ("station_first_aired", "realpath"),
    ("decode_checks", "realpath"),
    ("media_segments", "path"),
    ("media_segments_scan", "path"),
    ("content_verify", "path"),
    ("subtitle_rejects", "path"),
)
# What was looked up about a show: (table, column, what the column holds).
SHOW_TABLES: Tuple[Tuple[str, str, str], ...] = (
    ("show_genre_class", "derived_tag", "tag"),
    ("genre_signals", "tmdb_show_id", "tmdb"),
    ("content_verify_seasons", "tmdb_show_id", "tmdb"),
)


def _has(cx, table: str) -> bool:
    return cx.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


# ---------------------------------------------------------------------------
# Shows
# ---------------------------------------------------------------------------

def _show_leftovers(cx, plan: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:
    """(the leftover show records, {leftover id: the record a tag naming it
    is pointed at}). `plan`: the records the library would make today."""
    if not plan or not _has(cx, "library_shows"):
        return [], {}
    keys = {p["fallback_key"] for p in plan}
    by_folder = {p["folder_id"]: p for p in plan}
    planned_tmdb = {p["tmdb_show_id"] for p in plan if p["tmdb_show_id"] is not None}
    names = ("id", "tmdb_show_id", "display_show_title", "primary_folder_id", "fallback_key")
    rows = [dict(zip(names, r)) for r in cx.execute(f"SELECT {', '.join(names)} FROM library_shows")]
    by_tmdb = {r["tmdb_show_id"]: r["id"] for r in rows if r["tmdb_show_id"] is not None}
    named: Set[str] = set()
    if _has(cx, "global_tag_membership_rules"):
        named = {str(r[0]) for r in cx.execute(
            "SELECT DISTINCT ref_value FROM global_tag_membership_rules WHERE rule_type = 'show_ref'")}
    out, moves = [], {}
    for r in rows:
        if r["fallback_key"] in keys or (r["tmdb_show_id"] is not None and r["tmdb_show_id"] in planned_tmdb):
            continue                                    # the library makes this one
        now = by_folder.get(r["primary_folder_id"])
        twin = by_tmdb.get(now["tmdb_show_id"]) if now and now["tmdb_show_id"] is not None else None
        if now is not None and twin is None:
            # Its folder's show has no record of its own yet: the next scan
            # turns this one into it.
            continue
        if r["id"] in named:
            if twin is None:
                continue                                # a tag names it and nothing replaces it: kept
            moves[r["id"]] = twin
        why = ("an older record: the library has this show under TMDB now" if twin
               else "its folder is no longer in the library")
        out.append({"id": r["id"], "label": f"{r['display_show_title']}: {why}"})
    out.sort(key=lambda x: x["label"].lower())
    return out, moves


def _clear_shows(cx, found: List[Dict[str, Any]], moves: Dict[str, str]) -> int:
    for old, new in moves.items():
        cx.execute("UPDATE global_tag_membership_rules SET ref_value = ? "
                   "WHERE rule_type = 'show_ref' AND ref_value = ?", (new, old))
    ids = [f["id"] for f in found]
    for k in range(0, len(ids), BATCH):
        chunk = ids[k:k + BATCH]
        cx.execute(f"DELETE FROM library_shows WHERE id IN ({','.join('?' * len(chunk))})", chunk)
    return len(ids)


# ---------------------------------------------------------------------------
# Files that are gone
# ---------------------------------------------------------------------------

class _Disk:
    """Whether a file is gone for good: not on disk, in a folder that can
    be reached. A folder is listed once."""

    def __init__(self) -> None:
        self._names: Dict[str, Optional[Set[str]]] = {}
        self._reach: Dict[str, bool] = {}
        self._gone: Dict[str, bool] = {}

    def gone(self, path: str) -> bool:
        if path in self._gone:
            return self._gone[path]
        self._gone[path] = out = self._look(path)
        return out

    def _look(self, path: str) -> bool:
        if not path or not os.path.isabs(path):
            return False                                # not a place on disk this can check
        folder, name = os.path.split(path)
        if folder not in self._names:
            try:
                with os.scandir(folder) as it:
                    self._names[folder] = {e.name for e in it}
            except OSError:
                self._names[folder] = None
        names = self._names[folder]
        if names:
            return name not in names
        if names is not None:
            return False                                # an empty folder: a drive that is not mounted
        from krevon.catalog_prune import _reachable_dir
        return _reachable_dir(path, self._reach)


def _file_leftovers(cx, disk: _Disk) -> Tuple[Dict[str, List[str]], List[str]]:
    """({table: [the paths whose rows would go]}, the tables left alone)."""
    have: Set[str] = set()
    for col in ("realpath", "path"):
        have |= {r[0] for r in cx.execute(f"SELECT {col} FROM library_entries WHERE {col} IS NOT NULL")}
    out: Dict[str, List[str]] = {}
    held: List[str] = []
    for table, col in FILE_TABLES:
        if not _has(cx, table):
            continue
        paths = [r[0] for r in cx.execute(f"SELECT DISTINCT {col} FROM {table} WHERE {col} IS NOT NULL")]
        gone = [p for p in paths if p not in have and disk.gone(p)]
        if len(gone) > FEW and len(gone) * 2 > len(paths):
            held.append(table)
            continue
        if gone:
            out[table] = gone
    return out, held


def _clear_files(cx, found: Dict[str, List[str]]) -> int:
    n = 0
    cols = dict(FILE_TABLES)
    for table, paths in found.items():
        for k in range(0, len(paths), BATCH):
            chunk = paths[k:k + BATCH]
            n += cx.execute(f"DELETE FROM {table} WHERE {cols[table]} IN ({','.join('?' * len(chunk))})",
                            chunk).rowcount or 0
    return n


# ---------------------------------------------------------------------------
# What was looked up about shows that left
# ---------------------------------------------------------------------------

def _show_fact_leftovers(cx) -> Dict[str, List[Any]]:
    tags = {r[0] for r in cx.execute(
        "SELECT DISTINCT derived_tag FROM library_entries WHERE category = 'shows' AND derived_tag IS NOT NULL")}
    tmdb = {r[0] for r in cx.execute(
        "SELECT DISTINCT tmdb_show_id FROM library_entries WHERE tmdb_show_id IS NOT NULL")}
    if not tags:
        return {}                                       # no shows at all: not a library to judge by
    out: Dict[str, List[Any]] = {}
    for table, col, what in SHOW_TABLES:
        if not _has(cx, table):
            continue
        have = tags if what == "tag" else tmdb
        keys = [r[0] for r in cx.execute(f"SELECT DISTINCT {col} FROM {table} WHERE {col} IS NOT NULL")]
        gone = [k for k in keys if k not in have]
        if gone and not (len(gone) > FEW and len(gone) * 2 > len(keys)):
            out[table] = gone
    return out


def _clear_show_facts(cx, found: Dict[str, List[Any]]) -> int:
    n = 0
    cols = {t: c for t, c, _ in SHOW_TABLES}
    for table, keys in found.items():
        for k in range(0, len(keys), BATCH):
            chunk = keys[k:k + BATCH]
            n += cx.execute(f"DELETE FROM {table} WHERE {cols[table]} IN ({','.join('?' * len(chunk))})",
                            chunk).rowcount or 0
    return n


# ---------------------------------------------------------------------------
# The list, and clearing a kind
# ---------------------------------------------------------------------------

_NAMES = {
    "station_rotation": "play counts", "station_first_aired": "first-aired dates",
    "decode_checks": "plays-to-the-end checks", "media_segments": "intros and credits found",
    "media_segments_scan": "intro and credits scans", "content_verify": "episode checks",
    "subtitle_rejects": "subtitles turned down", "show_genre_class": "kinds of show worked out",
    "genre_signals": "genres looked up", "content_verify_seasons": "season lists looked up",
}


def _count_rows(cx, table: str, col: str, keys: List[Any]) -> int:
    n = 0
    for k in range(0, len(keys), BATCH):
        chunk = keys[k:k + BATCH]
        n += cx.execute(f"SELECT COUNT(*) FROM {table} WHERE {col} IN ({','.join('?' * len(chunk))})",
                        chunk).fetchone()[0]
    return int(n)


def _look(cx, plan: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Every kind as it is now: what `find` shows, and what `clear` uses
    (under "_found")."""
    out: Dict[str, Dict[str, Any]] = {}

    shows, moves = _show_leftovers(cx, plan)
    out["shows"] = {
        "key": "shows", "title": "Show records the library no longer uses",
        "about": "A show keeps a record of its own. One made before TMDB knew the show, or for a folder that "
                 "has since gone, stays behind and nothing reads it.",
        "count": len(shows), "sample": [s["label"] for s in shows[:SAMPLE]], "held": [],
        "_found": (shows, moves)}

    cols = dict(FILE_TABLES)
    files, held = _file_leftovers(cx, _Disk())
    counts = {t: _count_rows(cx, t, cols[t], p) for t, p in files.items()}
    sample = sorted({p for paths in files.values() for p in paths})[:SAMPLE]
    out["files"] = {
        "key": "files", "title": "Records about files that are gone",
        "about": "Play counts, first-aired dates and checks kept for files that are no longer in the library "
                 "and no longer on disk. Transcripts, break points and translations are kept.",
        "count": sum(counts.values()), "sample": sample,
        "parts": [{"what": _NAMES[t], "count": counts[t]} for t in files],
        "held": [_NAMES[t] for t in held], "_found": files}

    facts = _show_fact_leftovers(cx)
    fcols = {t: c for t, c, _ in SHOW_TABLES}
    fcounts = {t: _count_rows(cx, t, fcols[t], k) for t, k in facts.items()}
    out["show_facts"] = {
        "key": "show_facts", "title": "What was looked up about shows that left",
        "about": "Genres and season lists fetched for shows the library no longer has.",
        "count": sum(fcounts.values()),
        "sample": sorted({str(k) for t, keys in facts.items() for k in keys})[:SAMPLE],
        "parts": [{"what": _NAMES[t], "count": fcounts[t]} for t in facts],
        "held": [], "_found": facts}
    return out


_CLEAR: Dict[str, Callable[..., int]] = {
    "shows": lambda cx, found: _clear_shows(cx, *found),
    "files": _clear_files,
    "show_facts": _clear_show_facts,
}


def _plan(db_path: str) -> List[Dict[str, Any]]:
    from krevon.library_io import LibraryIO
    io = LibraryIO.__new__(LibraryIO)
    io.db_path = db_path
    return io.show_identity_plan()


def find(db_path: str) -> List[Dict[str, Any]]:
    """Every kind of leftover: {key, title, about, count, sample, parts?,
    held}. `held`: what was left alone because too much of it looked gone
    (a drive that is not there)."""
    from krevon.db_util import connect_db
    plan = _plan(db_path)
    with connect_db(db_path) as cx:
        if not _has(cx, "library_entries"):
            return []
        kinds = _look(cx, plan)
    return [{k: v for k, v in kind.items() if not k.startswith("_")} for kind in kinds.values()]


class Changed(Exception):
    """What would go is not what was shown: look again."""


def clear(db_path: str, key: str, expect: Optional[int] = None, by: str = "") -> int:
    """Remove one kind's leftovers, as they are now; how many records went.
    `expect`: the count the person was shown; a different count now is
    Changed, and nothing is removed."""
    from krevon.db_util import connect_db
    if key not in _CLEAR:
        raise KeyError(key)
    plan = _plan(db_path)
    with connect_db(db_path) as cx:
        if not _has(cx, "library_entries"):
            return 0
        kind = _look(cx, plan)[key]
        if expect is not None and int(expect) != kind["count"]:
            raise Changed(f"{kind['count']} now, {int(expect)} shown")
        try:
            n = _CLEAR[key](cx, kind["_found"])
            cx.commit()
        except sqlite3.Error:
            cx.rollback()
            raise
    if n:
        _log.info("tidy up: %d %s cleared%s", n, kind["title"].lower(), f" by {by}" if by else "")
    return int(n)
