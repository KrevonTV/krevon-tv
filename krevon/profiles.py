"""Profiles: who is watching or listening (2026-12-10, docs/profiles-scope.md).

A profile is a portal user. TV Shows, Music and Movies are per person;
everything else on a TV (live channels, the Guide, Weather, Studio, Games)
is the household's.

Who a request is for, once it is trusted (a portal session, a paired
device, the media secret, or a TV's own screens; auth.current_user_or_player_local):

  * a phone signed in as a person (its pairing has a user_id): that person;
  * a request naming a person (``X-Krevon-Profile: <user id>``): a TV
    forwarding for the person its screens are set to;
  * a TV's own screens: the person this TV is set to
    (player_settings_store profile_id);
  * otherwise the household (the earliest admin), as before profiles.

The household's history from before profiles (rows with no person) is the
household user's.
"""
from __future__ import annotations

import hashlib
import logging
from typing import Any, Dict, List, Optional

_log = logging.getLogger("Krevon.profiles")

PROFILE_HEADER = "X-Krevon-Profile"

# Krevon's colours for a profile's circle, picked from the person's id.
_COLOURS = ("#79b8ff", "#f0883e", "#56d364", "#db61a2", "#e3b341",
            "#a371f7", "#39c5cf", "#ff7b72")


def _user(user_id: str):
    if not user_id:
        return None
    try:
        from krevon import auth
        return auth.get_user_by_id(str(user_id).strip())
    except Exception:  # noqa: BLE001
        return None


def claimed(request):
    """The person a trusted request is for, or None (the household).
    Call only for a trusted request (see the module notes)."""
    try:
        from krevon import player_pairing
        rec = player_pairing.player_from_request(request)
    except Exception:  # noqa: BLE001
        rec = None
    if rec and rec.get("user_id"):
        return _user(rec["user_id"])
    try:
        named = request.headers.get(PROFILE_HEADER)
    except Exception:  # noqa: BLE001
        named = None
    if named:
        person = _user(named)
        if person is not None:
            return person
    try:
        from krevon import request_trust
        if request_trust.is_local_webview(request):
            return tv_person()
    except Exception:  # noqa: BLE001
        pass
    return None


def tv_person():
    """The person this TV's TV Shows, Music and Movies are set to."""
    try:
        from krevon import player_settings_store
        return _user(player_settings_store.get_profile_id())
    except Exception:  # noqa: BLE001
        return None


def household():
    try:
        from krevon import auth
        return auth.player_local_user()
    except Exception:  # noqa: BLE001
        return None


def viewer(request):
    """Who an open route (music recents, playlists) is for: the person the
    request is trusted for, else the household."""
    try:
        from krevon import auth
        person = auth.current_user_or_player_local(request)
    except Exception:  # noqa: BLE001
        person = None
    return person or household()


def key(person) -> str:
    """The id history is kept under ("" when nobody: nothing resolves)."""
    return str(getattr(person, "id", "") or "")


def is_household(person) -> bool:
    """The household user: their history includes what was kept for nobody
    before profiles."""
    h = household()
    return bool(person is not None and h is not None and key(person) == key(h))


def forward_headers(request) -> Dict[str, str]:
    """On a TV: the header that carries this request's person to the
    server (the TV's forwards would otherwise arrive as the household)."""
    try:
        from krevon import auth
        person = auth.current_user_or_player_local(request)
    except Exception:  # noqa: BLE001
        person = None
    return {PROFILE_HEADER: key(person)} if person is not None else {}


def named_by_screen(request, named):
    """The person a TV's own screen names for one request, or None.

    A phone's "Play on a TV" hands the TV a queue with the phone's person
    (2026-12-12): the songs it plays are that person's plays, whoever is
    signed in on the TV. Only the TV's own screen may say so (its webview's
    request): a request from the network can't credit a play to someone."""
    if not named:
        return None
    try:
        from krevon import request_trust
        if not request_trust.is_local_webview(request):
            return None
    except Exception:  # noqa: BLE001
        return None
    return _user(str(named))


def person_for_a_phone(person) -> dict:
    """Who a phone is signed in as, as the server tells that phone (when
    it signs in, uses an invite made for a person, or checks its
    pairing): the name and colour, their photo ("" for none), and whether
    they are an admin (what the app offers an admin, 2026-12-13)."""
    try:
        from krevon import profile_photos
        photo = profile_photos.url(str(person.id))
    except Exception:  # noqa: BLE001
        photo = ""
    return {"id": person.id, "name": person.username, "colour": colour(person.id),
            "admin": getattr(person, "role", "") == "admin", "photo": photo}


def colour(user_id: str) -> str:
    h = int(hashlib.sha1((user_id or "").encode("utf-8")).hexdigest()[:8], 16)
    return _COLOURS[h % len(_COLOURS)]


def listing() -> List[Dict[str, Any]]:
    """The people a TV's "Who's watching?" shows: name and colour, nothing
    secret. The household (earliest admin) first, then by name."""
    try:
        from krevon import auth
        users = auth.list_users()
    except Exception:  # noqa: BLE001
        users = []
    first = key(household())
    try:
        from krevon import profile_photos
        photo = profile_photos.url
    except Exception:  # noqa: BLE001
        photo = lambda _id: ""  # noqa: E731
    # photo: the address of the person's photo, "" when they have none
    # (krevon/profile_photos.py); the colour is what shows until then.
    rows = [{"id": u.id, "name": u.username, "colour": colour(u.id), "household": u.id == first,
             "photo": photo(u.id)}
            for u in users]
    rows.sort(key=lambda r: (not r["household"], r["name"].lower()))
    return rows
