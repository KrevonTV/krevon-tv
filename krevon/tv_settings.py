"""A TV's own settings, changed from the server's TVs page (2026-12-09).

These live in each TV's main_config.json and were changed only on the TV
itself (its Settings screen) or by editing the file. A TV now reports them
with its status (GET /player/status, "tv_settings"), and the portal's TVs
page changes them through the TV's command channel ("set_tv_settings",
krevon/master_command_poller.py).
"""
from __future__ import annotations

import logging
from typing import Any, Dict

_log = logging.getLogger("Krevon.tv_settings")

# key -> (what the TVs page calls it, default)
SETTINGS: Dict[str, tuple] = {
    "weather_alert_enabled": ("Severe-weather popups", True),
    "recall_last_channel": ("Start on the last channel", True),
    "player_auto_update": ("Update by itself at night", True),
    "server_update_notices": ("Say when the server has an update", True),
    "theme_music_enabled": ("Theme music on TV Shows", True),
}

# Kept in the TV's own settings file (krevon/player_settings_store.py)
# rather than main_config. The Mac player and the Apple TV report the
# same key (2026-12-09).
STORE_SETTINGS: Dict[str, tuple] = {
    "subtitles_default_on": ("Subtitles on by default", False),
}


def _store_current() -> Dict[str, bool]:
    try:
        from krevon import player_settings_store
        return {"subtitles_default_on": player_settings_store.get_subtitles_default_on()}
    except Exception:  # noqa: BLE001
        return {}


def current(conf: Dict[str, Any]) -> Dict[str, bool]:
    conf = conf or {}
    out = {k: conf.get(k, d) is not False for k, (_label, d) in SETTINGS.items()}
    out.update(_store_current())
    return out


def apply(changes: Dict[str, Any]) -> Dict[str, bool]:
    """Write the settings asked for (booleans only, known keys only) and
    load them; returns all of them as they are now."""
    changes = {k: v for k, v in (changes or {}).items() if isinstance(v, bool)}
    clean = {k: v for k, v in changes.items() if k in SETTINGS}
    stored = {k: v for k, v in changes.items() if k in STORE_SETTINGS}
    if not clean and not stored:
        raise ValueError("no TV settings to change")
    from krevon.station_manager import StationManager
    if clean:
        from krevon.station_io import StationIO
        StationIO().update_main_config(lambda cfg: cfg.update(clean))
    if "subtitles_default_on" in stored:
        from krevon import player_settings_store
        player_settings_store.set_subtitles_default_on(stored["subtitles_default_on"])
    sm = StationManager()
    sm.load_main_config()
    _log.info("TV settings changed from the server: %s",
              ", ".join(f"{k}={v}" for k, v in {**clean, **stored}.items()))
    return current(sm.server_conf)
