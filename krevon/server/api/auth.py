"""HTTP endpoints for the portal login system.

Exposes:
    POST /auth/login       — username + password → session cookie
    POST /auth/logout      — clear cookie + drop session
    GET  /auth/me          — current user identity + caps (200) or 401
    GET  /auth/capabilities — full registry (group + label + id)
    POST /auth/setup       — bootstrap: create the FIRST admin (only
                              callable while there are zero users)

    Admin-only user management (under /auth/users):
    GET    /auth/users                 — list
    POST   /auth/users                 — create
    PUT    /auth/users/{id}            — update fields (incl. password)
    DELETE /auth/users/{id}            — delete

The "auth is online" assumption is checked by every gated route via
`require_*` dependencies in krevon.auth — this file just shapes the
HTTP surface around the store.
"""
from __future__ import annotations

import logging
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from krevon import auth as kauth

router = APIRouter(prefix="/auth", tags=["auth"])
_log = logging.getLogger("KREVONAUTH")


# ---------------------------------------------------------------------------
# Cookie helpers
# ---------------------------------------------------------------------------

def _set_session_cookie(response, token: str,
                        request: Optional[Request] = None) -> None:
    # Secure flag: KREVON_COOKIE_SECURE if set, otherwise per request —
    # true for a sign-in that arrived over HTTPS, false on the
    # plain-HTTP household LAN (_cookie_secure_flag).
    secure = _cookie_secure_flag(request)
    response.set_cookie(
        key=kauth.COOKIE_NAME,
        value=token,
        max_age=kauth.COOKIE_MAX_AGE_SECONDS,
        httponly=True,
        samesite="lax",
        path="/",
        secure=secure,
    )


def _cookie_secure_flag(request: Optional[Request] = None) -> bool:
    import os as _os
    env = (_os.environ.get("KREVON_COOKIE_SECURE") or "").strip().lower()
    if env in {"1", "true", "yes", "on"}:
        return True
    if env in {"0", "false", "no", "off"}:
        return False
    # Per request: a sign-in that arrived over HTTPS (the public address via
    # the Cloudflare tunnel) gets a Secure cookie; plain-HTTP LAN access
    # keeps working (wide review 2026-10-01).
    #
    # There was also a main_config "cookie_secure" read here. The key
    # was never in the schema, so it never reached server_conf and the
    # read never fired; it is gone rather than declared, because one
    # house-wide "always Secure" would break sign-in on the plain-HTTP
    # LAN address. KREVON_COOKIE_SECURE above is the override.
    if request is not None:
        try:
            if request.url.scheme == "https":
                return True
            proto = (request.headers.get("x-forwarded-proto") or "").lower()
            if proto.split(",")[0].strip() == "https":
                return True
            if '"https"' in (request.headers.get("cf-visitor") or ""):
                return True
        except Exception:  # noqa: BLE001
            pass
    return False


def _clear_session_cookie(response: JSONResponse) -> None:
    response.delete_cookie(key=kauth.COOKIE_NAME, path="/")


# ---------------------------------------------------------------------------
# Pydantic shapes
# ---------------------------------------------------------------------------

class LoginBody(BaseModel):
    username: str
    password: str


class SetupBody(BaseModel):
    username: str
    password: str = Field(min_length=kauth.MIN_PASSWORD_LENGTH)
    # The one-time code from the server's log (kauth.admin_claim_code).
    claim_code: str = ""


class CreateUserBody(BaseModel):
    username: str
    password: str = Field(min_length=kauth.MIN_PASSWORD_LENGTH)
    role: str = Field(pattern="^(admin|manager|watcher|member)$")
    # default_factory so the empty list isn't a shared module-level
    # object across instances. Pydantic v2 mostly handles this safely
    # but explicit factory matches the rest of the codebase + survives
    # any future refactor that subclasses or copies the model.
    capabilities: List[str] = Field(default_factory=list)


class UpdateUserBody(BaseModel):
    username: Optional[str] = None
    role: Optional[str] = Field(default=None, pattern="^(admin|manager|watcher|member)$")
    capabilities: Optional[List[str]] = None
    new_password: Optional[str] = Field(default=None, min_length=kauth.MIN_PASSWORD_LENGTH)


# ---------------------------------------------------------------------------
# Public endpoints (no auth required)
# ---------------------------------------------------------------------------

@router.get("/capabilities")
def list_capabilities():
    """Registry of capabilities + presets — used by the admin user-edit
    UI to render the checklist. Public so the login page can also
    show "you'll see X tabs" hints if we ever want them."""
    return {
        "capabilities": kauth.CAPABILITIES,
        "presets": kauth.PRESETS,
        # The three tiers of account, in the order the Users page lists
        # them, and which permissions are for looking after the server
        # (a watcher holds none of those).
        "roles": kauth.ROLE_WORDS,
        "managing": [c["id"] for c in kauth.CAPABILITIES if kauth.is_managing(c["id"])],
    }


def _is_player_box() -> bool:
    """True when this box is configured as a downstream player. Used
    to suppress the local bootstrap-admin flow — players sync the
    user list from master, they never own it."""
    try:
        from krevon.station_manager import StationManager
        role = (StationManager().server_conf.get("role") or "").lower()
        return role == "player"
    except Exception:  # noqa: BLE001
        return False


@router.get("/needs_setup")
def needs_setup():
    """True only on master/standalone with zero users — the login page
    pivots to the bootstrap-admin form. On a player we always return
    false: players inherit users from master via the sync flow, so a
    local admin must never be created (it would diverge from master).
    A player with no users yet just shows a normal login that will
    fail until the next sync brings the file over."""
    if _is_player_box():
        return {"needs_setup": False}
    needed = not kauth.has_any_admin()
    if needed:
        kauth.admin_claim_code()   # make sure it is in the log
    return {"needs_setup": needed, "claim_code_required": needed}


@router.post("/setup")
def setup_first_admin(body: SetupBody, request: Request):
    """Create the very first admin account. Only callable on
    master/standalone while there are zero users — once an admin
    exists OR this is a player, 409."""
    if _is_player_box():
        raise HTTPException(
            status_code=409,
            detail="this box is a player — accounts are managed on master",
        )
    if kauth.has_any_admin():
        raise HTTPException(status_code=409, detail="setup already complete")
    # Whoever creates the first admin owns the server, so it takes the
    # claim code from the server's own log — not just being first to the
    # page (release review 2026-11-28). Wrong guesses are rate-limited.
    ip = _client_ip(request)
    _CLAIM_LIMIT.check(ip)
    if not kauth.verify_admin_claim_code(body.claim_code):
        _CLAIM_LIMIT.record(ip, ok=False)
        raise HTTPException(
            status_code=403,
            detail="Claim code missing or wrong. It is printed in the "
                   "server's log (search for \"claim code\").",
        )
    _CLAIM_LIMIT.record(ip, ok=True)
    try:
        u = kauth.create_user(body.username, body.password, role="admin",
                              capabilities=[])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    # Auto-login after setup so the operator lands on the portal.
    token = kauth.create_session(u.id)
    kauth.touch_last_login(u.id)
    resp = JSONResponse({"ok": True, "user": u.to_dict()})
    _set_session_cookie(resp, token, request)
    return resp


@router.get("/users-snapshot")
def users_snapshot(request: Request):
    """Master → player sync endpoint. Returns the raw users.json so a
    player can replicate the user list locally and validate logins
    without round-tripping to master.

    Gated by `X-Krevon-Media-Auth` (the existing M2M shared secret
    used by player→master /media/* calls). Players already carry
    the secret; admins on master who want to inspect can also pass
    it. Returns password hashes (PBKDF2-600k+salt) — strong but not
    magic — so we don't want them anonymously exfiltrable on a
    single LAN-reachable URL. Hardened 2026-05-03.

    FAIL-CLOSED if the media secret hasn't been bootstrapped yet
    (fresh master before secrets_store init): refuses the request
    with 503. Was previously fail-OPEN in that window — the
    `if expected:` guard skipped the auth check entirely when the
    secret was empty/None, leaking hashes to anyone on LAN. Fixed
    2026-05-05 after review (P1).
    """
    from krevon import secrets_store
    expected = secrets_store.get_media_access_secret()
    if not expected:
        # No secret configured = master not finished bootstrapping (or
        # someone wiped runtime/secrets.json). Refuse — sharing hashes
        # without auth is never the right answer.
        raise HTTPException(
            status_code=503,
            detail=(
                "Master is not finished provisioning (no media access "
                "secret yet). Player sync will retry; admins can verify "
                "secret bootstrap completed."
            ),
        )
    provided = request.headers.get("X-Krevon-Media-Auth")
    # Constant-time compare to avoid leaking via response-time delta.
    import hmac as _hmac
    if not provided or not _hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=401, detail="missing or invalid X-Krevon-Media-Auth")
    raw = kauth._load_users_raw()  # noqa: SLF001
    users = (raw.get("users") or [])
    # Strip any keys we never want to ship even on a trusted LAN —
    # keep username, role, capabilities, hashes (needed for verify),
    # created/last_login timestamps for display.
    cleaned = []
    for u in users:
        if not isinstance(u, dict):
            continue
        cleaned.append({
            "id": u.get("id"),
            "username": u.get("username"),
            "role": u.get("role"),
            "capabilities": u.get("capabilities") or [],
            "password_hash": u.get("password_hash"),
            "created": u.get("created") or 0,
            "last_login": u.get("last_login") or 0,
            # Where the server keeps this person's photo ("" for none): a
            # TV box holds no photos of its own and shows the server's
            # (krevon/profile_photos.py).
            "photo": _photo_of(u.get("id")),
        })
    return {"users": cleaned}


def _photo_of(user_id) -> str:
    try:
        from krevon import profile_photos
        return profile_photos.url(str(user_id or ""))
    except Exception:  # noqa: BLE001
        return ""


# Login rate-limit via the shared AttemptLimiter primitive
# (krevon/server/api/_rate_limit.py). 8 wrong attempts within 10 min
# triggers a 5 min lockout. PBKDF2 already adds ~0.5s per attempt as
# a baseline defense; this layer caps the long-tail brute-force case.
from krevon.server.api._rate_limit import AttemptLimiter, client_ip as _client_ip

_LOGIN_LIMIT = AttemptLimiter(
    max_failures=8,
    window_seconds=600,            # 10 min
    lockout_seconds=300,           # 5 min
    name="failed sign-in attempt",
)
# Wrong claim codes when creating the first admin. On top of this per-
# address limit, kauth replaces the code itself after a run of misses.
_CLAIM_LIMIT = AttemptLimiter(
    max_failures=5,
    window_seconds=600,
    lockout_seconds=600,
    name="wrong admin claim code",
)


@router.get("/profiles")
def list_profiles(request: Request):
    """The people a TV's "Who's watching?" shows (profiles, 2026-12-10):
    id, name, colour; nothing secret. For a session, a paired device, the
    media secret or a TV's own screens."""
    if kauth.current_user_or_player_local(request) is None:
        raise HTTPException(status_code=401, detail="login required")
    from krevon import profiles
    return {"profiles": profiles.listing()}


@router.post("/login")
def login(body: LoginBody, request: Request):
    ip = _client_ip(request)
    _LOGIN_LIMIT.check(ip)
    user = kauth.verify_password(body.username, body.password)
    if user is None:
        _LOGIN_LIMIT.record(ip, ok=False)
        # Generic message — don't leak which half was wrong.
        raise HTTPException(status_code=401, detail="invalid credentials")
    _LOGIN_LIMIT.record(ip, ok=True)
    # Sessions are PER DEVICE (2026-09-25: signing in on one
    # computer must not sign the user out everywhere else). The old
    # purge-all-on-login predates sliding expiry; hygiene is handled
    # by _purge_expired on every create + a per-user concurrent-
    # session cap inside create_session. Password change/reset still
    # expires every session — that one is a security boundary.
    token = kauth.create_session(user.id)
    kauth.touch_last_login(user.id)
    # Where the sign-in page goes next when nothing else was asked for
    # (krevon/sides.py): Watch; Admin through the public address.
    from krevon import public_portal, sides
    land = sides.landing(user, public_portal.is_public(request.headers))
    resp = JSONResponse({"ok": True, "user": user.to_dict(), "land": land})
    _set_session_cookie(resp, token, request)
    return resp


# ---------------------------------------------------------------------------
# Sign-in hand-off to a TV's own portal (krevon/auth_handoff.py)
# ---------------------------------------------------------------------------

class HandoffRedeemBody(BaseModel):
    ticket: str = Field(..., max_length=200)


@router.post("/handoff")
def handoff_mint(request: Request):
    """The server: a one-time pass for the signed-in user, for the Clients
    page to open a TV's portal already signed in."""
    from krevon import auth_handoff
    from krevon.server.api.role_guard import require_master
    require_master()
    user = kauth.current_user_from_request(request)
    if user is None:
        raise HTTPException(status_code=401, detail="not logged in")
    return {"ticket": auth_handoff.mint(user.id), "expires_in": auth_handoff.TTL_SECONDS}


@router.post("/handoff/redeem")
def handoff_redeem(body: HandoffRedeemBody, request: Request):
    """The server, asked by a TV: whose pass is this (once)? Only a paired
    TV (its pairing token) or a player holding the media secret may ask."""
    from krevon import auth_handoff, player_pairing
    from krevon.server.api.role_guard import require_master
    require_master()
    if player_pairing.player_from_request(request) is None and not kauth._request_has_media_secret(request):  # noqa: SLF001
        raise HTTPException(status_code=401, detail="a paired TV only")
    user_id = auth_handoff.redeem(body.ticket)
    user = kauth.get_user_by_id(user_id) if user_id else None
    if user is None:
        raise HTTPException(status_code=404, detail="pass unknown, used or expired")
    return {"user": {"id": user.id, "username": user.username, "role": user.role}}


def _redeem_with_server(ticket: str) -> Optional[str]:
    """A TV: ask the server whose pass this is. The user's id, or None."""
    import requests
    from krevon import master_pairing
    from krevon.station_manager import StationManager
    try:
        conf = StationManager().server_conf or {}
    except Exception:  # noqa: BLE001
        return None
    master = (conf.get("master_url") or "").strip().rstrip("/")
    if not master or not ticket:
        return None
    headers = dict(master_pairing.auth_headers() or {})
    secret = (conf.get("cached_media_secret") or "").strip()
    if secret:
        headers["X-Krevon-Media-Auth"] = secret
    try:
        r = requests.post(f"{master}/auth/handoff/redeem", json={"ticket": ticket},
                          headers=headers, timeout=8)
    except Exception as e:  # noqa: BLE001
        _log.info("sign-in hand-off: server unreachable: %s", e)
        return None
    if r.status_code != 200:
        _log.info("sign-in hand-off refused by the server (HTTP %d)", r.status_code)
        return None
    try:
        return str(((r.json() or {}).get("user") or {}).get("id") or "") or None
    except ValueError:
        return None


@router.get("/handoff")
def handoff_land(request: Request, ticket: str = "", next: str = "/"):  # noqa: A002
    """A TV's portal opened from the server's Clients page with a pass:
    signed in as that user, then on to ``next`` (a path on this TV). On the
    server itself, or when the pass doesn't hold, the usual sign-in page."""
    from urllib.parse import quote

    from fastapi.responses import RedirectResponse

    from krevon import auth_handoff
    from krevon.server.api.role_guard import is_player
    dest = auth_handoff.safe_next(next)
    if not is_player():
        return RedirectResponse(url=dest, status_code=303)
    user_id = _redeem_with_server(ticket)
    user = kauth.get_user_by_id(user_id) if user_id else None
    if user is None:
        return RedirectResponse(url="/static/login.html?next=" + quote(dest, safe=""), status_code=303)
    token = kauth.create_session(user.id)
    kauth.touch_last_login(user.id)
    resp = RedirectResponse(url=dest, status_code=303)
    _set_session_cookie(resp, token, request)
    _log.info("sign-in hand-off: %s signed in from the server's Clients page", user.username)
    return resp


@router.post("/logout")
def logout(request: Request):
    token = request.cookies.get(kauth.COOKIE_NAME)
    if token:
        kauth.destroy_session(token)
    resp = JSONResponse({"ok": True})
    _clear_session_cookie(resp)
    return resp


@router.get("/me")
def me(request: Request):
    user = kauth.current_user_from_request(request)
    if user is None:
        raise HTTPException(status_code=401, detail="not logged in")
    # manages: whether this person has any part of Admin (the Manage row).
    # public: the page was reached through the public address, where
    # nothing plays.
    from krevon import public_portal, sides
    # colour: this person's own (the one a TV's "Who's watching?" shows),
    # for the account button until there is a photo.
    try:
        from krevon import profiles
        colour = profiles.colour(user.id)
    except Exception:  # noqa: BLE001
        colour = ""
    try:
        from krevon import profile_photos
        photo = profile_photos.url(user.id)
    except Exception:  # noqa: BLE001
        photo = ""
    # direct: the page was reached at the Direct address, where everyone
    # is someone who watches (the person above already is, there).
    from krevon import direct_door
    return {"user": user.to_dict(), "manages": sides.manages(user),
            "public": public_portal.is_public(request.headers), "colour": colour,
            "photo": photo, "direct": direct_door.is_direct(request.headers)}


# ---------------------------------------------------------------------------
# Access keys (krevon/access_keys.py): a script signing in as an account
# ---------------------------------------------------------------------------

class NewKey(BaseModel):
    name: str
    user_id: str


@router.get("/keys")
def list_keys(_admin = Depends(kauth.require_admin_in_person)):
    from krevon import access_keys
    return {"keys": access_keys.listing(), "header": access_keys.HEADER}


@router.post("/keys")
def make_key(body: NewKey, admin = Depends(kauth.require_admin_in_person)):
    """Make a key. The answer carries the key itself, this once."""
    from krevon import access_keys
    try:
        row, key = access_keys.create(body.name, body.user_id, made_by=admin.username)
    except access_keys.Problem as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"key": key, "record": row, "header": access_keys.HEADER}


@router.delete("/keys/{key_id}")
def revoke_key(key_id: str, _admin = Depends(kauth.require_admin_in_person)):
    from krevon import access_keys
    if not access_keys.revoke(key_id):
        raise HTTPException(status_code=404, detail="no such key")
    return {"ok": True}


# ---------------------------------------------------------------------------
# A person's photo (krevon/profile_photos.py)
# ---------------------------------------------------------------------------

@router.get("/photo/{user_id}")
def photo(user_id: str):
    """The photo itself. Answers anyone: its address is the person's id,
    and a TV's "Who's watching?" asks before anybody is signed in."""
    from fastapi.responses import FileResponse
    from krevon import profile_photos
    f = profile_photos.path(user_id)
    if not f:
        raise HTTPException(status_code=404, detail="no photo")
    return FileResponse(f, media_type="image/jpeg",
                        headers={"Cache-Control": "private, max-age=86400"})


async def _take_photo(user_id: str, request: Request) -> dict:
    from krevon import profile_photos
    form = await request.form()
    upload = form.get("file")
    if upload is None or not hasattr(upload, "read"):
        raise HTTPException(status_code=400, detail="Choose a picture.")
    data = await upload.read(profile_photos.MAX_BYTES + 1)
    try:
        return {"photo": profile_photos.save(user_id, data)}
    except profile_photos.Problem as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/me/photo")
async def set_my_photo(request: Request, user = Depends(kauth.require_login)):
    return await _take_photo(user.id, request)


@router.delete("/me/photo")
def remove_my_photo(user = Depends(kauth.require_login)):
    from krevon import profile_photos
    profile_photos.remove(user.id)
    return {"photo": ""}


@router.post("/users/{user_id}/photo")
async def set_a_photo(user_id: str, request: Request, _admin = Depends(kauth.require_admin)):
    if kauth.get_user_by_id(user_id) is None:
        raise HTTPException(status_code=404, detail="user not found")
    return await _take_photo(user_id, request)


@router.delete("/users/{user_id}/photo")
def remove_a_photo(user_id: str, _admin = Depends(kauth.require_admin)):
    from krevon import profile_photos
    profile_photos.remove(user_id)
    return {"photo": ""}


# ---------------------------------------------------------------------------
# Admin-only user management
# ---------------------------------------------------------------------------

@router.get("/users")
def list_users(_admin = Depends(kauth.require_admin)):
    # Each person with their colour and photo, for the Users page (the
    # same two a TV's "Who's watching?" is given).
    from krevon import profile_photos, profiles
    rows = []
    for u in kauth.list_users():
        d = u.to_dict()
        try:
            d["colour"] = profiles.colour(u.id)
            d["photo"] = profile_photos.url(u.id)
        except Exception:  # noqa: BLE001
            d.setdefault("colour", "")
            d.setdefault("photo", "")
        rows.append(d)
    return {"users": rows}


@router.post("/users")
def create_user(body: CreateUserBody, _admin = Depends(kauth.require_admin_in_person)):
    try:
        u = kauth.create_user(body.username, body.password, body.role,
                              body.capabilities)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    _push_users_sync_to_fleet()
    return {"user": u.to_dict()}


def _push_users_sync_to_fleet() -> None:
    """Fan out a /system/sync-from-master POST to every known player
    so they pull the freshly-updated users.json immediately. Without
    this, a deleted/demoted user keeps a working session on every
    player for up to an hour until the next scheduled sync.

    Runs in a daemon thread so admin user-mutation requests don't
    block on N HTTP roundtrips. Errors are best-effort logged; a
    player that's offline will catch up on its own next sync.
    """
    import threading
    def _run():
        try:
            from krevon import fleet_monitor
            monitor = fleet_monitor.get_singleton()
            if monitor is None:
                return
            snap = monitor.snapshot() or {}
            players = snap.get("players") or []
            import requests as _r
            for p in players:
                ip = p.get("ip")
                port = p.get("port") or 7979
                if not ip:
                    continue
                try:
                    _r.post(f"http://{ip}:{port}/system/sync-from-master",
                            timeout=(3, 30))
                except Exception:  # noqa: BLE001
                    pass
        except Exception as e:  # noqa: BLE001
            _log.warning("user-sync push failed: %s", e)
    threading.Thread(target=_run, daemon=True,
                     name="krevon-users-push").start()


@router.put("/users/{user_id}")
def update_user(user_id: str, body: UpdateUserBody,
                admin = Depends(kauth.require_admin_in_person)):
    # Refuse to demote yourself out of admin if you're the only one —
    # avoids locking the operator out by accident.
    if user_id == admin.id and body.role not in (None, "admin"):
        admins = [u for u in kauth.list_users() if u.role == "admin"]
        if len(admins) <= 1:
            raise HTTPException(status_code=400,
                                detail="cannot demote the last admin")
    try:
        u = kauth.update_user(
            user_id,
            username=body.username,
            role=body.role,
            capabilities=body.capabilities,
            new_password=body.new_password,
        )
    except KeyError:
        raise HTTPException(status_code=404, detail="user not found")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    _push_users_sync_to_fleet()
    return {"user": u.to_dict()}


@router.delete("/users/{user_id}")
def delete_user(user_id: str, admin = Depends(kauth.require_admin_in_person)):
    if user_id == admin.id:
        raise HTTPException(status_code=400, detail="cannot delete yourself")
    try:
        kauth.delete_user(user_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="user not found")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    # Their photo and their access keys go with them: nothing of a
    # person is left behind.
    try:
        from krevon import access_keys, profile_photos
        profile_photos.remove(user_id)
        access_keys.forget_user(user_id)
    except Exception:  # noqa: BLE001
        pass
    _push_users_sync_to_fleet()
    return {"ok": True}
