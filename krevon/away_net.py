"""Away from home: the server on its owner's own Tailscale network (2026-12-12).

Reaching a Krevon server from outside the house used to mean installing
Tailscale on the server AND on every TV and phone, or opening the router.
With "Away from home" on (Features → Network) the server itself joins its
owner's Tailscale network as one device: the owner signs in once, at a link
this page shows, and the server answers there. Nothing is opened on the
router and the server gets no public address.

How it is done: a small program, `krevon-away` (away/main.go: Tailscale's own
library inside a program, no VPN on the computer), is started and kept
running here. It joins the network, listens there on the server's port (and
on https://<its name> where the network gives out certificates) and passes
each request to the server on this machine, marked as passed on: such a
request gets no trust for "being on this machine" or "on the home network"
(krevon/request_trust.py), only what a paired TV's token or a sign-in gives.
It publishes nothing to the internet unless its owner turns "Portal from
anywhere" on (`away_public` in main_config, the same card): then the
program also answers at https://<its name> on the public internet, through
Tailscale Funnel, so the portal opens in any browser with nothing
installed. Requests that come in that way are marked, and the server gives
them the portal only (krevon/public_portal.py): no video, no database,
nothing a TV or phone uses. The network has to allow it first (HTTPS
certificates, and Funnel for Krevon's devices in its access rules):
krevon/away_tailscale.py does both with an access token the owner pastes.

The program says how it is doing on its standard output, one JSON object a
line, and takes "logout" and "quit" on its standard input: no extra port and
no file. What it knows of the network (this device's key) is kept in
runtime/away/, readable by the server's user only.

Whose network: the owner's own Tailscale account, free for a household.
`away_control_url` in main_config points it at another control server
instead (Headscale, the owner's own).
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional

_log = logging.getLogger("Krevon.away_net")

FEATURE = "away_net"
STATE_DIR = os.path.join("runtime", "away")
DEFAULT_NAME = "krevon"
BINARY = "krevon-away.exe" if os.name == "nt" else "krevon-away"
# No word from the program for this long: it is not answering.
QUIET_AFTER_S = 45.0
RESTART_AFTER_S = (5.0, 15.0, 60.0)       # it stopped by itself: again after…

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _conf() -> dict:
    try:
        from krevon.station_manager import StationManager
        return StationManager().server_conf or {}
    except Exception:  # noqa: BLE001
        return {}


def enabled(conf: Optional[dict] = None) -> bool:
    c = conf if conf is not None else _conf()
    return bool((c.get("features") or {}).get(FEATURE, False))


def binary() -> Optional[str]:
    """The program's path, or None when this install has none (a server
    built without it: the switch says so)."""
    named = (os.environ.get("KREVON_AWAY_BINARY") or "").strip()
    if named:
        return named if os.path.isfile(named) else None
    for path in (os.path.join(_ROOT, "away", "bin", BINARY),
                 os.path.join(os.path.dirname(sys.executable), BINARY)):
        if os.path.isfile(path):
            return path
    return shutil.which(BINARY)


def available() -> bool:
    return binary() is not None


_ARCH = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}


def kind() -> str:
    """This computer's kind, as the program is built for it: "linux-amd64",
    "windows-amd64", "darwin-arm64"…"""
    import platform
    machine = platform.machine().lower()
    return f"{platform.system().lower()}-{_ARCH.get(machine, machine)}"


def tv_binaries() -> Dict[str, str]:
    """The copies this server can hand its TVs, by kind: its own, and the
    ones built for other kinds of TV (away/build.sh tvs), in a folder per
    kind beside it."""
    found: Dict[str, str] = {}
    own = binary()
    folders = [(os.environ.get("KREVON_AWAY_TV_DIR") or "").strip(),
               os.path.join(_ROOT, "away", "bin", "tv"),
               os.path.join(os.path.dirname(os.path.realpath(own)), "away-tv") if own else "",
               "/usr/local/share/krevon-away"]
    for folder in folders:
        if not folder or not os.path.isdir(folder):
            continue
        for name in sorted(os.listdir(folder)):
            for file in ("krevon-away", "krevon-away.exe"):
                path = os.path.join(folder, name, file)
                if os.path.isfile(path):
                    found.setdefault(name, path)
    if own:
        found[kind()] = own
    return found


def clean_name(value) -> str:
    """A name as a device on the network can have it: lower-case letters,
    digits and hyphens, 63 at most ("" when nothing is left)."""
    return re.sub(r"[^a-z0-9-]+", "-", str(value or "").strip().lower()).strip("-")[:63].strip("-")


def device_name(conf: Optional[dict] = None) -> str:
    """The name the server asks for on the network (its owner's choice on
    Features, "krevon" otherwise). The network adds a number when another
    of the owner's devices already has it."""
    c = conf if conf is not None else _conf()
    return clean_name(c.get("away_hostname")) or DEFAULT_NAME


def control_url(conf: Optional[dict] = None) -> str:
    c = conf if conf is not None else _conf()
    url = str(c.get("away_control_url") or "").strip()
    return url if url.startswith(("https://", "http://")) else ""


def public_wanted(conf: Optional[dict] = None) -> bool:
    """Portal from anywhere: its owner turned it on."""
    c = conf if conf is not None else _conf()
    return c.get("away_public") is True


def _port(conf: Optional[dict] = None) -> int:
    try:
        from krevon import listen_port
        return int(listen_port.port(conf if conf is not None else _conf()))
    except Exception:  # noqa: BLE001
        return 7979


def _argv(path: str, conf: dict) -> List[str]:
    port = _port(conf)
    argv = [path, "-dir", os.path.abspath(STATE_DIR), "-to", f"127.0.0.1:{port}",
            "-name", device_name(conf), "-port", str(port)]
    if control_url(conf):
        argv += ["-control", control_url(conf)]
    if public_wanted(conf):
        argv += ["-public"]
    return argv


class Supervisor:
    """Keeps the program running while the switch is on."""

    def __init__(self, argv=None, state_dir: Optional[str] = None, server: bool = True,
                 what: str = "Away from home", program=None) -> None:
        # The server's (the default): its folder and arguments as this
        # module has them. A TV's (krevon/away_player.py) gives its own.
        self._argv_for = argv
        self._program = program          # () -> the program's path; a TV may have been handed its own
        self._dir = state_dir
        self._server = server
        self._what = what
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._wanted = False
        self._last: Dict[str, Any] = {}
        self._heard = 0.0
        self._thread: Optional[threading.Thread] = None
        self._failures = 0
        # A key that joins the network without a sign-in, for the next
        # start only (the device then keeps its own place).
        self._key = ""
        self._keyed = False          # the program running now was started with one

    # -- the program ------------------------------------------------------
    def _path(self) -> Optional[str]:
        return self._program() if self._program else binary()

    def _spawn(self) -> Optional[subprocess.Popen]:
        path = self._path()
        if path is None:
            return None
        folder = self.folder()
        os.makedirs(folder, exist_ok=True)
        try:
            os.chmod(folder, 0o700)
        except OSError:
            pass
        env = dict(os.environ)
        env["TS_NO_LOGS_NO_SUPPORT"] = "true"      # none of its logs go to Tailscale
        with self._lock:
            key, self._key = self._key, ""
            self._keyed = bool(key)
        if key:
            env["KREVON_AWAY_AUTHKEY"] = key        # the environment, never the command line
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        argv = self._argv_for(path) if self._argv_for else _argv(path, _conf())
        return subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, env=env, creationflags=flags)

    def folder(self) -> str:
        return self._dir or STATE_DIR

    def _run(self) -> None:
        while True:
            with self._lock:
                if not self._wanted:
                    self._thread = None
                    return
            try:
                proc = self._spawn()
            except Exception as e:  # noqa: BLE001
                _log.warning("%s couldn't start: %s", self._what, e)
                proc = None
            if proc is None:
                with self._lock:
                    self._wanted = False
                    self._thread = None
                return
            with self._lock:
                self._proc = proc
                self._last, self._heard = {"state": "Starting"}, time.monotonic()
            _log.info("%s: started", self._what)
            was = ""
            asked_again = False
            for raw in iter(proc.stdout.readline, b""):
                try:
                    said = json.loads(raw.decode("utf-8", "replace"))
                except ValueError:
                    continue
                if not isinstance(said, dict):
                    continue
                with self._lock:
                    self._last, self._heard = said, time.monotonic()
                state = str(said.get("state") or "")
                if state != was:
                    was = state
                    if state == "Running":
                        self._failures = 0
                        _log.info("%s: on the network as %s", self._what, said.get("name") or "?")
                    elif state == "NeedsLogin" and not self._keyed:
                        _log.info("%s: waiting for its owner to sign in", self._what)
                # It asks for a sign-in (it shows the link) and was not
                # started with a key: its place was lost (the folder
                # emptied, the device removed in Tailscale). With a
                # credential of its own the server needs no one and joins
                # again by itself. (Started with a key it says NeedsLogin
                # for a moment before it is in: that is not this.)
                if self._server and state == "NeedsLogin" and said.get("auth_url") and not self._keyed and not asked_again:
                    asked_again = True
                    threading.Thread(target=_rejoin_by_itself, name="away-rejoin", daemon=True).start()
            proc.wait()
            with self._lock:
                self._proc = None
                wanted = self._wanted
                if not wanted:
                    self._thread = None
                    return
            # It stopped by itself: again, a little later each time.
            pause = RESTART_AFTER_S[min(self._failures, len(RESTART_AFTER_S) - 1)]
            self._failures += 1
            _log.info("%s: stopped by itself, starting again in %d s", self._what, int(pause))
            waited = 0.0
            while waited < pause:
                time.sleep(0.5)
                waited += 0.5
                with self._lock:
                    if not self._wanted:
                        self._thread = None
                        return

    def start(self, key: str = "") -> bool:
        """Start it (nothing happens when it is running). False when this
        install has no program to start. `key`: joins without a sign-in."""
        if self._path() is None:
            return False
        with self._lock:
            self._wanted = True
            if key:
                self._key = key
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="away-net", daemon=True)
                self._thread.start()
        return True

    def _say(self, word: str) -> bool:
        with self._lock:
            proc = self._proc
        if proc is None or proc.stdin is None:
            return False
        try:
            proc.stdin.write((word + "\n").encode())
            proc.stdin.flush()
            return True
        except (OSError, ValueError):
            return False

    def _end(self, word: str, wait_s: float) -> None:
        with self._lock:
            self._wanted = False
            proc = self._proc
        if proc is None:
            return
        self._say(word)
        try:
            proc.wait(timeout=wait_s)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass

    def stop(self) -> None:
        """Off: the server leaves the network until it is turned on again
        (it stays the same device there: no new sign-in)."""
        self._end("quit", 8.0)
        with self._lock:
            self._last = {}

    def logout(self) -> None:
        """Disconnect: the device signs out of the network and what was
        kept of it here is removed, so the next time starts with a sign-in."""
        self._end("logout", 25.0)
        with self._lock:
            self._last = {}
        shutil.rmtree(self.folder(), ignore_errors=True)

    # -- what the page shows ----------------------------------------------
    def said(self) -> Dict[str, Any]:
        with self._lock:
            last, heard, running = dict(self._last), self._heard, self._proc is not None
        if running and last and time.monotonic() - heard > QUIET_AFTER_S:
            last = dict(last, state="NotAnswering")
        return last if running else {}


_SUP = Supervisor()


def apply(conf: Optional[dict] = None) -> None:
    """The switch as it is now: the program running or not. Only a server
    does this (a TV is not reached from outside)."""
    try:
        from krevon.server.api.role_guard import is_player
        if is_player():
            return
    except Exception:  # noqa: BLE001
        pass
    if enabled(conf):
        if not _SUP.start():
            _log.info("Away from home is on, but this install has no krevon-away program")
    else:
        _SUP.stop()


def disconnect() -> None:
    _SUP.logout()


_rejoined_at = 0.0


def _rejoin_by_itself() -> None:
    """The server is asked to sign in, and has a credential of its own
    (krevon/away_tailscale.py): it joins again without anyone. At most once
    in ten minutes, so a credential Tailscale no longer takes is not asked
    over and over."""
    global _rejoined_at
    try:
        from krevon import away_tailscale
        if not away_tailscale.ready() or time.monotonic() - _rejoined_at < 600 and _rejoined_at:
            return
        _rejoined_at = time.monotonic()
        st = join_with_key(away_tailscale.join_key(device_name()))
        _log.info("Away from home: joined again by itself (%s)", st.get("state"))
    except Exception as e:  # noqa: BLE001
        _log.info("Away from home: couldn't join again by itself: %s", e)


def join_with_key(key: str, wait_s: float = 60.0) -> Dict[str, Any]:
    """The server joins the network with a key handed out by the network's
    own credential (krevon/away_tailscale.py): whatever it was there before
    (a device its owner had signed in) is signed out and forgotten first,
    so it joins afresh, as one of the network's own. Waits until it is
    there; returns the status either way."""
    _SUP.logout()
    if not _SUP.start(key):
        return status()
    end = time.monotonic() + wait_s
    while time.monotonic() < end:
        if _SUP.said().get("state") == "Running":
            break
        time.sleep(0.5)
    return status()


def restart(conf: Optional[dict] = None) -> None:
    """Start it again with what main_config says now (a new name): it is
    the same device on the network, under the new name."""
    if not enabled(conf):
        return
    _SUP.stop()
    apply(conf)


def status(conf: Optional[dict] = None) -> Dict[str, Any]:
    """For Features: is it there, on, and how the device is doing."""
    c = conf if conf is not None else _conf()
    said = _SUP.said()
    port = int(said.get("port") or _port(c))
    ips = [str(i) for i in (said.get("ips") or [])]
    v4 = next((i for i in ips if ":" not in i), "")
    name = str(said.get("name") or "")
    state = str(said.get("state") or ("Off" if not enabled(c) else "Starting"))
    running = state == "Running"
    return {
        "available": available(),
        "enabled": enabled(c),
        "state": state,
        # Where its owner signs in, while it waits for that.
        "sign_in_url": str(said.get("auth_url") or "") if state == "NeedsLogin" else "",
        "device": name.split(".")[0] if name else device_name(c),
        # The name asked for (the network may have added a number to it).
        "wanted_name": device_name(c),
        "name": name if running else "",
        "address": f"http://{v4}:{port}" if running and v4 else "",
        "https_address": f"https://{name}" if running and name and said.get("https") else "",
        "error": str(said.get("error") or ""),
        "control": control_url(c),
        # Portal from anywhere: wanted by its owner; what the program says
        # ("on", "starting", "https": the network gives out no
        # certificates, "rules": its access rules don't allow it, or why
        # else); and the address anyone can open, once it is on.
        "public": {
            "wanted": public_wanted(c),
            "state": str(said.get("public") or "") if running else "",
            "address": f"https://{name}" if running and name and said.get("public") == "on" else "",
        },
        # When its sign-in runs out ("" when it never does): a device its
        # owner signed in stays signed in for 180 days unless they turn
        # that off for it in Tailscale.
        "expires": str(said.get("expires") or "") if running else "",
        # The one-time set-up that lets TVs and phones join by themselves
        # and never expire (krevon/away_tailscale.py).
        "automatic": _automatic(),
        # The TVs and phones that were given their place through this
        # server (krevon/away_join.py), newest first.
        "devices": _devices(),
    }


def _devices() -> List[Dict[str, Any]]:
    try:
        from krevon import away_join
        rows = [{"name": str(r.get("name") or ""), "since": int(r.get("asked_at") or 0)}
                for r in away_join.joined().values() if r.get("name")]
        return sorted(rows, key=lambda r: -r["since"])
    except Exception:  # noqa: BLE001
        return []


def _automatic() -> bool:
    try:
        from krevon import away_tailscale
        return away_tailscale.ready()
    except Exception:  # noqa: BLE001
        return False


def own_ip() -> str:
    """The server's address on the network while it is there ("" otherwise)."""
    said = _SUP.said()
    if said.get("state") != "Running":
        return ""
    return next((str(i) for i in (said.get("ips") or []) if ":" not in str(i)), "")


def own_names() -> List[str]:
    """Every name and address the server is reached at through the program:
    its addresses there and its full name."""
    said = _SUP.said()
    if said.get("state") != "Running":
        return []
    out = [str(i).lower() for i in (said.get("ips") or [])]
    name = str(said.get("name") or "").strip(".").lower()
    if name:
        out.append(name)
    return out


def is_own_name(host: str) -> bool:
    """Is `host` ("name" or "name:port") the server on that network?"""
    h = (host or "").strip().lower().rstrip(".")
    if not h:
        return False
    if h.startswith("["):                       # [v6]:port
        h = h[1:].split("]", 1)[0]
    elif h.count(":") == 1:
        h = h.rsplit(":", 1)[0]
    return h in own_names()


def _reset_for_tests() -> None:
    global _SUP, _rejoined_at
    _rejoined_at = 0.0
    try:
        _SUP.stop()
    except Exception:  # noqa: BLE001
        pass
    _SUP = Supervisor()
