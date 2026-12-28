"""Pairing TVs with the master.

A player downloads the whole database, every station config and the key
that unlocks the media library from the master. Those endpoints used to
answer anyone who could reach the port (release review 2026-11-28). Now a
player has to be PAIRED first:

  1. The TV asks to pair (POST /system/pairing/request) and shows a short
     code on its screen while it waits.
  2. An admin sees the request on the master's Clients page — the TV's
     name, its address and that same code — and approves it.
  3. The TV's next poll collects a long random token, once. It sends the
     token (X-Krevon-Player-Token) on every request to the master.

Nothing is typed on the TV, and the admin can check the code on the
screen matches before approving. A token can be revoked at any time.

Master side only. The token itself is never stored — only its SHA-256.
Pending requests live in memory (a master restart just makes the TV ask
again); paired players persist in runtime/paired_players.json (0600).

One device, one entry (2026-12-09: a server had 25 paired for about 10
devices; every reinstall or test install added one). A device sends a
fixed ID of its own with its request (`device`: random and kept in the
Keychain on iPhone, iPad and Apple TV, from the machine's ID on Linux,
Windows and the Mac). Only its SHA-256 is kept. Approving a device that
was paired before replaces its old entry; the admin still approves (an
ID alone, copied, must not let anything in). And the server forgets a
device it hasn't heard from in FORGET_UNSEEN_DAYS, or one approved that
never connected in FORGET_NEVER_SEEN_DAYS (forget_unseen, nightly).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import threading
import time
from typing import Any, Dict, List, Optional

_log = logging.getLogger("Krevon.player_pairing")

STORE_PATH = os.path.join("runtime", "paired_players.json")
TOKEN_HEADER = "X-Krevon-Player-Token"
# The same token as a cookie: a player's web view that can't add a header
# to what a page loads by itself (a picture, a sound). The Mac player sets
# it for the server's own pages, where the page's scripts can't read it
# (2026-12-13: its Guide had its data and no pictures). The Linux and
# Windows players add the header to every request of their web view.
TOKEN_COOKIE = "krevon_player_token"

REQUEST_TTL_SECONDS = 15 * 60
MAX_PENDING = 20                 # all TVs asking at once
MAX_PENDING_PER_IP = 3
_LAST_SEEN_WRITE_EVERY = 600     # don't rewrite the file on every request
FORGET_UNSEEN_DAYS = 45
FORGET_NEVER_SEEN_DAYS = 7

_lock = threading.RLock()
_players: Optional[Dict[str, Dict[str, Any]]] = None
_requests: Dict[str, Dict[str, Any]] = {}
_last_seen_written: Dict[str, float] = {}


class PairingError(Exception):
    """A pairing action that can't be done; `status` is the HTTP code."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _clean(text: Any, limit: int) -> str:
    """Names come from the network and are shown to an admin: printable,
    single-line, bounded."""
    s = "".join(ch for ch in str(text or "") if ch.isprintable())
    return " ".join(s.split())[:limit]


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------

def _load() -> Dict[str, Dict[str, Any]]:
    global _players
    if _players is None:
        try:
            with open(STORE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            players = data.get("players") if isinstance(data, dict) else None
            _players = players if isinstance(players, dict) else {}
        except FileNotFoundError:
            _players = {}
        except Exception as e:  # noqa: BLE001
            # Unreadable ≠ empty: refuse to overwrite it with nothing.
            raise PairingError(f"paired players file unreadable: {e}", 500)
    return _players


def _save() -> None:
    players = _load()
    os.makedirs(os.path.dirname(STORE_PATH) or ".", exist_ok=True)
    tmp = STORE_PATH + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        json.dump({"players": players}, f, indent=2, sort_keys=True)
    os.replace(tmp, STORE_PATH)


def _public(pid: str, rec: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": pid,
        "name": rec.get("name") or "",
        "platform": rec.get("platform") or "",
        "created": rec.get("created"),
        "approved_by": rec.get("approved_by") or "",
        "last_seen": rec.get("last_seen"),
        "last_ip": rec.get("last_ip") or "",
        # A phone signed in by a person (sign_in): whose it is
        # (docs/profiles-scope.md). Empty for a TV.
        "user_id": rec.get("user_id") or "",
    }


# ---------------------------------------------------------------------------
# Is pairing enforced here?
# ---------------------------------------------------------------------------

def enforced() -> bool:
    """True when unpaired callers are refused. Always on for a new
    install; main_config "require_paired_players": false exists so a
    household that is already running can pair its TVs first."""
    try:
        from krevon.station_manager import StationManager
        conf = StationManager().server_conf or {}
        return conf.get("require_paired_players") is not False
    except Exception:  # noqa: BLE001
        return True


# ---------------------------------------------------------------------------
# Requests (TV side of the handshake)
# ---------------------------------------------------------------------------

def _expire_requests(now: float) -> None:
    for rid in [r for r, rec in _requests.items()
                if now - rec["created"] > REQUEST_TTL_SECONDS]:
        _requests.pop(rid, None)


def _device_sha(platform: str, device: Any) -> str:
    device = _clean(device, 128)
    return _sha(f"{platform}\n{device}") if device else ""


def _same_device(device_sha: str, skip: str = "") -> List[str]:
    """Paired players that are this device (an earlier install of it)."""
    if not device_sha:
        return []
    return [pid for pid, rec in _load().items()
            if pid != skip and rec.get("device_sha") == device_sha]


def create_request(name: str, platform: str = "", ip: str = "",
                   device: str = "") -> Dict[str, Any]:
    name = _clean(name, 63) or "Krevon TV"
    platform = _clean(platform, 24)
    ip = _clean(ip, 64)
    device_sha = _device_sha(platform, device)
    now = time.time()
    with _lock:
        _expire_requests(now)
        # A TV that asks again (it restarted) replaces its old request
        # instead of stacking a second row for the admin.
        for rid in [r for r, rec in _requests.items()
                    if rec["ip"] == ip and rec["name"] == name
                    and rec["status"] == "pending"]:
            _requests.pop(rid, None)
        mine = [r for r in _requests.values() if r["ip"] == ip]
        if len(mine) >= MAX_PENDING_PER_IP or len(_requests) >= MAX_PENDING:
            raise PairingError(
                "Too many pairing requests are waiting. Approve or deny "
                "them on the server's Clients page, then try again.", 429)
        rid = secrets.token_urlsafe(12)
        poll_secret = secrets.token_urlsafe(24)
        code = f"{secrets.randbelow(10_000):04d}"
        _requests[rid] = {
            "name": name, "platform": platform, "ip": ip, "code": code,
            "poll_sha": _sha(poll_secret), "created": now,
            "status": "pending", "token": None, "player_id": None,
            "device_sha": device_sha,
        }
    _log.info("pairing requested by '%s' (%s) from %s — code %s",
              name, platform or "?", ip or "?", code)
    return {"request_id": rid, "poll_secret": poll_secret, "code": code,
            "expires_in": REQUEST_TTL_SECONDS}


def poll(request_id: str, poll_secret: str) -> Dict[str, Any]:
    """The TV asks how its request is doing. An approved request hands the
    token over exactly once and is then forgotten."""
    now = time.time()
    with _lock:
        _expire_requests(now)
        rec = _requests.get(str(request_id or ""))
        if rec is None or not secrets.compare_digest(
                rec["poll_sha"], _sha(str(poll_secret or ""))):
            # Same answer for "never existed", "expired" and "wrong secret".
            return {"status": "expired"}
        if rec["status"] == "approved":
            _requests.pop(request_id, None)
            return {"status": "approved", "token": rec["token"],
                    "player_id": rec["player_id"]}
        if rec["status"] == "denied":
            _requests.pop(request_id, None)
            return {"status": "denied"}
        return {"status": "pending",
                "expires_in": int(REQUEST_TTL_SECONDS - (now - rec["created"]))}


# ---------------------------------------------------------------------------
# Admin side
# ---------------------------------------------------------------------------

def list_requests() -> List[Dict[str, Any]]:
    """Pending requests; `replaces` names the entry an approval takes the
    place of (this device paired before)."""
    now = time.time()
    with _lock:
        _expire_requests(now)
        try:
            players = _load()
        except PairingError:
            players = {}
        out = []
        for rid, r in _requests.items():
            if r["status"] != "pending":
                continue
            before = [players[pid].get("name") or "" for pid in
                      _same_device(r.get("device_sha") or "")] if players else []
            out.append({"request_id": rid, "name": r["name"],
                        "platform": r["platform"], "ip": r["ip"],
                        "code": r["code"], "created": r["created"],
                        "expires_in": int(REQUEST_TTL_SECONDS - (now - r["created"])),
                        "replaces": before[0] if before else None})
        return sorted(out, key=lambda r: r["created"])


def _new_player(name: str, platform: str, approved_by: str, ip: str = "",
                device_sha: str = "", user_id: str = "") -> Dict[str, str]:
    token = secrets.token_urlsafe(32)
    pid = secrets.token_hex(8)
    players = _load()
    players[pid] = {
        "name": name, "platform": platform, "token_sha": _sha(token),
        "created": time.time(), "approved_by": approved_by,
        "last_seen": None, "last_ip": ip,
    }
    if user_id:
        players[pid]["user_id"] = user_id
    if device_sha:
        players[pid]["device_sha"] = device_sha
        # The same device paired before (reinstalled, set up again): its
        # new entry takes the old one's place.
        for old in _same_device(device_sha, skip=pid):
            gone = players.pop(old, None) or {}
            _last_seen_written.pop(old, None)
            # Its place on the owner's network (Away from home) is the same
            # device's: it goes with the new entry, so unpairing that one
            # still takes the device off the network.
            try:
                from krevon import away_join
                away_join.carry(old, pid)
            except Exception:  # noqa: BLE001
                pass
            _log.info("pairing: '%s' replaces its earlier pairing '%s' "
                      "(player %s)", name, gone.get("name"), old)
    _save()
    return {"player_id": pid, "token": token}


def approve(request_id: str, approved_by: str = "") -> Dict[str, Any]:
    with _lock:
        _expire_requests(time.time())
        rec = _requests.get(str(request_id or ""))
        if rec is None or rec["status"] != "pending":
            raise PairingError("That pairing request is gone — ask the TV "
                               "to try again.", 404)
        made = _new_player(rec["name"], rec["platform"],
                           _clean(approved_by, 64), rec["ip"],
                           rec.get("device_sha") or "")
        rec.update(status="approved", token=made["token"],
                   player_id=made["player_id"])
        _log.info("pairing approved: '%s' from %s by %s (player %s)",
                  rec["name"], rec["ip"] or "?", approved_by or "?",
                  made["player_id"])
        return _public(made["player_id"], _load()[made["player_id"]])


def sign_in(user_id: str, username: str, name: str, platform: str = "",
            ip: str = "", device: Any = "") -> Dict[str, str]:
    """A phone paired by its person signing in (2026-12-10): the username
    and password prove it, so no code and no admin. The pairing is that
    person's; their password changed or the person deleted, it goes
    (revoke_for_user). Returns {"player_id", "token"}."""
    if not user_id:
        raise PairingError("No such person.", 401)
    plat = _clean(platform, 24)
    with _lock:
        made = _new_player(_clean(name, 63) or "Krevon phone", plat,
                           _clean(username, 64), ip,
                           _device_sha(plat, device), user_id=user_id)
    _log.info("pairing: '%s' signed in as %s from %s (player %s)",
              name, username, ip or "?", made["player_id"])
    return made


def invited(name: str, platform: str = "", invited_by: str = "", ip: str = "",
            device: Any = "", user_id: str = "") -> Dict[str, str]:
    """A device let in by an invite the server's owner made for it
    (krevon/away_invite.py, 2026-12-13): the invite was the approval, so
    there is no code on a screen and nothing left to approve. Listed as
    approved by whoever made the invite; an invite made for a person makes
    the device theirs (`user_id`, as a sign-in does: `invited_by` is then
    that person). Returns {"player_id", "token"}."""
    plat = _clean(platform, 24)
    with _lock:
        made = _new_player(_clean(name, 63) or "Krevon device", plat,
                           _clean(invited_by, 64) or "invite", ip,
                           _device_sha(plat, device), user_id=user_id)
    _log.info("pairing: '%s' came in by an invite from %s (player %s)",
              name, ip or "?", made["player_id"])
    return made


def revoke_for_user(user_id: str) -> int:
    """Every device signed in as this person, gone (their password
    changed, or the person was deleted). Returns how many."""
    if not user_id:
        return 0
    with _lock:
        try:
            players = _load()
        except PairingError:
            return 0
        gone = [pid for pid, rec in players.items() if rec.get("user_id") == user_id]
        for pid in gone:
            players.pop(pid, None)
            _last_seen_written.pop(pid, None)
        if gone:
            _save()
            _log.info("pairing: %d device(s) signed in as user %s signed out", len(gone), user_id)
        return len(gone)


def deny(request_id: str) -> None:
    with _lock:
        rec = _requests.get(str(request_id or ""))
        if rec is None or rec["status"] != "pending":
            raise PairingError("That pairing request is gone.", 404)
        rec["status"] = "denied"
        _log.info("pairing denied: '%s' from %s", rec["name"], rec["ip"] or "?")


def issue_token(name: str, platform: str = "", approved_by: str = "") -> Dict[str, str]:
    """Pair a player without the on-screen handshake — for an operator with
    shell access to both boxes. Returns {"player_id", "token"}."""
    with _lock:
        return _new_player(_clean(name, 63) or "Krevon TV", _clean(platform, 24),
                           _clean(approved_by, 64) or "shell")


def list_players() -> List[Dict[str, Any]]:
    with _lock:
        return sorted((_public(pid, rec) for pid, rec in _load().items()),
                      key=lambda p: (p["name"].lower(), p["created"] or 0))


def revoke(player_id: str) -> None:
    with _lock:
        players = _load()
        rec = players.pop(str(player_id or ""), None)
        if rec is None:
            raise PairingError("No such paired TV.", 404)
        _save()
        _log.info("pairing revoked: '%s' (player %s)", rec.get("name"), player_id)
    # Away from home: a device that had joined its owner's Tailscale
    # network through this server leaves it too (krevon/away_join.py).
    try:
        from krevon import away_join
        threading.Thread(target=away_join.forget, args=(str(player_id),), name="away-forget", daemon=True).start()
    except Exception:  # noqa: BLE001
        pass


def _count_unseen_day(rec: Dict[str, Any], now: float) -> int:
    """The days this server was on without hearing from a device since it
    was last heard from (or approved): one is added per day the nightly
    job runs, none for a day the server was off."""
    since = float(rec.get("last_seen") or rec.get("created") or now)
    if rec.get("unseen_since") != since:
        rec["unseen_since"], rec["unseen_days"] = since, 0
        rec.pop("unseen_counted", None)
    today = time.strftime("%Y-%m-%d", time.localtime(now))
    if now - since > 86400 and rec.get("unseen_counted") != today:
        rec["unseen_days"] = int(rec.get("unseen_days") or 0) + 1
        rec["unseen_counted"] = today
    return int(rec.get("unseen_days") or 0)


def forget_unseen(now: Optional[float] = None) -> Dict[str, Any]:
    """Unpair devices not heard from in FORGET_UNSEEN_DAYS, and ones
    approved that never connected in FORGET_NEVER_SEEN_DAYS. A device
    forgotten that comes back shows its pairing code again.

    Only days this server was on count (_count_unseen_day). By the
    calendar alone, a server switched off for two months forgot every
    device at its next start: the job was overdue and ran before any of
    them could be heard from."""
    now = time.time() if now is None else now
    forgotten = []
    with _lock:
        players = _load()
        before = {pid: (rec.get("unseen_since"), rec.get("unseen_days"))
                  for pid, rec in players.items()}
        for pid, rec in list(players.items()):
            limit = FORGET_UNSEEN_DAYS if rec.get("last_seen") else FORGET_NEVER_SEEN_DAYS
            try:
                days = _count_unseen_day(rec, now)
                stale = days >= limit and now - float(rec["unseen_since"]) > limit * 86400
            except (TypeError, ValueError):
                stale = False
            if stale:
                players.pop(pid, None)
                _last_seen_written.pop(pid, None)
                forgotten.append(rec.get("name") or pid)
        if forgotten or any(before[pid] != (rec.get("unseen_since"), rec.get("unseen_days"))
                            for pid, rec in players.items()):
            _save()
    if forgotten:
        _log.info("pairing: forgot %d device(s) not seen in %d days: %s",
                  len(forgotten), FORGET_UNSEEN_DAYS, ", ".join(forgotten))
    return {"forgotten": len(forgotten), "names": forgotten,
            "unseen_days": FORGET_UNSEEN_DAYS}


def register_housekeeping_tasks() -> None:
    """Nightly, on a master (a player's own list is empty)."""
    from krevon import housekeeping_io, housekeeping_registry
    housekeeping_registry.register("paired_devices_sweep", forget_unseen)
    housekeeping_io.upsert_task("paired_devices_sweep",
                                schedule_kind="daily_at",
                                schedule_value="03:35", enabled=True)


# ---------------------------------------------------------------------------
# Checking a request
# ---------------------------------------------------------------------------

def verify_token(token: Optional[str], ip: str = "") -> Optional[Dict[str, Any]]:
    if not token or not isinstance(token, str):
        return None
    digest = _sha(token.strip())
    now = time.time()
    with _lock:
        try:
            players = _load()
        except PairingError:
            return None
        for pid, rec in players.items():
            if secrets.compare_digest(str(rec.get("token_sha") or ""), digest):
                rec["last_seen"] = now
                if ip:
                    rec["last_ip"] = ip
                if now - _last_seen_written.get(pid, 0) > _LAST_SEEN_WRITE_EVERY:
                    _last_seen_written[pid] = now
                    try:
                        _save()
                    except OSError as e:
                        _log.info("could not record last-seen for %s: %s", pid, e)
                return _public(pid, rec)
    return None


def player_from_request(request) -> Optional[Dict[str, Any]]:
    """The paired player making this request, or None."""
    try:
        token = request.headers.get(TOKEN_HEADER)
    except Exception:  # noqa: BLE001
        return None
    if not token:
        try:
            token = (getattr(request, "cookies", None) or {}).get(TOKEN_COOKIE)
        except Exception:  # noqa: BLE001
            token = None
    if not token:
        return None
    state = getattr(request, "state", None)
    if state is not None and getattr(state, "_krevon_player_checked", False):
        return getattr(state, "krevon_player", None)
    try:
        from krevon.server.api._rate_limit import client_ip
        ip = client_ip(request)
    except Exception:  # noqa: BLE001
        ip = ""
    player = verify_token(token, ip)
    if state is not None:
        try:
            state._krevon_player_checked = True
            state.krevon_player = player
        except Exception:  # noqa: BLE001
            pass
    return player


def _reset_for_tests() -> None:
    global _players
    with _lock:
        _players = None
        _requests.clear()
        _last_seen_written.clear()
