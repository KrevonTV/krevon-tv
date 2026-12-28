"""A Linux or Windows TV follows its server to another address (2026-12-09).

The Apple TV, iPhone and Mac player do this since 12-08
(ServerAddresses in the Apple app); this is the same for the TVs that
run this code. The TV learns its server's ID and every address the
server gives out (GET /system/ping, GET /system/addresses: home network,
Tailscale, public). When the server stops answering where the TV
reaches it, the TV tries those addresses, home first, then looks on the
home network with Bonjour; an address is used only once the server there
proves it is the one this TV paired with (server_identity.proof: no
token or media key goes anywhere before that). The TV then writes the
new address into its main_config and its pairing file and starts again,
on the same channel, from the server at its new address.

Why a TV needs it: the server's home address changed (a new router, an
address handed out again) and every TV in the house went dark until
someone typed the new one in.

The server's owner decides: with Address switching off on Features the
server gives out no addresses, and the TV stays where it was set up.
Kept in runtime/server_addresses.json.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlsplit

_log = logging.getLogger("Krevon.server_addresses")

STATE_PATH = os.path.join("runtime", "server_addresses.json")
CHECK_EVERY_S = 60            # is the server there?
LEARN_EVERY_S = 3600          # ask again where else it answers
MISSES_BEFORE_LOOKING = 3     # a few minutes without an answer, not a blip
SETTLE_S = 180               # just started (an update restarts it): no move home yet
HOME_TIMEOUT_S = 1.5          # away from home the home address just doesn't answer
OTHER_TIMEOUT_S = 5.0


def _norm(url: Optional[str]) -> str:
    return (url or "").strip().rstrip("/").lower()


def on_this_computer(url: Optional[str]) -> bool:
    """Is the server at `url` running on the same computer as this TV
    (localhost)? The door to a server far away (krevon/away_player.py) is
    a localhost address too, and isn't one of these."""
    from krevon import away_player
    parts = urlsplit(_norm(url))
    host = (parts.hostname or "").lower()
    if not (host in ("localhost", "::1") or host.startswith("127.")):
        return False
    try:
        return parts.port != int(away_player.DOOR.rsplit(":", 1)[1])
    except (ValueError, IndexError):
        return True


def host_field(url: str) -> str:
    """The Host a request to `url` carries ("name" or "name:port")."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    return f"{host}:{parts.port}" if parts.port else host


# ---------------------------------------------------------------- state

def load() -> Dict[str, Any]:
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save(state: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(STATE_PATH) or ".", exist_ok=True)
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, sort_keys=True)
    os.replace(tmp, STATE_PATH)


def forget() -> None:
    """The server and addresses kept are no longer this TV's (it was
    pointed at another server): learned again from the one in use."""
    try:
        os.remove(STATE_PATH)
    except FileNotFoundError:
        pass


def pointed_elsewhere(current: str) -> bool:
    """The TV was pointed at another server by hand (Settings, the setup
    page, its config): the pairing kept is for a different address than
    the one in use, and the address in use is not one the old server gave
    out. move() changes the two together, so they differ only then. A
    Raspberry Pi set to another server in Settings went back to
    its old one at every start while that one still answered: the old
    server proved itself with the old pairing, and the TV "followed" it
    (2026-12-11)."""
    from krevon import master_pairing
    stored = master_pairing._read_token_file() or {}   # noqa: SLF001
    was, now = _norm(stored.get("master_url")), _norm(current)
    if not was or not now or was == now:
        return False
    # Another address of the same server (its Tailscale one, typed in at
    # home) is not another server.
    return now not in {_norm(a) for a in load().get("addresses") or []}


# ---------------------------------------------------------------- asking

def _get(url: str, timeout: float, headers: Optional[dict] = None):
    import requests
    return requests.get(url, timeout=timeout, headers=headers or {})


def ping_id(base: str, timeout: float = OTHER_TIMEOUT_S, get: Callable = _get) -> Optional[str]:
    """The server ID answering at `base`, or None (nothing, or an older
    server that has none)."""
    try:
        r = get(base.rstrip("/") + "/system/ping", timeout)
        if r.status_code != 200:
            return None
        sid = (r.json() or {}).get("id")
        return str(sid) if sid else None
    except Exception:  # noqa: BLE001
        return None


def learn(base: str, get: Callable = _get) -> Optional[Dict[str, Any]]:
    """Ask the server at `base` which it is and where else it answers.
    Saves and returns the state, or None when it didn't answer."""
    sid = ping_id(base, get=get)
    if not sid:
        return None
    from krevon import master_pairing
    state = load()
    same = state.get("id") == sid
    addresses: List[str] = list(state.get("addresses") or []) if same else []
    kinds: Dict[str, str] = dict(state.get("kinds") or {}) if same else {}
    given = False
    try:
        r = get(base.rstrip("/") + "/system/addresses", OTHER_TIMEOUT_S,
                headers=master_pairing.auth_headers())
        body = r.json() if r.status_code == 200 else None
        if isinstance(body, dict) and body.get("id") == sid:
            addresses, kinds = [], {}
            for row in body.get("addresses") or []:
                url = (row or {}).get("url") if isinstance(row, dict) else None
                if url:
                    addresses.append(str(url).rstrip("/"))
                    kinds[_norm(url)] = str(row.get("kind") or "")
            given = True
    except Exception:  # noqa: BLE001
        pass
    # The address in use is one of them, whatever the server listed.
    if _norm(base) not in {_norm(a) for a in addresses}:
        addresses.append(base.rstrip("/"))
    state = {"id": sid, "addresses": addresses, "kinds": kinds,
             # Address switching on at the server: it gave out more than the
             # one in use. Unasked (an older server): as it was.
             "switching": (len(addresses) > 1) if given else bool(state.get("switching") and same),
             "learned_at": time.time()}
    save(state)
    return state


def verify(base: str, server_id: str, token: str, player_id: str,
           kind: str = "", get: Callable = _get) -> bool:
    """Does the server at `base` answer as ours, with the proof only it
    can give? Nothing private is sent: a nonce and our player id."""
    from krevon import server_identity
    nonce = uuid.uuid4().hex
    timeout = HOME_TIMEOUT_S if kind == "home" else OTHER_TIMEOUT_S
    try:
        from urllib.parse import urlencode
        r = get(base.rstrip("/") + "/system/ping?" + urlencode({"nonce": nonce, "player": player_id}),
                timeout)
        if r.status_code != 200:
            return False
        body = r.json() or {}
    except Exception:  # noqa: BLE001
        return False
    if body.get("id") != server_id or not body.get("proof"):
        return False
    want = server_identity.expected_proof(token, server_id, host_field(base), nonce)
    import hmac
    return hmac.compare_digest(str(body["proof"]), want)


def _discover() -> List[str]:
    """Krevon servers answering on this network (Bonjour)."""
    try:
        from krevon import server_discovery
        found = server_discovery.browse(timeout=3.0)
    except Exception:  # noqa: BLE001 — no zeroconf, no network
        return []
    return [str(s["url"]).rstrip("/") for s in found
            if s.get("url") and (s.get("role") or "") in ("master", "standalone", "")]


def find_better(current: str, discover: Callable[[], List[str]] = _discover,
                get: Callable = _get) -> Optional[str]:
    """Where the server is to be reached now, when not at `current`: the
    first known address that proves itself (home first, as the server
    lists them), else one found on this network. None when there is
    nothing better (or switching is off at the server)."""
    from krevon import master_pairing
    if pointed_elsewhere(current):
        # Not a server that moved: someone chose another one. The old
        # one's addresses are not followed; the new one pairs and is
        # learned afresh.
        if load():
            _log.info("this TV was pointed at another server (%s): the addresses kept for the old one are dropped", current)
            forget()
        return None
    state = load()
    sid = state.get("id")
    stored = master_pairing._read_token_file() or {}   # noqa: SLF001
    token, player_id = stored.get("token"), stored.get("player_id")
    if not (sid and token and player_id and state.get("switching")):
        return None
    kinds = state.get("kinds") or {}
    known_addresses = list(state.get("addresses") or [])
    # The server is this same computer: nothing is nearer, and it answers
    # there with the network down. A PC that is server and TV was moved to
    # its own address on the home network, which goes when the Wi-Fi does
    # (2026-12-28).
    if on_this_computer(current) and verify(current, sid, token, player_id, get=get):
        return None
    public = [b for b in known_addresses if kinds.get(_norm(b), "") == "public"]
    for base in [b for b in known_addresses if b not in public]:
        if verify(base, sid, token, player_id, kinds.get(_norm(base), ""), get=get):
            return None if _norm(base) == _norm(current) else base
    # Away from home (krevon/away_player.py): the door to the server on its
    # owner's Tailscale network, when this TV has one open. After the
    # server's home and Tailscale addresses (home first) and before its
    # public names: the door is a private line straight to the server,
    # which the owner turned on at this TV; a public name goes around
    # through whatever publishes it.
    try:
        from krevon import away_player
        door = away_player.door_url()
    except Exception:  # noqa: BLE001
        door = ""
    if door and verify(door, sid, token, player_id, "tailscale", get=get):
        return None if _norm(door) == _norm(current) else door
    for base in public:
        if verify(base, sid, token, player_id, "public", get=get):
            return None if _norm(base) == _norm(current) else base
    known = {_norm(a) for a in state.get("addresses") or []}
    for base in discover():
        if _norm(base) in known:
            continue
        if verify(base, sid, token, player_id, "home", get=get):
            state["addresses"] = [base] + list(state.get("addresses") or [])
            state.setdefault("kinds", {})[_norm(base)] = "home"
            save(state)
            return base
    return None


def move(to: str, restart: Optional[Callable[[], None]] = None) -> None:
    """Use `to` from now on: main_config's master_url and the pairing file
    (the same server: the pairing and media key go with it), then start
    the player again so everything reads the new address."""
    from krevon import master_pairing
    from krevon.station_io import StationIO
    old = None

    def _set(cfg):
        nonlocal old
        old = cfg.get("master_url")
        cfg["master_url"] = to
    StationIO().update_main_config(_set)
    stored = master_pairing._read_token_file() or {}   # noqa: SLF001
    if stored.get("token"):
        master_pairing.store_token(stored["token"], to, stored.get("player_id") or "",
                                   stored.get("name") or "")
    _log.warning("the server answers at %s now (was %s)", to, old)
    (restart or _restart)()


def check_at_start(current: str, get: Callable = _get,
                   discover: Callable[[], List[str]] = _discover) -> Optional[str]:
    """At the player's start, before anything asks the server: the address
    that proves itself (home first), moved to in main_config and the
    pairing with no restart, since nothing has started yet. None keeps
    `current`. A Mac opened at the office sat 91 s on the home address
    before its address switching even began (2026-12-10); here the media
    key's three tries came first and the agent's three misses after."""
    current = (current or "").rstrip("/")
    if not current:
        return None
    better = find_better(current, discover, get)
    if better:
        move(better, restart=lambda: None)
    return better


def _restart() -> None:
    """The player's own restart: it watches for this file (systemd starts
    it again on Linux, a fresh copy on Windows), on the same channel."""
    from krevon import setup_state
    path = setup_state.RESTART_MARKER_PATH
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("server moved\n")


# ---------------------------------------------------------------- agent

class Agent:
    """Runs in the TV's API process beside the command poller."""

    def __init__(self, master_url: str, get: Callable = _get,
                 discover: Callable[[], List[str]] = _discover,
                 restart: Optional[Callable[[], None]] = None, settle_s: float = SETTLE_S):
        self.master_url = master_url.rstrip("/")
        self._started = time.time()
        self._settle_s = settle_s
        self._get, self._discover, self._restart = get, discover, restart
        self._misses = 0
        self._checks = 0
        self._learned = 0.0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread:
            return
        self._thread = threading.Thread(target=self._run, name="krevon-server-addresses", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                if self.tick():
                    return
            except Exception as e:  # noqa: BLE001
                _log.warning("server address check failed: %s", e)
            self._stop.wait(CHECK_EVERY_S)

    def tick(self) -> bool:
        """One check. True once the TV has moved (it is starting again)."""
        state = load()
        self._checks += 1
        here = ping_id(self.master_url, get=self._get)
        if here and (not state.get("id") or here == state.get("id")):
            self._misses = 0
            if time.time() - self._learned > LEARN_EVERY_S:
                if learn(self.master_url, get=self._get):
                    self._learned = time.time()
            # At home with an away address in use: home, once the TV has
            # been up a little while (not a second restart straight after
            # the one an update makes).
            if time.time() - self._started < self._settle_s:
                return False
            better = self._better_home()
            if better:
                move(better, self._restart)
                return True
            return False
        self._misses += 1
        # The first check after starting looks at once: a TV that starts
        # and can't reach its server has most likely been carried
        # somewhere else (a Mac opened at the office waited 91 s,
        # 2026-12-10; here it was three minutes). Running, a few misses
        # first: a blip or the server restarting isn't a move. With every
        # address quiet (the server itself down) nothing answers and the
        # TV stays.
        if self._checks > 1 and self._misses < MISSES_BEFORE_LOOKING:
            return False
        self._misses = 0
        better = find_better(self.master_url, self._discover, self._get)
        if better:
            move(better, self._restart)
            return True
        return False

    def _better_home(self) -> Optional[str]:
        """A home address that answers while the TV uses another kind (it
        was set up away, or moved to Tailscale while home was down)."""
        state = load()
        kinds = state.get("kinds") or {}
        if not state.get("switching") or kinds.get(_norm(self.master_url)) == "home":
            return None
        if on_this_computer(self.master_url):
            return None    # it answered there just now (tick)
        homes = [a for a in state.get("addresses") or [] if kinds.get(_norm(a)) == "home"]
        if not homes:
            return None
        from krevon import master_pairing
        stored = master_pairing._read_token_file() or {}   # noqa: SLF001
        if not (stored.get("token") and stored.get("player_id")):
            return None
        for base in homes:
            if verify(base, state["id"], stored["token"], stored["player_id"], "home", get=self._get):
                return base
        return None
