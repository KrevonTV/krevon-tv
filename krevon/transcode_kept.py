"""Originals of short clips kept a day after their conversion (2026-12-07).

A conversion swaps a file only when no block on the air plays it, so a TV
never loses the file it is playing. A bump or a commercial is in nearly
every block of every station, so that moment never came and they were
never converted. A short clip (SHORT_SECONDS or less) is now swapped at
once: every schedule points at the new file, and the original stays where
it was for KEEP_HOURS (a TV playing it now, or one whose copy of the
schedule is an hour old, still finds it), then goes to the quarantine as
any swapped original does. A clip is a few megabytes: keeping it a day
costs nothing.

The originals waiting are listed in runtime/transcode_kept.json; the
conversion worker moves the ones that are due (sweep).
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import shutil
import threading
from typing import Any, Dict, List

_log = logging.getLogger("Krevon.transcode_kept")

SHORT_SECONDS = 300.0
KEEP_HOURS = 24
LIST_PATH = os.path.join("runtime", "transcode_kept.json")

_lock = threading.Lock()


def is_short(duration_s) -> bool:
    try:
        return 0 < float(duration_s) <= SHORT_SECONDS
    except (TypeError, ValueError):
        return False


def _read() -> List[Dict[str, Any]]:
    try:
        with open(LIST_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _write(items: List[Dict[str, Any]]) -> None:
    os.makedirs(os.path.dirname(LIST_PATH), exist_ok=True)
    tmp = LIST_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items, f, indent=1)
    os.replace(tmp, LIST_PATH)


def _identity(path: str) -> str:
    st = os.stat(path)
    return f"{st.st_dev}:{st.st_ino}:{st.st_size}"


def _same_file(item: dict) -> bool:
    """Is the file at the item's path still the original it noted? A file
    put at that name since (the owner replaced the clip) is not: it is
    left alone, scanned, never moved (review 2026-12-09). Items noted
    before identities were kept count as the same."""
    want = item.get("id")
    if not want:
        return True
    try:
        return _identity(item["path"]) == want
    except OSError:
        return False


def kept_paths() -> set:
    """The originals kept at their place now (the scanner leaves them out)."""
    return {i["path"] for i in _read()
            if isinstance(i, dict) and i.get("path") and _same_file(i)}


def keep(original: str, quarantine_dest: str, now: datetime.datetime | None = None) -> str:
    """Note an original kept at its place until it is due. Returns when."""
    now = now or datetime.datetime.now()
    due = (now + datetime.timedelta(hours=KEEP_HOURS)).isoformat(sep=" ", timespec="seconds")
    with _lock:
        items = [i for i in _read() if i.get("path") != original]
        item = {"path": original, "quarantine": quarantine_dest, "due": due}
        try:
            item["id"] = _identity(original)
        except OSError:
            pass
        items.append(item)
        _write(items)
    return due


def sweep(now: datetime.datetime | None = None) -> int:
    """Move the originals that are due to the quarantine. Returns how many
    moved. One that is gone already is just forgotten; one that can't be
    moved now is tried again next time."""
    now_s = (now or datetime.datetime.now()).isoformat(sep=" ", timespec="seconds")
    moved = 0
    with _lock:
        items = _read()
        if not items:
            return 0
        left = []
        for i in items:
            path, dest = i.get("path"), i.get("quarantine")
            if not path or not dest:
                continue
            if (i.get("due") or "") > now_s:
                left.append(i)
                continue
            if not os.path.exists(path):
                continue
            if not _same_file(i):
                _log.info("kept original %s was replaced; the new file stays", path)
                continue
            try:
                # The name may have been taken since it was noted (another
                # original of the same name set aside that day): a free one.
                stem, ext = os.path.splitext(dest)
                n = 2
                while os.path.lexists(dest):
                    dest = f"{stem} ({n}){ext}"
                    n += 1
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                shutil.move(path, dest)
                moved += 1
            except (OSError, shutil.Error) as e:
                _log.info("kept original %s not moved yet: %s", path, e)
                left.append(i)
        if len(left) != len(items):
            _write(left)
    if moved:
        _log.info("moved %d converted clips' originals to the quarantine", moved)
    return moved
