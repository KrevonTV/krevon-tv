"""The Direct address: watching in a browser from anywhere, at a name of
the owner's own.

Away from home puts the household's TVs and phones on a private network,
and Portal from anywhere gives the portal a public address for looking
after the server, where nothing plays. Neither lets someone open a
browser on a computer with nothing installed and watch. The Direct
address does (off as installed; for someone who has a domain name and is
willing to send one port on their router to the server):

  * the owner points a name of their own at their home, and has the
    router send the internet's port 443 to this server;
  * the small program Krevon already runs for Away from home is run a
    second way (away/direct.go): it listens on that port, gets a
    certificate for the name from Let's Encrypt and renews it by itself,
    and passes every request to the server marked as having come in this
    way (X-Krevon-Direct);
  * the server treats whoever comes in at this address as someone who
    WATCHES, whoever they sign in as: the watching side of the portal and
    what plays in a browser. Nothing that looks after the server answers
    here (that stays at home, or at Portal from anywhere), and nothing a
    TV or a phone uses does either (they have their own way).

Only the program sets the mark, and all the mark does is narrow what a
request may have, so sending it oneself gains nothing.
"""
from __future__ import annotations

import logging
import os
import re
from typing import Any, Dict, List, Optional

_log = logging.getLogger("Krevon.direct_door")

HEADER = "x-krevon-direct"
STATE_DIR = os.path.join("runtime", "direct")
DEFAULT_PORT = 7443
_NAME = re.compile(r"^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")

# What a TV or a phone uses. They reach the server at home or through
# Away from home; this address is for a person in a browser.
REFUSED_PREFIXES = (
    "/media/",                       # the TVs' own way to the files (a browser has its own)
    "/radio/",
    "/tuner/",                       # Plex and Jellyfin
    "/system/db",                    # the database a TV syncs
    "/system/confs", "/system/runtime-assets",
    "/system/credentials",           # the key to the media library
    "/auth/users-snapshot",          # the sign-ins a TV keeps a copy of
    "/system/pairing",               # pairing a device, and approving one
    "/system/away",                  # a device's place on the network, invites
    "/player/cmd/",                  # a TV asking for its commands
    "/updates/",                     # the apps' updates
    "/system/setup",                 # first-run set-up
)

WORDS = ("This address is for watching. Looking after the server, and anything a TV or a "
         "phone needs, is done at home or through the Krevon apps.")


def is_direct(headers) -> bool:
    """The request came in at the Direct address."""
    try:
        return (headers.get(HEADER) or "").strip() == "1"
    except Exception:  # noqa: BLE001
        return False


def refused(path: str) -> bool:
    """Whether the Direct address refuses this path outright (what is a
    manager's is refused by who the person is there: a watcher)."""
    p = path or ""
    for pre in REFUSED_PREFIXES:
        if p == pre or p.startswith(pre if pre.endswith("/") else pre + "/"):
            return True
    return False


# ---------------------------------------------------------------------------
# The switch and its settings (main_config "direct_address")
# ---------------------------------------------------------------------------

def _conf() -> Dict[str, Any]:
    try:
        from krevon.station_manager import StationManager
        got = (StationManager().server_conf or {}).get("direct_address")
        return got if isinstance(got, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def clean_name(value) -> str:
    """A name the Direct address can use ("tv.example.com"), or "". No
    scheme, no path, no port, not a bare address."""
    name = str(value or "").strip().lower()
    name = re.sub(r"^https?://", "", name).split("/")[0].split(":")[0].strip(".")
    return name if _NAME.match(name) else ""


def name(conf: Optional[Dict[str, Any]] = None) -> str:
    return clean_name((conf if conf is not None else _conf()).get("name"))


def port(conf: Optional[Dict[str, Any]] = None) -> int:
    try:
        p = int((conf if conf is not None else _conf()).get("port") or DEFAULT_PORT)
    except (TypeError, ValueError):
        p = DEFAULT_PORT
    return p if 1 <= p <= 65535 else DEFAULT_PORT


def enabled(conf: Optional[Dict[str, Any]] = None) -> bool:
    c = conf if conf is not None else _conf()
    return c.get("enabled") is True and bool(name(c))


def is_own_name(host: str) -> bool:
    """The name the Direct address answers at, while it is switched on:
    the server knows that name is its own."""
    h = str(host or "").strip().lower().split(":")[0].strip(".")
    return bool(h) and enabled() and h == name()


# ---------------------------------------------------------------------------
# The program
# ---------------------------------------------------------------------------

def _argv(path: str) -> List[str]:
    from krevon import away_net
    c = _conf()
    return [path, "-dir", os.path.abspath(STATE_DIR), "-direct", name(c),
            "-direct-listen", f":{port(c)}", "-to", f"127.0.0.1:{away_net._port()}"]


_SUP = None


def _supervisor():
    global _SUP
    if _SUP is None:
        from krevon import away_net
        _SUP = away_net.Supervisor(argv=_argv, state_dir=STATE_DIR, what="The Direct address")
    return _SUP


def apply() -> None:
    """The switch as it is now: the program running or not. Only a server
    does this."""
    try:
        from krevon.server.api.role_guard import is_player
        if is_player():
            return
    except Exception:  # noqa: BLE001
        pass
    sup = _supervisor()
    if enabled():
        if not sup.start():
            _log.info("The Direct address is on, but this install has no krevon-away program")
    else:
        sup.stop()


def restart() -> None:
    """After its settings changed: stopped, and started again if still on."""
    _supervisor().stop()
    apply()


def status() -> Dict[str, Any]:
    """What the card shows."""
    from krevon import away_net
    c = _conf()
    said = _supervisor().said() if _SUP is not None else {}
    state = "off"
    problem = ""
    if enabled(c):
        if not away_net.available():
            state, problem = "unavailable", "This server was built without the part that answers there."
        elif not said:
            state = "starting"
        elif said.get("error"):
            state, problem = "problem", str(said.get("error"))
        elif said.get("direct") == "on":
            state = "on"
        elif said.get("direct") in ("", "starting", None):
            state = "starting"
        else:
            state, problem = "waiting", str(said.get("direct"))
    # This server's own address in the house: where the router sends the
    # internet's port 443 (with the port below).
    try:
        from krevon import net_addresses
        home = net_addresses.addresses()[0] or ""
    except Exception:  # noqa: BLE001
        home = ""
    return {
        "wanted": c.get("enabled") is True,
        "name": name(c),
        "port": port(c),
        "home": home,
        "address": ("https://" + name(c)) if name(c) else "",
        "state": state,           # off, starting, on, waiting (for its certificate), problem, unavailable
        "problem": problem,
        "available": away_net.available(),
    }


def _reset_for_tests() -> None:
    global _SUP
    _SUP = None
