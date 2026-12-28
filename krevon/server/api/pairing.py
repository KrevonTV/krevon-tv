"""Pairing endpoints — see krevon/player_pairing.py for the handshake.

  TV side (no credential yet; rate-limited):
    GET  /system/pairing/status          is pairing supported / enforced here?
    POST /system/pairing/request         ask to pair → request id + on-screen code
    POST /system/pairing/poll            pending | approved (+ token, once) | denied | expired
    POST /system/pairing/sign-in         a phone: username + password → token, its person
    GET  /system/pairing/whoami          does my token still work?

  Admin side (Clients page):
    GET    /system/pairing/requests      TVs waiting for approval
    POST   /system/pairing/requests/{id}/approve
    POST   /system/pairing/requests/{id}/deny
    GET    /system/pairing/players       paired TVs
    DELETE /system/pairing/players/{id}  revoke one
"""
from __future__ import annotations

import logging
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from krevon import player_pairing
from krevon.auth import require_admin, require_admin_or_admins_phone
from krevon.server.api._rate_limit import AttemptLimiter, client_ip
from krevon.server.api.role_guard import require_master

router = APIRouter(prefix="/system/pairing", tags=["pairing"])
_log = logging.getLogger("Krevon.pairing_api")

# One TV asks a handful of times at most; a flood from one address is noise
# (or someone filling the admin's list). Requests count as "failures" here
# only to reuse the limiter's window + lockout.
_REQUEST_LIMIT = AttemptLimiter(
    max_failures=6, window_seconds=600, lockout_seconds=600,
    name="pairing request",
)


class _RequestBody(BaseModel):
    name: str = Field(default="", max_length=200)
    platform: str = Field(default="", max_length=64)
    # A fixed ID of the device (one device, one entry; player_pairing).
    device: str = Field(default="", max_length=200)


class _PollBody(BaseModel):
    request_id: str = Field(max_length=128)
    poll_secret: str = Field(max_length=256)


def _fail(e: player_pairing.PairingError) -> HTTPException:
    return HTTPException(status_code=e.status, detail=str(e))


@router.get("/status")
def pairing_status() -> Dict[str, Any]:
    """Lets a player tell a master that pairs from an older one that
    doesn't (404 here), and whether it has to pair before it can sync."""
    require_master()
    # sign_in: a phone may pair by its person signing in (profiles,
    # 2026-12-10); a phone only asks for a sign-in when the server says so.
    return {"supported": True, "required": player_pairing.enforced(), "sign_in": True}


@router.post("/request")
def pairing_request(body: _RequestBody, request: Request) -> Dict[str, Any]:
    require_master()
    ip = client_ip(request)
    _REQUEST_LIMIT.check(ip)
    _REQUEST_LIMIT.record(ip, ok=False)
    try:
        return player_pairing.create_request(body.name, body.platform, ip,
                                             body.device)
    except player_pairing.PairingError as e:
        raise _fail(e)


class _SignInBody(BaseModel):
    username: str = Field(max_length=200)
    password: str = Field(max_length=1024)
    name: str = Field(default="", max_length=200)
    platform: str = Field(default="", max_length=64)
    device: str = Field(default="", max_length=200)


@router.post("/sign-in")
def pairing_sign_in(body: _SignInBody, request: Request) -> Dict[str, Any]:
    """A phone pairs by its person signing in (profiles, 2026-12-10): the
    username and password prove it, so no code and no admin approval.
    Returns the pairing token (as an approved request's poll does) and who
    signed in. Throttled like the portal's sign-in."""
    require_master()
    from krevon import auth as kauth
    from krevon.server.api.auth import _LOGIN_LIMIT
    ip = client_ip(request)
    _LOGIN_LIMIT.check(ip)
    user = kauth.verify_password(body.username, body.password)
    if user is None:
        _LOGIN_LIMIT.record(ip, ok=False)
        raise HTTPException(status_code=401, detail="That username and password don't match.")
    _LOGIN_LIMIT.record(ip, ok=True)
    try:
        made = player_pairing.sign_in(user.id, user.username, body.name, body.platform, ip, body.device)
    except player_pairing.PairingError as e:
        raise _fail(e)
    kauth.touch_last_login(user.id)
    from krevon import profiles
    return {"status": "approved", "token": made["token"], "player_id": made["player_id"],
            "user": profiles.person_for_a_phone(user)}


@router.post("/poll")
def pairing_poll(body: _PollBody) -> Dict[str, Any]:
    require_master()
    return player_pairing.poll(body.request_id, body.poll_secret)


@router.get("/whoami")
def pairing_whoami(request: Request) -> Dict[str, Any]:
    """A player checks that its stored token is still good (it was not
    revoked, and this is the master it paired with)."""
    require_master()
    player = player_pairing.player_from_request(request)
    if player is None:
        raise HTTPException(status_code=401, detail={
            "message": "This TV is not paired with the server.",
            "pairing_required": True,
        })
    out: Dict[str, Any] = {"paired": True, "id": player["id"], "name": player["name"],
                           "sign_in": True}
    # A phone signed in as a person (profiles, 2026-12-10): who. Absent for
    # a TV, and for a phone paired before profiles (it asks to sign in).
    if player.get("user_id"):
        from krevon import auth as kauth, profiles
        person = kauth.get_user_by_id(player["user_id"])
        if person is not None:
            out["user"] = profiles.person_for_a_phone(person)
    return out


def _photo(user_id: str) -> str:
    try:
        from krevon import profile_photos
        return profile_photos.url(str(user_id or ""))
    except Exception:  # noqa: BLE001
        return ""


@router.get("/people")
def pairing_people(admin=Depends(require_admin_or_admins_phone)) -> Dict[str, Any]:
    """The server's people, for the app's "an invite for…" list: who a
    phone let in by an invite is signed in as. Names, colours and photos
    only."""
    require_master()
    from krevon import auth as kauth, profiles
    people = []
    for u in kauth.list_users():
        uid = u.get("id") if isinstance(u, dict) else getattr(u, "id", "")
        name = u.get("username") if isinstance(u, dict) else getattr(u, "username", "")
        if uid:
            people.append({"id": uid, "name": name, "colour": profiles.colour(uid), "photo": _photo(uid)})
    return {"people": people}


@router.get("/requests", dependencies=[Depends(require_admin_or_admins_phone)])
def pairing_requests() -> Dict[str, Any]:
    require_master()
    return {"requests": player_pairing.list_requests()}


@router.post("/requests/{request_id}/approve")
def pairing_approve(request_id: str, admin=Depends(require_admin_or_admins_phone)) -> Dict[str, Any]:
    require_master()
    try:
        player = player_pairing.approve(request_id, getattr(admin, "username", ""))
    except player_pairing.PairingError as e:
        raise _fail(e)
    return {"ok": True, "player": player}


@router.post("/requests/{request_id}/deny", dependencies=[Depends(require_admin_or_admins_phone)])
def pairing_deny(request_id: str) -> Dict[str, Any]:
    require_master()
    try:
        player_pairing.deny(request_id)
    except player_pairing.PairingError as e:
        raise _fail(e)
    return {"ok": True}


@router.get("/players", dependencies=[Depends(require_admin)])
def pairing_players() -> Dict[str, Any]:
    require_master()
    return {"players": player_pairing.list_players(),
            "required": player_pairing.enforced()}


@router.delete("/players/{player_id}", dependencies=[Depends(require_admin)])
def pairing_revoke(player_id: str) -> Dict[str, Any]:
    require_master()
    try:
        player_pairing.revoke(player_id)
    except player_pairing.PairingError as e:
        raise _fail(e)
    return {"ok": True}
