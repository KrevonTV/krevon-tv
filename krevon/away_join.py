"""Away from home, the server's side of a TV or phone joining (2026-12-12).

Once the server is on its owner's Tailscale network with a credential of its
own (krevon/away_net.py, krevon/away_tailscale.py), a device paired with it
can ask to be reachable away from home. The server answers with a key that
works once, within fifteen minutes, and where it is on the network; the
device joins by itself as `krevon-<its name>`, as one of the network's own,
so nothing about it runs out and nobody approves anything.

Only a paired device is answered (its token), and what it is given lets one
device onto the owner's network, tagged as Krevon's. Which devices asked is
kept in runtime/away_players.json, so one that is unpaired can be removed
from the network too.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from typing import Any, Dict, Optional

_log = logging.getLogger("Krevon.away_join")

STORE_PATH = os.path.join("runtime", "away_players.json")
PREFIX = "krevon-"
_lock = threading.Lock()


def device_name(player_name: str) -> str:
    """A device's name on the network: "krevon-" and its Krevon name."""
    from krevon import away_net
    name = away_net.clean_name(player_name)
    if name.startswith(PREFIX):
        name = name[len(PREFIX):]
    return (PREFIX + (name or "tv"))[:63].rstrip("-")


# Names a device has when nobody named it: the kind of thing it is. Three
# Apple TVs in one house are all "Apple TV" to the server (their own names
# are kept on them), and every iPhone is "iPhone".
_GENERIC = {"", "tv", "iphone", "ipad", "apple-tv", "krevon-phone", "krevon-player", "mac"}
RESOLVE_EVERY_S = 600


def name_for(player: Dict[str, Any], asked_name: str = "", others: Optional[Dict[str, Dict[str, Any]]] = None) -> str:
    """The name one paired device goes by on the network. Its own Krevon
    name when it says one (`asked_name`), else the name the server lists it
    under; a phone that only says what it is ("iPhone") and was paired by
    a person signing in goes by that person too ("krevon-julie-iphone");
    and no two devices of this server share a name: the later one gets a
    number ("krevon-apple-tv-2")."""
    from krevon import away_net
    listed = away_net.clean_name(str(player.get("name") or ""))
    base = away_net.clean_name(asked_name) or listed
    # A device that only says what it is ("iPhone") goes by the name the
    # server lists it under when that says more (an invite's: "Mom's iPhone").
    if base in _GENERIC and listed not in _GENERIC:
        base = listed
    who = away_net.clean_name(str(player.get("approved_by") or ""))
    if base in _GENERIC and player.get("user_id") and who:
        base = f"{who}-{base or 'phone'}"
    name = device_name(base)
    mine = str(player.get("id") or "")
    taken = {str(r.get("name") or "") for pid, r in (others if others is not None else _load()).items() if pid != mine}
    out, n = name, 2
    while out in taken:
        tail = f"-{n}"
        out, n = name[:63 - len(tail)].rstrip("-") + tail, n + 1
    return out


def _load() -> Dict[str, Dict[str, Any]]:
    try:
        with open(STORE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data: Dict[str, Dict[str, Any]]) -> None:
    os.makedirs(os.path.dirname(STORE_PATH) or ".", exist_ok=True)
    tmp = STORE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, sort_keys=True)
    os.replace(tmp, STORE_PATH)


_sums: Dict[str, Any] = {}


def checksum(path: str) -> str:
    """A file's SHA-256 ("" when it can't be read), worked out once per
    version of the file."""
    try:
        st = os.stat(path)
        key = (path, st.st_size, int(st.st_mtime))
        if _sums.get("key:" + path) != key:
            h = hashlib.sha256()
            with open(path, "rb") as f:
                for block in iter(lambda: f.read(1 << 20), b""):
                    h.update(block)
            _sums["key:" + path], _sums[path] = key, h.hexdigest()
        return str(_sums[path])
    except OSError:
        return ""


def _helpers() -> Dict[str, str]:
    """The program this server can hand a TV that has none, by the TV's kind
    ("linux-amd64"…): its checksum."""
    from krevon import away_net
    out = {}
    for kind, path in away_net.tv_binaries().items():
        sha = checksum(path)
        if sha:
            out[kind] = sha
    return out


def offer(player: Optional[Dict[str, Any]] = None, asked_name: str = "") -> Dict[str, Any]:
    """What the server tells a device that asks whether it can be reached
    away from home: nothing secret. With the paired device that asks, the
    name it goes by on the network (`name`, name_for): a device that was
    renamed is told its new one and takes it at its next start."""
    from krevon import away_net, away_tailscale
    st = away_net.status()
    there = st.get("enabled") and st.get("state") == "Running"
    if not there or not away_tailscale.ready():
        return {"offered": False}
    port = (st.get("address") or "").rsplit(":", 1)[-1] or "7979"
    named = {"name": _named(player, asked_name)} if player else {}
    return {**named, "offered": True,
            # By name first (it stays the server's when its address changes), then by address.
            "server": f"{st['name']}:{port}" if st.get("name") else "",
            "server_address": (st.get("address") or "").replace("http://", ""),
            "control": st.get("control") or "",
            "helpers": _helpers()}


def _named(player: Dict[str, Any], asked_name: str = "") -> str:
    """The device's name now; a device that has joined and goes by another
    since (renamed) has its record follow. Which device on the network it
    is (Tailscale's own id for it) is looked up once it has joined, so
    taking it off later never depends on its name."""
    pid = str(player.get("id") or "")
    with _lock:
        data = _load()
        name = name_for(player, asked_name, data)
        rec = data.get(pid)
        if rec is None:
            return name
        if not asked_name:
            name = str(rec.get("name") or name)      # it didn't say: the name it joined under
        elif rec.get("name") != name:
            _log.info("Away from home: %s goes by %s now", rec.get("name"), name)
            rec["was"], rec["name"] = rec.get("name"), name
            _save(data)
        need = not rec.get("node") and time.time() - float(rec.get("looked_at") or 0) > RESOLVE_EVERY_S \
            and time.time() - float(rec.get("asked_at") or 0) > 30
        if need:
            rec["looked_at"] = int(time.time())
            _save(data)
    if rec is not None and need:
        node = _node_of(rec)
        if node:
            with _lock:
                data = _load()
                if pid in data:
                    data[pid]["node"] = node
                    _save(data)
    return name


def _node_of(rec: Dict[str, Any]) -> str:
    """Tailscale's id for the device a record is about ("" when it isn't
    there, or isn't one of Krevon's)."""
    try:
        from krevon import away_tailscale
        if not away_tailscale.ready():
            return ""
        for name in (rec.get("name"), rec.get("was")):
            dev = away_tailscale.find(name=str(name or "")) if name else None
            if dev is not None and away_tailscale.is_ours(dev):
                return away_tailscale._device_id(dev)        # noqa: SLF001
    except Exception:  # noqa: BLE001
        pass
    return ""


def join(player: Dict[str, Any], asked_name: str = "") -> Dict[str, Any]:
    """A paired device joins: a key for it, and what offer() says. Raises
    away_tailscale.Problem with words when Tailscale won't."""
    from krevon import away_tailscale
    out = offer(player, asked_name)
    if not out.get("offered"):
        return out
    pid = str(player.get("id") or "")
    with _lock:
        data = _load()
        old = data.pop(pid, None)               # joining afresh: its earlier place, if any, is not this one
        name = name_for(player, asked_name, data)
    if old is not None:
        _take_off(old, "it joined afresh")
    out["key"] = away_tailscale.join_key(name)
    out["name"] = name
    with _lock:
        data = _load()
        data[pid] = {"name": name, "asked_at": int(time.time())}
        _save(data)
    _log.info("Away from home: %s was given its place on the network", name)
    return out


def adopt(player: Dict[str, Any], asked_name: str = "", node: str = "", joined_as: str = "") -> str:
    """A device that joined the network by itself, with an invite's key
    (krevon/away_invite.py), and was paired a moment ago: its record, so it
    is known as one of this server's and taken off the network when it is
    unpaired. `node` is Tailscale's id for it when it was found by the
    address it came from; `joined_as` the name it went on under, when that
    is not the one it goes by from now on. Returns the name it goes by."""
    pid = str(player.get("id") or "")
    with _lock:
        data = _load()
        old = data.pop(pid, None)
        name = name_for(player, asked_name, data)
        rec: Dict[str, Any] = {"name": name, "asked_at": int(time.time())}
        if node:
            rec["node"] = node
        was = device_name(joined_as) if joined_as else ""
        if was and was != name:
            rec["was"] = was
        data[pid] = rec
        _save(data)
    # The same device had a place before (it was paired, and came in again
    # with an invite): that earlier place leaves the network. Only when
    # both are known for certain to be different devices there; by name
    # alone the one to remove could be the one that just joined.
    if old is not None and old.get("node") and node and old.get("node") != node:
        _take_off(old, "it joined afresh")
    return name


def carry(old_player_id: str, new_player_id: str) -> None:
    """The same device, paired again (it signed in, was set up again): its
    record goes with its new pairing."""
    with _lock:
        data = _load()
        rec = data.pop(str(old_player_id or ""), None)
        if rec is None or not new_player_id:
            return
        data.setdefault(str(new_player_id), rec)
        _save(data)


def joined() -> Dict[str, Dict[str, Any]]:
    with _lock:
        return _load()


def _take_off(rec: Dict[str, Any], why: str) -> None:
    """Remove the device a record is about from the network: by Tailscale's
    own id for it when that is known, else by its name, and only ever one
    of Krevon's own."""
    try:
        from krevon import away_tailscale
        if not away_tailscale.ready():
            return
        node = str(rec.get("node") or "") or _node_of(rec)
        if node and away_tailscale.remove(node):
            _log.info("Away from home: %s was removed from the network (%s)", rec.get("name"), why)
    except Exception as e:  # noqa: BLE001
        _log.info("Away from home: %s could not be removed from the network: %s", rec.get("name"), e)


def forget(player_id: str, why: str = "unpaired") -> None:
    """A device was unpaired, or its owner turned this off on it: it
    leaves the network too."""
    with _lock:
        data = _load()
        rec = data.pop(str(player_id or ""), None)
        if rec is None:
            return
        _save(data)
    _take_off(rec, why)
