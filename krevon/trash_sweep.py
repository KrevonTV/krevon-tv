"""The server empties its own .Trash (2026-12-09).

Everything the server takes out of the library goes to .Trash first
(retired files, swapped originals, subtitles replaced, folder leftovers,
discarded uploads), so a mistake can be put back. Nobody empties it by
hand: on one server it had reached 89 GB in a year. A file is deleted
RETENTION_DAYS after it was first seen in .Trash.

A move keeps a file's dates, so a file's own times don't say when it
arrived. The first night a file is seen in .Trash is noted in
runtime/trash_seen.json; its days are counted from then. (Files already
there when this came in get the full RETENTION_DAYS from that night.)

Only regular files and links strictly inside a .Trash folder are removed,
never through a link; folders left empty go too (.Trash itself stays).
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import threading
from typing import Any, Dict, List, Optional

_log = logging.getLogger("Krevon.trash_sweep")

RETENTION_DAYS = 30
TRASH = ".Trash"
SEEN_PATH = os.path.join("runtime", "trash_seen.json")

_lock = threading.Lock()


def _read_seen() -> Dict[str, list]:
    """{path: [first night seen, the file's identity]}."""
    try:
        with open(SEEN_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    out = {}
    for k, v in (data.items() if isinstance(data, dict) else []):
        if isinstance(v, str):
            v = [v, ""]                    # the first version kept the day only
        if isinstance(k, str) and isinstance(v, list) and len(v) == 2:
            out[k] = v
    return out


def _identity(path: str) -> str:
    """Which file this is (a move keeps it; another file at the same
    name has another): a file restored and a different one put at its
    name later got the first one's arrival, and went after a day
    (review 2026-12-09)."""
    st = os.lstat(path)
    return f"{st.st_dev}:{st.st_ino}:{st.st_size}"


def _write_seen(seen: Dict[str, str]) -> None:
    os.makedirs(os.path.dirname(SEEN_PATH), exist_ok=True)
    tmp = SEEN_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(seen, f, indent=0, sort_keys=True)
    os.replace(tmp, SEEN_PATH)


def _trash_dirs(roots: Optional[List[str]]) -> List[str]:
    if roots is None:
        from krevon.media_path import trash_folders
        roots = trash_folders()
    out = []
    for root in roots:
        t = os.path.join(os.path.realpath(root), TRASH)
        if os.path.isdir(t) and not os.path.islink(t):
            out.append(t)
    return out


def _inside(path: str, trash: str) -> bool:
    """`path`'s folder resolves to `trash` or below it (no link out)."""
    parent = os.path.realpath(os.path.dirname(path))
    return parent == trash or parent.startswith(trash + os.sep)


def run(roots: Optional[List[str]] = None,
        today: Optional[datetime.date] = None,
        apply: bool = True) -> Dict[str, Any]:
    """Note new arrivals, delete what has been in .Trash RETENTION_DAYS
    or more. Returns counts (and bytes freed)."""
    today = today or datetime.date.today()
    cutoff = (today - datetime.timedelta(days=RETENTION_DAYS)).isoformat()
    today_s = today.isoformat()
    deleted = deleted_bytes = waiting = failed = 0
    with _lock:
        seen = _read_seen()
        present: Dict[str, str] = {}
        for trash in _trash_dirs(roots):
            for dirpath, dirnames, filenames in os.walk(trash, topdown=False):
                for name in filenames:
                    p = os.path.join(dirpath, name)
                    if not _inside(p, trash):
                        continue
                    try:
                        ident = _identity(p)
                    except OSError:
                        continue
                    day, known = seen.get(p, [today_s, ident])
                    if known and known != ident:
                        day = today_s          # another file at this name: it arrives today
                    first = day
                    if first > cutoff:
                        present[p] = [first, ident]
                        waiting += 1
                        continue
                    if not apply:
                        present[p] = [first, ident]
                        deleted += 1
                        continue
                    try:
                        size = os.lstat(p).st_size
                        os.remove(p)       # a link: the link, not its target
                        deleted += 1
                        deleted_bytes += size
                    except OSError as e:
                        _log.info("trash: could not delete %s: %s", p, e)
                        present[p] = [first, ident]
                        failed += 1
                if apply and dirpath != trash:
                    try:
                        if not os.listdir(dirpath):
                            os.rmdir(dirpath)
                    except OSError:
                        pass
        if apply or present != seen:
            _write_seen(present)
    res = {"retention_days": RETENTION_DAYS, "deleted_count": deleted,
           "deleted_bytes": deleted_bytes, "waiting": waiting,
           "failed": failed, "applied": apply}
    if deleted and apply:
        _log.info("trash: deleted %d file(s) (%.1f GB) after %d days",
                  deleted, deleted_bytes / 1e9, RETENTION_DAYS)
    return res


def nightly() -> Dict[str, Any]:
    """What the nightly task does: empty .Trash of what has been there
    long enough, then remove the transcripts of files that are gone for
    good (a file deleted from .Trash can no longer be put back, and its
    transcript was kept only for that: krevon/transcripts.py). One
    switch for both: with it off the server deletes nothing by itself."""
    res = run()
    try:
        from krevon import transcripts
        res["transcripts"] = transcripts.sweep_leftovers()
    except Exception as e:  # noqa: BLE001
        _log.info("trash: transcripts of gone files not looked at: %s", e)
    return res


def register_housekeeping_tasks() -> None:
    """Every night, like the conversions' quarantine (03:15)."""
    from krevon import housekeeping_io, housekeeping_registry
    housekeeping_registry.register("trash_sweep", nightly)
    housekeeping_io.upsert_task(
        "trash_sweep",
        schedule_kind="daily_at",
        schedule_value="03:25",
        enabled=True,
    )
