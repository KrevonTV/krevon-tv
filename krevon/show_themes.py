"""A show's theme music (2026-12-13).

A `theme.mp3` at the top of a show's own folder, next to its season
folders (the name and place Plex and others use; a tool of the owner's
puts them there, and anyone can by hand), is that show's theme. It is
not an episode and not a song: the library never takes it in. The TVs
play it quietly, on a loop, while the show's own page is open, fading in
at the start and out at the end of each time through.

Two switches, both on unless turned off: the server's (Features, under
TV Shows: off, no TV is given a theme), and each TV's own ("Theme music
on TV Shows": its Settings, or the server's TVs page).

Themes come from anywhere, at very different levels (the first 190 here
ran from -26 to -7 LUFS: one barely heard, another over the talking, at
the same setting). Each is measured once, when a TV first asks, and the
TV plays it `gain` dB louder or quieter, towards TARGET_LUFS.

    is_theme_file(name)     a name the scanner leaves alone
    path(tag)               the show's theme file, or None
    gain(tag)               how much louder (dB) to play it, or None
    on()                    the server's switch
"""
from __future__ import annotations

import logging
import os
import threading
from typing import Dict, Optional, Tuple

_log = logging.getLogger("Krevon.show_themes")

THEME_NAME = "theme.mp3"
# What the owner's tool writes while it is saving one, renamed when done.
PARTIAL_NAME = ".theme.mp3.partial"
FEATURE = "theme_music"
# The per-TV setting (krevon/tv_settings.py).
TV_SETTING = "theme_music_enabled"
# The level every theme is played towards: where a typical one already
# is, so those play as they did and the outliers come to them.
TARGET_LUFS = -14.0
MAX_CUT_DB = 12.0
# A TV plays a theme at about a fifth of full, so there is room above:
# 10 dB up is still under full.
MAX_BOOST_DB = 10.0

# Measured levels, while the server runs: file -> ((changed, size), LUFS
# or None). Kept in memory only: a theme is a second to measure again.
_levels: Dict[str, Tuple[Tuple[int, int], Optional[float]]] = {}
_levels_lock = threading.Lock()


def is_theme_file(name: str) -> bool:
    """True for a show's theme and the tool's half-saved copy of one:
    names the library scanner never takes in."""
    return (name or "").lower() in (THEME_NAME, PARTIAL_NAME)


def left_alone(category: str, folders_deep: int, name: str) -> bool:
    """For the library scanner: a file it must not take in. A theme (or
    the tool's half-saved copy) directly in a show's own folder: one
    folder down from the top of the TV shows library. A file of that name
    anywhere else is whatever its folder makes it."""
    return category == "shows" and folders_deep == 1 and is_theme_file(name)


def on() -> bool:
    """The Features switch "theme_music" (on unless turned off). A TV's
    own config carries no switches: there it is on, and the TV asks its
    server, which answers for the house."""
    try:
        from krevon.station_manager import StationManager
        feats = (StationManager().server_conf or {}).get("features") or {}
    except Exception:  # noqa: BLE001
        return True
    return not (isinstance(feats, dict) and feats.get(FEATURE) is False)


def _shows_root() -> str:
    from krevon.incoming import _shows_root as root
    return root()


def folder(tag: str) -> Optional[str]:
    """The show's own folder: the one named for it at the top of the TV
    shows library (a show's tag is that folder's name). None for a tag
    that isn't one folder's name."""
    tag = str(tag or "")
    if not tag or tag in (".", "..") or "/" in tag or "\\" in tag or "\x00" in tag:
        return None
    try:
        # The name has no separator in it, so this is one folder inside
        # the library and nowhere else (the folder itself may be a link).
        path = os.path.join(os.path.abspath(_shows_root()), tag)
    except Exception:  # noqa: BLE001
        return None
    return path if os.path.isdir(path) else None


def path(tag: str) -> Optional[str]:
    """The show's theme file, when it has one."""
    d = folder(tag)
    if not d:
        return None
    p = os.path.join(d, THEME_NAME)
    return p if os.path.isfile(p) else None


def gain(tag: str) -> Optional[float]:
    """How much louder (below 0, quieter) a TV plays this show's theme, in
    dB, so every theme is heard at one level. None when the show has no
    theme or it can't be measured (the TV plays it as it is). Measured
    once per file (again when the file changes)."""
    found = path(tag)
    if not found:
        return None
    try:
        st = os.stat(found)
    except OSError:
        return None
    key = (st.st_mtime_ns, st.st_size)
    with _levels_lock:
        held = _levels.get(found)
    if held and held[0] == key:
        lufs = held[1]
    else:
        from krevon import music_loudness
        lufs = music_loudness.measure(found, timeout=60.0)
        with _levels_lock:
            _levels[found] = (key, lufs)
    if lufs is None:
        return None
    return round(max(-MAX_CUT_DB, min(MAX_BOOST_DB, TARGET_LUFS - lufs)), 1)
