"""What the library scan held back from removing (2026-12-09).

A scan that finds a large share of a category's files gone keeps their
library entries: an unplugged drive looks just like a mass deletion, and
removing them would lose the files' history, sequences and schedule
places. But someone who really deleted that much (rebuilding their music)
had no way to say so: the portal only said "0 removed".

Now the scan notes, per category, how many it held back and a few of the
missing files (runtime/prune_held.json); the Library page shows them with
"They were deleted: remove them", which scans that category again allowed
to remove them. A later scan that removes them, or finds them back, clears
the note.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Any, Dict, List

_log = logging.getLogger("Krevon.prune_held")

PATH = os.path.join("runtime", "prune_held.json")
SAMPLE = 8
_lock = threading.Lock()


def load() -> Dict[str, Dict[str, Any]]:
    try:
        with open(PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data: Dict[str, Dict[str, Any]]) -> None:
    if not data:
        try:
            os.remove(PATH)
        except FileNotFoundError:
            pass
        return
    os.makedirs(os.path.dirname(PATH) or ".", exist_ok=True)
    tmp = PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, PATH)


def note(held: Dict[str, List[str]], totals: Dict[str, int]) -> None:
    """The scan kept these categories' missing files (category -> paths)."""
    if not held:
        return
    with _lock:
        data = load()
        for cat, paths in held.items():
            data[cat] = {"count": len(paths), "total": int(totals.get(cat) or 0),
                         "sample": sorted(paths)[:SAMPLE], "at": time.time()}
        try:
            _save(data)
        except OSError as e:
            _log.info("could not note the held-back files: %s", e)


def clear(categories: List[str]) -> None:
    """These categories were pruned as they should be (or had nothing
    missing): nothing is held back for them any more."""
    with _lock:
        data = load()
        if not any(c in data for c in categories):
            return
        for c in categories:
            data.pop(c, None)
        try:
            _save(data)
        except OSError as e:
            _log.info("could not clear the held-back note: %s", e)
