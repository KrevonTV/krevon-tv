"""Away from home, on a TV (a Linux or Windows player), 2026-12-12.

A TV that leaves the house (taken to the office, to a holiday home) reaches
its server on its owner's own Tailscale network, with no Tailscale installed
on the TV and nothing to approve. Its server, once set up for it
(krevon/away_net.py, krevon/away_tailscale.py), hands this TV a key that
works once; with it the same small program the server runs (`krevon-away`,
away/main.go) joins the network as `krevon-<this TV's name>`, as one of the
network's own, so nothing about it runs out, and opens a door on this
machine only (127.0.0.1) that leads to the server. When the server's home
address doesn't answer, the TV goes through the door
(krevon/server_addresses.py).

Whether this TV does it is its owner's choice on the TV: `away_join` in its
main_config (true, false, or not asked yet). Its name there follows its
Krevon name: renamed, it starts again under the new one.

Kept in runtime/away-player/: the TV's key on the network (state/, for this
user only), what the server last said about where it is (offer.json: a TV
that starts away from home has nobody to ask), and the program when the
server handed it over (bin/).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import socket
import threading
import time
from typing import Any, Dict, List, Optional

from krevon import away_net

_log = logging.getLogger("Krevon.away_player")

ROOT = os.path.join("runtime", "away-player")
STATE_DIR = os.path.join(ROOT, "state")
OFFER_PATH = os.path.join(ROOT, "offer.json")
BIN_DIR = os.path.join(ROOT, "bin")
# The door to the server, on this machine only. A fixed port, so the
# address the TV uses for its server stays the same from start to start.
DOOR = os.environ.get("KREVON_AWAY_DOOR", "127.0.0.1:7977")
STATUS_PATH = os.path.join(ROOT, "status.json")
MAIN_CONFIG_PATH = os.path.join("confs", "main_config.json")
# A look every few seconds, so the switch in the TV's Settings acts at
# once; the server is asked less often (every minute until this TV is on
# the network, every five once it is).
CHECK_EVERY_S = 5
ASK_EVERY_S = 60
ASK_EVERY_RUNNING_S = 300
_TIMEOUT = 15


def read_conf() -> Dict[str, Any]:
    """This TV's main_config.json as it is now ({} when it can't be read)."""
    try:
        with open(MAIN_CONFIG_PATH, encoding="utf-8-sig") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def set_wanted(value: Optional[bool]) -> None:
    """The owner's answer, from the TV's Settings or its one-time question:
    `away_join` in main_config.json, the other keys as they were."""
    import tempfile
    data = read_conf()
    if value is None:
        data.pop("away_join", None)
    else:
        data["away_join"] = bool(value)
    folder = os.path.dirname(MAIN_CONFIG_PATH) or "."
    fd, tmp = tempfile.mkstemp(prefix=".main_config.", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, sort_keys=True)
        os.chmod(tmp, 0o644)
        os.replace(tmp, MAIN_CONFIG_PATH)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_status() -> Dict[str, Any]:
    """For the TV's Settings, which is another process than the one that
    keeps the TV on the network: what that one last wrote down."""
    try:
        with open(STATUS_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def describe(conf: Optional[dict] = None, st: Optional[dict] = None) -> str:
    """The row's words in the TV's Settings."""
    want = wanted(conf if conf is not None else read_conf())
    st = st if st is not None else read_status()
    did, name = str(st.get("did") or ""), str(st.get("name") or "")
    if want is not True:
        if did == "not offered" or st.get("offered") is False:
            return ("Off — your server isn't set up for it yet (its Features page, "
                    "Away from home)  ·  OK to turn on")
        return "Off — this TV reaches its server at home only  ·  OK to turn on"
    if st.get("state") == "Running" and name:
        return f"On — this TV reaches its server anywhere, as {name}  ·  OK to turn off"
    if did == "not offered":
        return ("On — waiting for your server: Away from home isn't set up there yet "
                "(its Features page)  ·  OK to turn off")
    if did == "no program":
        return "On — this kind of computer can't join yet  ·  OK to turn off"
    if did == "no key":
        return "On — it joins the next time this TV is at home with its server  ·  OK to turn off"
    return "On — joining your network…  ·  OK to turn off"


def wanted(conf: Optional[dict]) -> Optional[bool]:
    """True: this TV joins. False: its owner said no. None: not asked."""
    v = (conf or {}).get("away_join")
    return v if isinstance(v, bool) else None


def my_name(conf: Optional[dict]) -> str:
    """This TV on the network: "krevon-" and its Krevon name (the name its
    owner gave it, else the computer's)."""
    from krevon import away_join
    name = str((conf or {}).get("bonjour_name") or "").strip()
    if not name:
        try:
            name = socket.gethostname().split(".")[0]
        except Exception:  # noqa: BLE001
            name = ""
    return away_join.device_name(name)


def door_url() -> str:
    """The server through the door, while the door is open ("" otherwise).
    The player's own process keeps the door; another of its processes (the
    one that follows the server's address) reads what that one wrote down."""
    agent = _AGENT
    if agent is None:
        st = read_status()
        return str(st.get("door") or "") if st.get("state") == "Running" else ""
    said = agent.sup.said()
    return f"http://{said['forward']}" if said.get("state") == "Running" and said.get("forward") else ""


def helper_path() -> Optional[str]:
    """The program: this install's, or the one the server handed over."""
    own = away_net.binary()
    if own:
        return own
    mine = os.path.join(BIN_DIR, away_net.BINARY)
    return mine if os.path.isfile(mine) else None


def _read_offer() -> Dict[str, Any]:
    try:
        with open(OFFER_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_offer(offer: Dict[str, Any]) -> None:
    os.makedirs(ROOT, exist_ok=True)
    tmp = OFFER_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({k: offer.get(k) for k in ("offered", "server", "server_address", "control")}, f)
    os.replace(tmp, OFFER_PATH)


class Agent:
    """Keeps this TV on the network while its owner wants it there."""

    def __init__(self, master_url: str, conf_reader, http=None) -> None:
        self._master_url = (master_url or "").rstrip("/")
        self._conf = conf_reader                    # () -> this TV's main_config, as it is now
        self._http = http or self._request
        self._running_as: List[str] = []            # the arguments the program runs with
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.sup = away_net.Supervisor(argv=self._argv, state_dir=STATE_DIR, server=False,
                                       what="Away from home (this TV)", program=helper_path)
        self._target = ""
        self._control = ""
        self._name = ""
        self._offer: Dict[str, Any] = {}
        self._offer_at = 0.0
        self._wrote: Dict[str, Any] = {}
        self._door_up = False

    @property
    def master_url(self) -> str:
        """Where this TV asks for its server now: the address moves (home,
        the door) while the player runs, and the config says which."""
        try:
            now = str((self._conf() or {}).get("master_url") or "").rstrip("/")
        except Exception:  # noqa: BLE001
            now = ""
        return now or self._master_url

    # -- the server ---------------------------------------------------------
    @staticmethod
    def _request(method: str, url: str, **kw):
        import requests
        from krevon import master_pairing
        headers = dict(master_pairing.auth_headers())
        headers.update(kw.pop("headers", {}) or {})
        # A short wait to connect: away from home the server's home address
        # just doesn't answer, and what it said last is used instead.
        return requests.request(method, url, headers=headers, timeout=(4, _TIMEOUT), **kw)

    def _ask_offer(self) -> Dict[str, Any]:
        """What the server says now; when it can't be asked, what it said
        last (a TV that starts away from home has nobody to ask)."""
        try:
            # With this TV's own name, so the server's record of it follows a rename.
            got = self._http("POST", self.master_url + "/system/away/offer",
                             json={"name": my_name(self._conf() or {})})
            if got.status_code == 200:
                offer = got.json()
                if isinstance(offer, dict):
                    if offer.get("offered"):
                        _write_offer(offer)
                    return offer
            if got.status_code in (401, 403, 404):
                return {"offered": False}
        except Exception:  # noqa: BLE001
            pass
        return _read_offer()

    def _fetch_helper(self, helpers: Optional[Dict[str, Any]]) -> Optional[str]:
        """The program, from the server, when this install has none of its
        own: the copy for this kind of computer, kept only if it is the
        file the server said (its checksum), and fetched again when the
        server's is a newer one."""
        from krevon import away_join
        if away_net.binary():
            return away_net.binary()
        have = helper_path()
        sha = str((helpers or {}).get(away_net.kind()) or "")
        if not sha or (have and away_join.checksum(have) == sha):
            return have
        try:
            got = self._http("GET", self.master_url + "/system/away/helper", params={"kind": away_net.kind()})
            if got.status_code != 200 or hashlib.sha256(got.content).hexdigest() != sha:
                _log.info("Away from home (this TV): the server's program didn't arrive whole")
                return have
            if have and self._running_as:
                self.sup.stop()                      # a newer one: started again below
                self._running_as = []
            os.makedirs(BIN_DIR, exist_ok=True)
            path = os.path.join(BIN_DIR, away_net.BINARY)
            tmp = path + ".tmp"
            with open(tmp, "wb") as f:
                f.write(got.content)
            os.chmod(tmp, 0o755)
            os.replace(tmp, path)
            return path
        except Exception as e:  # noqa: BLE001
            _log.info("Away from home (this TV): the server's program couldn't be fetched: %s", type(e).__name__)
            return have

    # -- the program ----------------------------------------------------------
    def _argv(self, path: str) -> List[str]:
        argv = [helper_path() or path, "-dir", os.path.abspath(STATE_DIR), "-forward", self._target,
                "-listen", DOOR, "-name", self._name]
        if self._control:
            argv += ["-control", self._control]
        return argv

    def _has_place(self) -> bool:
        return os.path.isfile(os.path.join(STATE_DIR, "tailscaled.state"))

    def _offer_now(self) -> Dict[str, Any]:
        """The server's offer, asked again when the last answer is old."""
        every = ASK_EVERY_RUNNING_S if self._running_as else ASK_EVERY_S
        if not self._offer_at or time.monotonic() - self._offer_at >= every:
            self._offer, self._offer_at = self._ask_offer(), time.monotonic()
        return self._offer

    def tick(self, kept_first: bool = False) -> str:
        """One look. What happened, in a word (for the tests and the log).
        `kept_first`: at the player's start, a TV that has its place uses
        what its server said last without asking (the door opens before
        anything waits on a server that may not answer here)."""
        conf = self._conf() or {}
        want = wanted(conf)
        if kept_first and want is True and self._has_place() and _read_offer().get("offered"):
            self._offer, self._offer_at = _read_offer(), time.monotonic() - ASK_EVERY_S + 20
        if want is not True:
            self._offer_at = 0.0                 # turned on again: the server is asked at once
            if want is False and (self._running_as or self._has_place()):
                self.leave()                     # its owner said no after all
                return "left"
            if self._running_as:
                self.sup.stop()
                self._running_as = []
                return "stopped"
            return "not wanted"
        offer = self._offer_now()
        if not offer.get("offered"):
            return "not offered"
        target = str(offer.get("server") or offer.get("server_address") or "")
        if not target:
            return "not offered"
        if self._fetch_helper(offer.get("helpers")) is None:
            return "no program"
        name, control = my_name(conf), str(offer.get("control") or "")
        now = [target, name, control]
        if self._running_as == now:
            return "running"
        # Not running, or under an old name, or to where the server was.
        if self._running_as:
            self.sup.stop()
        self._target, self._name, self._control = target, name, control
        key = ""
        if not self._has_place():
            try:
                got = self._http("POST", self.master_url + "/system/away/join", json={"name": name})
                if got.status_code != 200 or not (got.json() or {}).get("key"):
                    return "no key"
                key = str(got.json()["key"])
            except Exception:  # noqa: BLE001
                return "no key"          # away from home with no place yet: asked again at home
        self._running_as = now if self.sup.start(key) else []
        return "started" if self._running_as else "no program"

    def write_status(self, did: str) -> None:
        """What the TV's Settings shows (another process reads it)."""
        said = self.sup.said() if self._running_as else {}
        up = said.get("state") == "Running" and said.get("forward")
        now = {"did": did, "state": str(said.get("state") or "Off"),
               "name": str(said.get("name") or "").split(".")[0],
               "door": f"http://{said['forward']}" if up else "",
               "offered": bool(self._offer.get("offered")) if self._offer_at else None}
        if now == self._wrote:
            return
        try:
            os.makedirs(ROOT, exist_ok=True)
            tmp = STATUS_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(now, f)
            os.replace(tmp, STATUS_PATH)
            self._wrote = now
        except OSError:
            pass

    def door_opened(self) -> bool:
        """The door just opened. A TV that started somewhere its server's
        address doesn't answer (carried to the office, a holiday home) goes
        through it now, rather than after the few minutes of misses the
        address switching waits for a server that only blinked. True when
        the TV moved (it is starting again at the door)."""
        from krevon import server_addresses as sa
        if sa.ping_id(self.master_url, timeout=sa.HOME_TIMEOUT_S):
            return False                          # the server answers where the TV already asks
        better = sa.find_better(self.master_url)
        if not better:
            return False
        sa.move(better)
        return True

    def _run(self) -> None:
        was = ""
        while not self._stop.is_set():
            try:
                did = self.tick()
                if did != was and did not in ("running", "not wanted"):
                    _log.info("Away from home (this TV): %s", did)
                was = did
                self.write_status(did)
                up = bool(door_url())
                if up and not self._door_up:
                    self.door_opened()
                self._door_up = up
            except Exception as e:  # noqa: BLE001
                _log.info("Away from home (this TV): %s", e)
            self._stop.wait(CHECK_EVERY_S)

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="away-player", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self.sup.stop()
        self._running_as = []
        self.write_status("stopped")

    def leave(self) -> None:
        """Its owner said no after all: the server takes this TV off the
        network (asked first, while the TV can still reach it), and the TV
        signs out and forgets its place. Said yes again later, it joins
        afresh."""
        try:
            self._http("POST", self.master_url + "/system/away/leave")
        except Exception:  # noqa: BLE001
            pass                                  # unpairing removes it too
        self.sup.logout()                         # and what was kept of its place is removed
        self._running_as = []


# -- an invite: a TV that has never seen its server --------------------------

def use_invite(code: str, name: str = "", wait_s: float = 60.0, http=None) -> Dict[str, Any]:
    """Set this TV up with an invite its server's owner made
    (krevon/away_invite.py): join the owner's network with the invite's
    key, reach the server through the door, show it the invite, and keep
    the pairing it answers with. The TV's server is then the door
    (http://127.0.0.1:7977) and Away from home is on.

    For the TV's own set-up page (POST /system/setup/invite). Returns
    {"master_url", "name"}; raises away_invite.Problem with words for the
    person at the page. `name`: this TV's own name, when it has one yet."""
    import shutil
    import sys
    from krevon import away_invite, away_join, master_pairing
    invite = away_invite.read_code(code)
    if helper_path() is None:
        raise away_invite.Problem(
            "This TV can't use an invite yet. A Linux TV is handed the small program that joins "
            "your network by its server, the first time the two meet at home. Set this TV up "
            "at home once; after that it works anywhere.", 409)
    own = " ".join(str(name or "").split())
    if not own:
        try:
            own = socket.gethostname().split(".")[0]
        except Exception:  # noqa: BLE001
            own = ""
    net_name = away_join.device_name(own)
    control = str(invite.get("control") or "")
    # Whatever place this TV had (another server's) is not this one.
    shutil.rmtree(STATE_DIR, ignore_errors=True)

    def argv(path: str) -> List[str]:
        out = [helper_path() or path, "-dir", os.path.abspath(STATE_DIR), "-forward", invite["server"],
               "-listen", DOOR, "-name", net_name]
        return out + (["-control", control] if control else [])

    sup = away_net.Supervisor(argv=argv, state_dir=STATE_DIR, server=False,
                              what="Away from home (this TV, an invite)", program=helper_path)

    def give_up(words: str, status: int = 502):
        sup.logout()
        shutil.rmtree(STATE_DIR, ignore_errors=True)
        raise away_invite.Problem(words, status)

    if not sup.start(invite["key"]):
        raise away_invite.Problem("This TV has no program to join with.", 409)
    end = time.monotonic() + wait_s
    said: Dict[str, Any] = {}
    while time.monotonic() < end:
        said = sup.said()
        if said.get("state") == "Running" and said.get("forward"):
            break
        time.sleep(0.3)
    else:
        _log.info("Away from home (this TV): an invite didn't join (%s %s)", said.get("state"), said.get("error"))
        give_up("This TV couldn't join with that invite. It may have been used already, or have run out. "
                "Ask for a new one, and check this TV is online.")
    door = f"http://{said['forward']}"
    body = {"token": away_invite.token_of(invite["key"]), "name": own,
            "platform": "windows" if sys.platform == "win32" else "linux",
            "device": master_pairing.device_id()}
    got = None
    for attempt in range(4):             # the way to the server can take a few seconds to come up
        try:
            if http is not None:
                got = http("POST", door + "/system/away/invite/redeem", json=body)
            else:
                import requests
                got = requests.post(door + "/system/away/invite/redeem", json=body, timeout=(6, 20))
            break
        except Exception:  # noqa: BLE001
            time.sleep(2 if attempt < 2 else 4)
    if got is None:
        give_up("This TV joined, but the server didn't answer. Check the server is on, and try again.")
    try:
        answer = got.json() if got.content else {}
    except ValueError:
        answer = {}
    if got.status_code != 200 or not answer.get("token"):
        give_up(str(answer.get("detail") or f"The server didn't take that invite ({got.status_code}). Ask for a new one."),
                got.status_code if got.status_code in (404, 429) else 502)
    master_pairing.store_token(str(answer["token"]), door, str(answer.get("player_id") or ""), own)
    offer = dict(answer.get("offer") or {})
    offer.setdefault("server", invite["server"])
    offer["offered"] = True
    if not offer.get("server"):
        offer["server"] = invite["server"]
    _write_offer(offer)
    set_wanted(True)
    # The player starts again once set-up is saved, and opens the door
    # itself then (start_singleton): this one closes, the TV's place stays.
    sup.stop()
    _log.info("Away from home (this TV): set up with an invite, on the network as %s", net_name)
    return {"master_url": door, "name": str(answer.get("name") or net_name)}


_AGENT: Optional[Agent] = None


def start_singleton(master_url: str, conf_reader=read_conf, wait_s: float = 8.0) -> Optional[Agent]:
    """Start watching, at the player's start and before anything asks for
    its server (a TV only; nothing happens until its owner says yes and
    its server offers it). A TV that has its place on the network opens
    the door first and waits a few seconds for it: away from home, the
    door is how everything after this reaches the server."""
    global _AGENT
    if _AGENT is not None or not master_url:
        return _AGENT
    _AGENT = agent = Agent(master_url, conf_reader)
    try:
        did = agent.tick(kept_first=True)
        if did == "started":
            end = time.monotonic() + wait_s
            while time.monotonic() < end and not door_url():
                time.sleep(0.1)
            agent._door_up = bool(door_url())        # noqa: SLF001 — open from the start: nothing to move for
        agent.write_status(did)
    except Exception as e:  # noqa: BLE001
        _log.info("Away from home (this TV): %s", e)
    agent.start()
    return agent


def status() -> Dict[str, Any]:
    """For the TV's Settings: is it on the network, as what."""
    agent = _AGENT
    said = agent.sup.said() if agent else {}
    return {"state": str(said.get("state") or "Off"),
            "name": str(said.get("name") or "").split(".")[0],
            "door": door_url()}


def _reset_for_tests() -> None:
    global _AGENT
    if _AGENT is not None:
        try:
            _AGENT.stop()
        except Exception:  # noqa: BLE001
            pass
    _AGENT = None
