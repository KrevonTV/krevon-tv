"""Access keys: a script or another system signing in as a person.

A server answers only people who are signed in and the TVs and phones
that were paired (krevon/sides.py). A home-automation hub that changes
the channel, or a script that reads the guide, is neither: it can't type
a password into a sign-in page, and it isn't a TV. An access key is its
way in. Without one, the only way to let such a thing through was to
switch that rule off for everybody.

A key belongs to an account and can do exactly what that account can: a
key made for a watcher watches, one made for a manager manages what that
manager was given. The sensible thing is an account made for the script,
with only what it needs. The key is sent with each request, in the
header X-Krevon-Key (or "Authorization: Bearer <key>").

Kept in runtime/access_keys.json (0600). The key itself is shown once,
when it is made, and never stored: only its SHA-256 is, so the file
gives nobody a key. Removing the account, or revoking the key, ends it.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

_log = logging.getLogger("Krevon.access_keys")

STORE_PATH = os.path.join("runtime", "access_keys.json")
HEADER = "X-Krevon-Key"
PREFIX = "krv_"
MAX_KEYS = 40
_USED_WRITE_EVERY_S = 600.0

_lock = threading.Lock()
_cache: Optional[List[Dict[str, Any]]] = None
_cache_mtime = -1.0


class Problem(Exception):
    """Why a key was not made, in words for the person."""


def _sha(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _load() -> List[Dict[str, Any]]:
    """The keys, re-read only when the file changes (this is asked on
    every request that carries a key)."""
    global _cache, _cache_mtime
    try:
        mtime = os.path.getmtime(STORE_PATH)
    except OSError:
        _cache, _cache_mtime = [], -1.0
        return _cache
    if _cache is not None and mtime == _cache_mtime:
        return _cache
    try:
        with open(STORE_PATH, encoding="utf-8") as f:
            data = json.load(f)
        rows = data.get("keys") if isinstance(data, dict) else None
        _cache = [r for r in (rows or []) if isinstance(r, dict)]
    except Exception as e:  # noqa: BLE001 (unreadable: no key works, nothing is overwritten)
        _log.warning("access keys could not be read (%s): none will work until that is fixed", type(e).__name__)
        _cache = []
    _cache_mtime = mtime
    return _cache


def _save(rows: List[Dict[str, Any]]) -> None:
    global _cache, _cache_mtime
    os.makedirs(os.path.dirname(STORE_PATH), exist_ok=True)
    tmp = STORE_PATH + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"keys": rows}, f, indent=1)
    os.replace(tmp, STORE_PATH)
    _cache, _cache_mtime = None, -1.0


def create(name: str, user_id: str, made_by: str = "") -> Tuple[Dict[str, Any], str]:
    """Make a key for an account. Returns (its record, the key): the key
    is given this once and can't be read again."""
    name = " ".join(str(name or "").split())[:60]
    if not name:
        raise Problem("Give the key a name, so you know later what uses it.")
    from krevon import auth
    user = auth.get_user_by_id(str(user_id or ""))
    if user is None:
        raise Problem("Choose the account this key signs in as.")
    key = PREFIX + secrets.token_urlsafe(32)
    row = {
        "id": uuid.uuid4().hex[:12], "name": name, "user_id": user.id,
        "sha256": _sha(key), "created": time.time(), "last_used": 0,
        "made_by": str(made_by or "")[:64],
    }
    with _lock:
        rows = list(_load())
        if len(rows) >= MAX_KEYS:
            raise Problem(f"There are already {MAX_KEYS} keys. Revoke one that is no longer used first.")
        rows.append(row)
        _save(rows)
    _log.info("access key made: '%s', signs in as %s (%s)", name, user.username, user.role)
    return _public(row), key


def _public(row: Dict[str, Any]) -> Dict[str, Any]:
    """A record as the Users page shows it: never the hash."""
    from krevon import auth
    user = auth.get_user_by_id(str(row.get("user_id") or ""))
    return {
        "id": row.get("id"), "name": row.get("name"),
        "user_id": row.get("user_id"),
        "username": user.username if user else "",
        "role": user.role if user else "",
        # The account was removed: the key no longer works.
        "works": user is not None,
        "created": row.get("created") or 0, "last_used": row.get("last_used") or 0,
        "made_by": row.get("made_by") or "",
    }


def listing() -> List[Dict[str, Any]]:
    with _lock:
        rows = list(_load())
    out = [_public(r) for r in rows]
    out.sort(key=lambda r: float(r.get("created") or 0), reverse=True)
    return out


def revoke(key_id: str) -> bool:
    with _lock:
        rows = list(_load())
        kept = [r for r in rows if r.get("id") != key_id]
        if len(kept) == len(rows):
            return False
        _save(kept)
    _log.info("access key revoked: %s", key_id)
    return True


def forget_user(user_id: str) -> int:
    """An account was removed: its keys go with it."""
    with _lock:
        rows = list(_load())
        kept = [r for r in rows if r.get("user_id") != user_id]
        gone = len(rows) - len(kept)
        if gone:
            _save(kept)
    return gone


def presented(request) -> str:
    """The key a request carries, or ""."""
    try:
        headers = request.headers
        key = (headers.get(HEADER) or "").strip()
        if not key:
            auth_line = (headers.get("authorization") or "").strip()
            if auth_line.lower().startswith("bearer "):
                key = auth_line[7:].strip()
        return key if key.startswith(PREFIX) else ""
    except Exception:  # noqa: BLE001
        return ""


def user_for(key: str):
    """The account a key signs in as, or None (no such key, or its
    account is gone)."""
    if not key or not key.startswith(PREFIX):
        return None
    want = _sha(key)
    with _lock:
        rows = _load()
        found = None
        for row in rows:
            if hmac.compare_digest(str(row.get("sha256") or ""), want):
                found = row
                break
        if found is None:
            return None
        # When it was last used, written at most every few minutes.
        now = time.time()
        if now - float(found.get("last_used") or 0) > _USED_WRITE_EVERY_S:
            found["last_used"] = now
            try:
                _save(list(rows))
            except OSError:
                pass
        user_id = str(found.get("user_id") or "")
    from krevon import auth
    return auth.get_user_by_id(user_id)


def _reset_for_tests() -> None:
    global _cache, _cache_mtime
    _cache, _cache_mtime = None, -1.0
