"""The Adult channels switch (Features, 2026-12-09: "it should be a
feature you can turn off/on just like anything else").

Off unless turned on: a new server shows nothing of it. A server that
already had an adult PIN when this switch came is switched on once, by
itself (switch_on_if_pin), so nothing it had disappears.

Off: an adult channel can't be watched (its PIN is refused; the channels
are never in the Guide anyway), nobody can open an adult title (the
admin's own permission included), the adult page's actions are refused
and its menu links go. A channel that was shown on purpose is hidden
while off.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

_log = logging.getLogger("Krevon.adult_feature")

OFF_MESSAGE = "Adult channels are switched off (Server › Features)"


def adult_on(conf: Optional[Dict[str, Any]] = None) -> bool:
    if conf is None:
        try:
            from krevon.station_manager import StationManager
            conf = StationManager().server_conf or {}
        except Exception:  # noqa: BLE001
            return False
    feats = conf.get("features") or {}
    return isinstance(feats, dict) and feats.get("adult") is True


def switch_on_if_pin() -> bool:
    """Once, at the server's start: a server with an adult PIN keeps its
    adult channels (the switch is turned on). A config that already says
    either way is left alone."""
    from krevon import secrets_store
    from krevon.station_io import StationIO
    sio = StationIO()
    cfg = sio.load_main_config() or {}
    feats = cfg.get("features") if isinstance(cfg.get("features"), dict) else {}
    if "adult" in feats or not secrets_store.has_adult_pin():
        return False

    def _apply(c: Dict[str, Any]) -> None:
        f = c.get("features") if isinstance(c.get("features"), dict) else {}
        if "adult" not in f:
            f["adult"] = True
            c["features"] = f
    sio.update_main_config(_apply)
    _log.info("this server has an adult PIN: its Adult channels switch is on")
    return True


def is_adult_station(station: Dict[str, Any], conf: Dict[str, Any]) -> bool:
    """A station playing from the adult library folder."""
    roots = (conf or {}).get("library_roots") or {}
    root = str(roots.get("adult") or "").strip().rstrip("/")
    if not root:
        return False
    kind = str(station.get("network_type") or "").lower()
    if kind not in ("playlist", "loop"):
        return False
    folder = str(station.get("playlist_dir") or station.get("content_dir") or "").strip().rstrip("/")
    return bool(folder) and (folder == root or folder.startswith(root + "/"))
