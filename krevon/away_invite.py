"""Away from home: an invite, for a device that has never seen its server
(2026-12-13).

A TV or phone had to reach its server once before it could be given its
place on the owner's network (krevon/away_join.py: only a paired device is
answered), so a new one could only start at home. An invite turns the order
round. The server's owner makes one on Features (Network, Away from home)
and passes it on however they like; the device that is given it joins the
owner's network FIRST, reaches the server there, and is paired on the spot:
making the invite was the approval.

An invite is a code, and the same code as a picture (a QR). Nothing else:
no website, no address anyone has to type, nothing public. The code holds

    the key      one device onto the owner's network, once, as one of
                 Krevon's own (krevon/away_tailscale.py)
    the server   its name and port on that network

and reads `KRV1-<those, packed>-<4 letters that catch a cut-off paste>`.
Whoever holds the code can use it, once, until it runs out (a day, unless
its maker says otherwise) or is cancelled; the card lists the ones waiting
and says which device used each.

An invite can be made for one of the server's people. A phone is its
person's (it pairs by that person signing in); a phone let in by such an
invite is signed in as them, with no username or password typed. Without
a person, a phone asks for its sign-in once it is in, and a TV needs none.

What the server keeps (runtime/away_invites.json, 0600): for one that is
waiting, the code itself, so the card can show it again; once used, run
out or cancelled, only who it was for and what became of it.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import secrets
import threading
import time
from typing import Any, Dict, List, Optional

_log = logging.getLogger("Krevon.away_invite")

STORE_PATH = os.path.join("runtime", "away_invites.json")
PREFIX = "KRV1-"
# The same code as a link, for the picture: a phone's camera offers to open
# it in the app, and the app's own reader takes either form.
LINK = "krevon://invite/"
DEFAULT_LIFE_S = 24 * 3600
MAX_LIFE_S = 7 * 24 * 3600
MAX_WAITING = 20
KEEP_DONE_S = 30 * 24 * 3600        # how long a used or run-out one stays on the card
_lock = threading.Lock()


class Problem(Exception):
    """Something to tell a person, in words they can act on."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# -- the code -----------------------------------------------------------------

def _check(packed: bytes) -> str:
    return hashlib.sha256(packed).hexdigest()[:4]


def make_code(key: str, server: str, control: str = "") -> str:
    """The code for a key and where the server is (`name:port` on the
    owner's network; `control` only when the network is not Tailscale's own)."""
    packed = "\n".join([key, server, control]).rstrip("\n").encode()
    return PREFIX + base64.urlsafe_b64encode(packed).decode().rstrip("=") + "-" + _check(packed)


def read_code(text: str) -> Dict[str, str]:
    """What a code holds: {"key", "server", "control"}. Takes it as it
    arrives: with the link's front, with line breaks and spaces a message
    added, in any case for the front. Raises Problem with what is wrong."""
    code = "".join(str(text or "").split())
    if code.lower().startswith(LINK):
        code = code[len(LINK):]
    if not code.upper().startswith(PREFIX):
        raise Problem("That isn't a Krevon invite. An invite starts with KRV1-.")
    body, _, check = code[len(PREFIX):].rpartition("-")
    try:
        packed = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
        parts = packed.decode().split("\n")
    except (ValueError, UnicodeDecodeError):
        packed, parts = b"", []
    if not body or len(parts) < 2 or not hmac.compare_digest(_check(packed), check.lower()):
        raise Problem("That invite isn't complete. Copy all of it, from KRV1- to its last letter.")
    key, server = parts[0].strip(), parts[1].strip()
    if not key or ":" not in server:
        raise Problem("That invite isn't complete. Copy all of it, from KRV1- to its last letter.")
    return {"key": key, "server": server, "control": parts[2].strip() if len(parts) > 2 else ""}


def token_of(key: str) -> str:
    """What a device shows the server to use its invite: made from the key,
    so the key itself is only ever given to the network."""
    return hashlib.sha256(("krevon-invite:" + key).encode()).hexdigest()


# -- kept on the server ---------------------------------------------------------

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
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, sort_keys=True)
    os.replace(tmp, STORE_PATH)


def _tidy(data: Dict[str, Dict[str, Any]], now: float) -> bool:
    """One that ran out stops being usable (its code is dropped); one that
    is done leaves the card after a month. True when anything changed."""
    changed = False
    for iid, rec in list(data.items()):
        if rec.get("state") == "waiting" and now >= float(rec.get("expires") or 0):
            rec["state"] = "ran out"
            rec["done_at"] = int(rec.get("expires") or now)
            for secret in ("code", "token", "key_id"):
                rec.pop(secret, None)
            changed = True
        if rec.get("state") != "waiting" and now - float(rec.get("done_at") or now) > KEEP_DONE_S:
            del data[iid]
            changed = True
    return changed


def _public(iid: str, rec: Dict[str, Any]) -> Dict[str, Any]:
    out = {"id": iid, "name": rec.get("name") or "", "state": rec.get("state") or "",
           "made": int(rec.get("made") or 0), "made_by": rec.get("made_by") or "",
           "expires": int(rec.get("expires") or 0)}
    if rec.get("state") == "waiting":
        out["code"] = rec.get("code") or ""
    else:
        out["done_at"] = int(rec.get("done_at") or 0)
    if rec.get("used_by"):
        out["used_by"] = rec.get("used_by")
    if rec.get("person"):
        out["person"] = rec.get("person")
    return out


def listing() -> List[Dict[str, Any]]:
    """The invites, for the card: the waiting ones first (with their code),
    then what became of the others, newest first."""
    with _lock:
        data = _load()
        if _tidy(data, time.time()):
            _save(data)
        rows = [_public(iid, rec) for iid, rec in data.items()]
    rows.sort(key=lambda r: (r["state"] != "waiting", -r["made"]))
    return rows


def create(name: str = "", made_by: str = "", life_s: int = DEFAULT_LIFE_S, user_id: str = "") -> Dict[str, Any]:
    """Make an invite for one device; with `user_id`, for a phone that is
    then signed in as that person. Raises Problem when the server can't
    (it isn't on its owner's network, or the network won't make a key)."""
    from krevon import away_join, away_tailscale
    person = None
    if user_id:
        from krevon import auth as kauth
        person = kauth.get_user_by_id(str(user_id))
        if person is None:
            raise Problem("That person is no longer on this server.", 404)
    offer = away_join.offer()
    if not offer.get("offered") or not offer.get("server"):
        raise Problem("This server isn't on your network yet. Turn Away from home on first, "
                      "and paste the access token its card asks for.", 409)
    label = " ".join(str(name or "").split())[:60] or "A device"
    life = max(600, min(int(life_s or DEFAULT_LIFE_S), MAX_LIFE_S))
    now = time.time()
    with _lock:
        data = _load()
        _tidy(data, now)
        if sum(1 for r in data.values() if r.get("state") == "waiting") >= MAX_WAITING:
            raise Problem(f"{MAX_WAITING} invites are waiting to be used. Cancel one you no longer need first.", 409)
    try:
        made = away_tailscale.invite_key(label, life)
    except away_tailscale.Problem as e:
        raise Problem(str(e), 502)
    code = make_code(made["key"], str(offer["server"]), str(offer.get("control") or ""))
    iid = secrets.token_hex(6)
    rec = {"name": label, "state": "waiting", "made": int(now), "made_by": str(made_by or "")[:64],
           "expires": int(now + life), "code": code, "token": token_of(made["key"]),
           "key_id": made.get("id") or ""}
    if person is not None:
        rec["user_id"], rec["person"] = person.id, person.username
    with _lock:
        data = _load()
        data[iid] = rec
        _save(data)
    _log.info("Away from home: an invite was made for '%s' by %s (good for %d h)",
              label, made_by or "?", round(life / 3600))
    return _public(iid, rec)


def cancel(invite_id: str) -> bool:
    """An invite that was not used is taken back: its code stops working
    here, and its key on the network too."""
    with _lock:
        data = _load()
        rec = data.get(str(invite_id or ""))
        if rec is None:
            return False
        key_id = str(rec.get("key_id") or "") if rec.get("state") == "waiting" else ""
        del data[str(invite_id)]
        _save(data)
    if key_id:
        try:
            from krevon import away_tailscale
            away_tailscale.forget_key(key_id)
        except Exception as e:  # noqa: BLE001
            _log.info("Away from home: the key of a cancelled invite could not be taken back (%s); "
                      "it runs out by itself", type(e).__name__)
    _log.info("Away from home: the invite for '%s' was cancelled", rec.get("name"))
    return True


# -- a device uses one ---------------------------------------------------------

_NETWORK = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))


def _on_network(ip: str) -> bool:
    """Whether an address is one a device has on a Tailscale network."""
    try:
        addr = ipaddress.ip_address(str(ip or "").strip())
    except ValueError:
        return False
    return any(addr in net for net in _NETWORK)


def redeem(token: str, name: str = "", platform: str = "", device: Any = "", ip: str = "") -> Dict[str, Any]:
    """A device shows its invite: it is paired (the invite was its
    approval), and the server keeps which device on the network it is, so
    unpairing it takes it off there too. Returns what an approved pairing
    returns, plus the name it goes by on the network and what
    away_join.offer says. Raises Problem when the invite isn't usable."""
    from krevon import away_join, away_net, player_pairing
    tok = str(token or "").strip().lower()
    now = time.time()
    with _lock:
        data = _load()
        if _tidy(data, now):
            _save(data)
        found = next((iid for iid, rec in data.items()
                      if rec.get("state") == "waiting" and rec.get("token")
                      and hmac.compare_digest(str(rec["token"]), tok)), None)
        if found is None:
            raise Problem("That invite can't be used: it was used already, it ran out, or it was "
                          "cancelled. Ask for a new one.", 404)
        rec = data[found]
        # Taken at once, under the lock: a code shown twice pairs one device.
        rec["state"] = "used"
        rec["done_at"] = int(now)
        for secret in ("code", "token", "key_id"):
            rec.pop(secret, None)
        _save(data)
        label, made_by = str(rec.get("name") or ""), str(rec.get("made_by") or "")
        user_id = str(rec.get("user_id") or "")
    # The person it was made for, if they are still here: the device is theirs.
    person = None
    if user_id:
        from krevon import auth as kauth
        person = kauth.get_user_by_id(user_id)
    asked = " ".join(str(name or "").split())[:63]
    # A device that only says what it is ("iPhone") is listed under what
    # its invite was made for ("Mom's iPhone").
    shown = asked if away_net.clean_name(asked) not in away_join._GENERIC else (label or asked)     # noqa: SLF001
    made = player_pairing.invited(shown or "Krevon device", platform,
                                  person.username if person is not None else made_by, ip, device,
                                  user_id=person.id if person is not None else "")
    pid = made["player_id"]
    player = {"id": pid, "name": shown, "approved_by": person.username if person is not None else made_by}
    if person is not None:
        player["user_id"] = person.id
    node = ""
    if _on_network(ip):
        try:
            from krevon import away_tailscale
            dev = away_tailscale.find(address=ip)
            if dev is not None and away_tailscale.is_ours(dev):
                node = away_tailscale._device_id(dev)        # noqa: SLF001
        except Exception:  # noqa: BLE001 — looked up again later (away_join._named)
            node = ""
    net_name = away_join.adopt(player, asked, node, joined_as=asked)
    with _lock:
        data = _load()
        if found in data:
            data[found]["used_by"] = shown
            data[found]["player"] = pid
            _save(data)
    _log.info("Away from home: the invite for '%s' was used by '%s' from %s (player %s, on the network as %s)",
              label, shown or "?", ip or "?", pid, net_name)
    offer = away_join.offer(player, asked)
    out = {"status": "approved", "token": made["token"], "player_id": pid,
           "name": net_name, "offer": offer}
    if person is not None:
        from krevon import profiles
        out["user"] = profiles.person_for_a_phone(person)
    return out


def qr_svg(code: str) -> str:
    """The code as a picture (an SVG; "" when this install can't draw one)."""
    try:
        import qrcode
        import qrcode.image.svg
        qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_L, border=2, box_size=10)
        qr.add_data(LINK + code)
        qr.make(fit=True)
        img = qr.make_image(image_factory=qrcode.image.svg.SvgPathImage)
        return img.to_string(encoding="unicode")
    except Exception as e:  # noqa: BLE001
        _log.info("Away from home: an invite's picture could not be drawn (%s)", type(e).__name__)
        return ""


def _reset_for_tests() -> None:
    with _lock:
        try:
            os.unlink(STORE_PATH)
        except OSError:
            pass
