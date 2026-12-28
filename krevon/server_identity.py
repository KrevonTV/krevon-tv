"""Which server this is, and every address it answers at (2026-12-09).

A device used to know a server only by the address it was given, so the
same server reached at home (192.168.1.20) and away (home.example.tv)
was two servers to it, and a phone couldn't switch between them by
itself. Now:

  * server_id(): a random ID made once, the first time it is asked, and
    kept in runtime/server_id. It names the server, not a secret: it is in
    /system/ping and in the Bonjour announcement.
  * own_addresses(): where this server answers — the home network, Tailscale,
    and the public names it has been reached at (the request guard's
    trusted hosts). A paired device asks for the list (GET
    /system/addresses) and tries them in order.
  * proof(): before a device sends its pairing token or the media key to an
    address, the server there shows it is the one the device paired with:
    the device sends a fresh nonce with its player id, and only the server
    holding that device's pairing record can answer with
    HMAC-SHA256(key = SHA-256 of the device's token, message = server id,
    the address the device used, nonce). Another box on a strange network
    can repeat the ID, not this; and the answer is for the address asked
    (the server gives one only for an address that is its own), so passing
    a device's challenge on to the real server elsewhere and replaying its
    answer doesn't work either.

What the apps are told is the owner's to decide (Features, 2026-12-09):
the "address_switching" switch (off: no addresses are given out, each
app stays where it was set up), and main_config "server_addresses":

    {"home":      {"tell": true, "url": ""},     # "" = the one found
     "tailscale": {"tell": true, "url": ""},
     "public_off":   ["old-tunnel.example.com"], # found, not told
     "public_extra": ["https://tv.example.com"]} # added by hand

An address entered by hand is this server's own (proof is given there,
and the request guard lets it through).
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import logging
import os
import secrets
import threading
from typing import Any, Dict, List, Optional

_log = logging.getLogger("Krevon.server_identity")

ID_PATH = os.path.join("runtime", "server_id")
_lock = threading.Lock()
_cached: Optional[str] = None


def server_id() -> str:
    """This server's ID: 32 hex digits, the same for as long as its
    runtime folder lives (updates, restarts, a new address)."""
    global _cached
    if _cached:
        return _cached
    with _lock:
        if _cached:
            return _cached
        try:
            with open(ID_PATH, encoding="ascii") as f:
                value = f.read().strip()
            if len(value) == 32 and all(c in "0123456789abcdef" for c in value):
                _cached = value
                return value
        except OSError:
            pass
        value = secrets.token_hex(16)
        try:
            os.makedirs(os.path.dirname(ID_PATH) or ".", exist_ok=True)
            tmp = ID_PATH + ".tmp"
            with open(tmp, "w", encoding="ascii") as f:
                f.write(value + "\n")
            os.replace(tmp, ID_PATH)
            _log.info("server identity made: %s", value)
        except OSError as e:
            # Kept for this run at least; made again (another ID) next
            # start if the folder can't be written.
            _log.warning("server identity not saved (%s): %s", ID_PATH, e)
        _cached = value
        return value


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _public_names() -> List[str]:
    """Names this server has been reached at from outside: the request
    guard's configured and learned hosts, leaving out addresses and local
    names."""
    from krevon import request_trust
    names = set()
    try:
        names |= set(request_trust._configured_hosts())  # noqa: SLF001
        names |= set(request_trust._load_learned())       # noqa: SLF001
    except Exception as e:  # noqa: BLE001
        _log.debug("trusted hosts unknown: %s", e)
    out = []
    for h in sorted(names):
        h = (h or "").strip().lower().split(":")[0]
        if not h or _is_ip(h) or h in ("localhost",) or h.endswith((".local", ".lan", ".home")):
            continue
        if "." not in h:
            continue
        out.append(h)
    return out


def _conf(conf: Optional[dict]) -> dict:
    if conf is not None:
        return conf
    try:
        from krevon.station_manager import StationManager
        return StationManager().server_conf or {}
    except Exception:  # noqa: BLE001
        return {}


def switching_on(conf: Optional[dict] = None) -> bool:
    """The Features switch "address_switching" (on unless turned off)."""
    feats = _conf(conf).get("features") or {}
    return not (isinstance(feats, dict) and feats.get("address_switching") is False)


def clean_url(value: str, scheme: str = "http") -> str:
    """An address as typed ("192.168.1.20:7979", "tv.example.com",
    "https://tv.example.com/") made into "scheme://host[:port]", or
    ValueError: only http/https, a host, nothing after it."""
    from urllib.parse import urlsplit
    v = (value or "").strip()
    if not v:
        return ""
    if "://" not in v:
        v = f"{scheme}://{v}"
    try:
        u = urlsplit(v)
        port = u.port
    except ValueError:
        raise ValueError(f"{value!r} isn't an address")
    host = (u.hostname or "").lower().rstrip(".")
    if u.scheme not in ("http", "https") or not host or u.username or u.password:
        raise ValueError(f"{value!r} isn't an address (http:// or https://, then a name or number)")
    if u.path not in ("", "/") or u.query or u.fragment:
        raise ValueError(f"{value!r}: only the address, nothing after it")
    if not (_is_ip(host) or all(part and len(part) < 64 and part.replace("-", "").isalnum()
                                for part in host.split("."))):
        raise ValueError(f"{value!r}: {host!r} isn't a name or number")
    shown = f"[{host}]" if ":" in host else host
    return f"{u.scheme}://{shown}" + (f":{port}" if port else "")


def address_settings(conf: Optional[dict] = None) -> Dict[str, Any]:
    """main_config "server_addresses", every part present; anything that
    doesn't read as an address is left out."""
    raw = _conf(conf).get("server_addresses")
    raw = raw if isinstance(raw, dict) else {}
    out: Dict[str, Any] = {}
    for kind in ("home", "tailscale"):
        blk = raw.get(kind) if isinstance(raw.get(kind), dict) else {}
        try:
            url = clean_url(str(blk.get("url") or ""))
        except ValueError:
            url = ""
        out[kind] = {"tell": blk.get("tell") is not False, "url": url}
    off = raw.get("public_off") if isinstance(raw.get("public_off"), list) else []
    out["public_off"] = sorted({_norm(str(h)).split(":")[0] for h in off if str(h).strip()})
    extra = raw.get("public_extra") if isinstance(raw.get("public_extra"), list) else []
    urls: List[str] = []
    for u in extra:
        try:
            c = clean_url(str(u), "https")
        except ValueError:
            continue
        if c and c not in urls:
            urls.append(c)
    out["public_extra"] = urls
    return out


def _host_of(url: str) -> str:
    from urllib.parse import urlsplit
    try:
        u = urlsplit(url)
        return (u.hostname or "").lower() + (f":{u.port}" if u.port else "")
    except ValueError:
        return ""


def custom_hosts(conf: Optional[dict] = None) -> List[str]:
    """Names (no port) of the addresses entered by hand, for the request
    guard: the owner said the server answers there."""
    from urllib.parse import urlsplit
    names = set()
    for url in _hand_urls(conf):
        try:
            names.add((urlsplit(url).hostname or "").lower())
        except ValueError:
            continue
    return sorted(names - {""})


def found_addresses(conf: Optional[dict] = None) -> Dict[str, Any]:
    """What the server finds by itself: its home and Tailscale address,
    and the public names it has been reached at."""
    from krevon import listen_port, net_addresses
    try:
        port = listen_port.port(conf)
    except Exception:  # noqa: BLE001
        port = 7979
    try:
        lan, tailscale = net_addresses.addresses()
    except Exception:  # noqa: BLE001
        lan, tailscale = None, None
    # Away from home (krevon/away_net.py): the server's own place on its
    # owner's Tailscale network comes first: it is there whether or not
    # this computer runs Tailscale, and it is the one a TV or phone that
    # joined through Krevon may reach.
    try:
        from krevon import away_net
        tailscale = away_net.own_ip() or tailscale
    except Exception:  # noqa: BLE001
        pass
    return {"home": f"http://{lan}:{port}" if lan else "",
            "tailscale": f"http://{tailscale}:{port}" if tailscale else "",
            "public": _public_names()}


def own_addresses(conf: Optional[dict] = None) -> List[Dict[str, str]]:
    """Where to reach this server, best first for a device at home: the
    home network, Tailscale, then each public name; as the owner set
    them on Features (none while address switching is off)."""
    conf = _conf(conf)
    if not switching_on(conf):
        return []
    st = address_settings(conf)
    found = found_addresses(conf)
    out: List[Dict[str, str]] = []
    for kind in ("home", "tailscale"):
        url = st[kind]["url"] or found[kind]
        if st[kind]["tell"] and url:
            out.append({"kind": kind, "url": url})
    seen = {o["url"] for o in out}
    for name in found["public"]:
        url = f"https://{name}"
        if name not in st["public_off"] and url not in seen:
            out.append({"kind": "public", "url": url})
            seen.add(url)
    for url in st["public_extra"]:
        if url not in seen:
            out.append({"kind": "public", "url": url})
            seen.add(url)
    return out


def _norm(host: str) -> str:
    return (host or "").strip().lower().rstrip(".")


def is_own_host(host: str, conf: Optional[dict] = None) -> bool:
    """Is `host` ("name" or "name:port") an address of this server?"""
    from krevon import listen_port, net_addresses
    h = _norm(host)
    if not h:
        return False
    name, _, port = h.rpartition(":") if h.count(":") == 1 else (h, "", "")
    name = name or h
    if name in ("localhost", "127.0.0.1"):
        return True
    if name in _public_names():
        return True
    # An address entered by hand on Features (a name, or a number at a
    # port the server is reached through, e.g. a router's forward).
    for url in _hand_urls(conf):
        if h == _host_of(url):
            return True
    # The name it announces itself by on the home network (Bonjour:
    # "<hostname>.local"), which a TV finds it by when its address changed.
    if name == _bonjour_host() and (not port or port == _my_port(conf)):
        return True
    # Its place on its owner's Tailscale network (Away from home).
    try:
        from krevon import away_net
        if away_net.is_own_name(h):
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        lan, tailscale = net_addresses.addresses()
        mine = {a for a in (lan, tailscale) if a}
    except Exception:  # noqa: BLE001
        mine = set()
    try:
        my_port = str(listen_port.port(conf))
    except Exception:  # noqa: BLE001
        my_port = "7979"
    return name in mine and (not port or port == my_port)


def _hand_urls(conf: Optional[dict]) -> List[str]:
    try:
        st = address_settings(conf)
    except Exception:  # noqa: BLE001
        return []
    return [u for u in (st["home"]["url"], st["tailscale"]["url"]) if u] + st["public_extra"]


def _bonjour_host() -> str:
    import socket
    return socket.gethostname().split(".")[0].lower() + ".local"


def _my_port(conf: Optional[dict]) -> str:
    from krevon import listen_port
    try:
        return str(listen_port.port(conf))
    except Exception:  # noqa: BLE001
        return "7979"


def proof(player_id: str, nonce: str, host: str = "") -> Optional[str]:
    """This server's answer to a device's challenge at `host` (the Host
    the device used), or None: no pairing for that device, or an address
    that isn't this server's."""
    if not player_id or not nonce or len(nonce) > 200:
        return None
    if not is_own_host(host):
        return None
    from krevon import player_pairing
    try:
        with player_pairing._lock:                          # noqa: SLF001
            rec = (player_pairing._load() or {}).get(str(player_id))  # noqa: SLF001
    except Exception:  # noqa: BLE001
        return None
    token_sha = (rec or {}).get("token_sha")
    if not token_sha:
        return None
    msg = f"{server_id()}\n{_norm(host)}\n{nonce}".encode("utf-8")
    return hmac.new(token_sha.encode("ascii"), msg, hashlib.sha256).hexdigest()


def expected_proof(token: str, server: str, host: str, nonce: str) -> str:
    """What a device holding `token` expects from server `server` reached
    at `host` ("name" or "name:port", as in the address it used; the
    device side, here for tests and the Python players)."""
    key = hashlib.sha256(token.encode("utf-8")).hexdigest()
    return hmac.new(key.encode("ascii"), f"{server}\n{_norm(host)}\n{nonce}".encode("utf-8"),
                    hashlib.sha256).hexdigest()


def describe(conf: Optional[dict] = None) -> Dict[str, Any]:
    """What GET /system/addresses answers."""
    name = ""
    try:
        name = str((conf or {}).get("bonjour_name") or "")
    except Exception:  # noqa: BLE001
        pass
    if not name:
        import socket
        name = socket.gethostname().split(".")[0]
    return {"id": server_id(), "name": name, "addresses": own_addresses(conf)}


def _reset_for_tests() -> None:
    global _cached
    _cached = None
