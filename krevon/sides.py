"""The two sides of the server, and who may come in.

One server, two front doors (2026-12-13). WATCH is what a person in the
household opens in a browser to watch and listen: the guide, live TV,
shows, movies, music, games, the remote. ADMIN is what manages the
server: stations, schedules, the library, settings, people. Until now
they were one portal, and what told them apart was only which links the
menu showed: a signed-in member could open any managing page by typing
its address, and most of what plays answered anyone who could reach the
port.

This module is the one table both doors are decided from:

  * PAGES says which side every page is on and what it takes to open it.
    The server refuses a page the person's account doesn't include; it
    no longer leaves that to the menu.
  * OPEN says which requests answer a caller the server has never met
    (signing in, pairing, an invite, the apps' updates). Everything else
    is for a KNOWN caller: a signed-in person, a paired TV or phone, a
    box holding the media key, or this box's own screen.

The second rule is how a server works: there is no switch for it (the
"Known devices only" switch on the Features page, for looking into
something, was retired 2026-12-14: every TV and app says who it is, and
a script has an access key). What was refused is kept for that card, so
a TV or phone that sends no proof of itself is seen. Only a household
that runs with pairing switched off is not held to it: its TVs carry no
proof, by its own choice, and the server notes what it would refuse.

Server side only. A TV box's own small portal is not a door to the
household's server and keeps its own rules (server.auth_gate).
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from typing import Dict, Optional, Tuple

_log = logging.getLogger("Krevon.sides")

WATCH = "watch"
ADMIN = "admin"
TV = "tv"          # shown inside a TV's own screen: no person to ask
OPEN = "open"      # before anyone is signed in

# In place of a permission: any part of Admin at all. Admin's own home is
# for whoever looks after some of the server.
MANAGES = "manages"

# page -> (side, permission).
#   WATCH: any signed-in person; with a permission, a person who has it.
#   ADMIN: an admin; with a permission, also a member who has it.
PAGES: Dict[str, Tuple[str, Optional[str]]] = {
    # --- before sign-in ---------------------------------------------------
    "/static/login.html": (OPEN, None),
    "/static/setup.html": (OPEN, None),

    # --- watch ------------------------------------------------------------
    "/": (WATCH, None),
    "/static/index.html": (WATCH, None),
    "/static/about.html": (WATCH, None),
    "/static/guide.html": (WATCH, None),
    "/static/guide_frame.html": (WATCH, None),
    "/livetv": (WATCH, "watch.livetv"),
    "/static/livetv.html": (WATCH, "watch.livetv"),
    "/remote": (WATCH, "watch.remote"),
    "/static/remote.html": (WATCH, "watch.remote"),
    "/static/tv_shows.html": (WATCH, None),
    "/static/show.html": (WATCH, None),
    "/static/movies.html": (WATCH, None),
    "/static/ppv_movies.html": (WATCH, None),
    "/static/music.html": (WATCH, None),
    "/static/music_artist.html": (WATCH, None),
    "/static/games.html": (WATCH, None),
    "/static/game_system_detail.html": (WATCH, None),
    # The TV channels' own pages. A TV box serves them to its own screen;
    # opened on the server they are a person's, signed in.
    "/static/tv_shows_tv.html": (WATCH, None),
    "/static/show_tv.html": (WATCH, None),
    "/static/movies_tv.html": (WATCH, None),

    # --- admin: its home ------------------------------------------------------
    "/admin": (ADMIN, MANAGES),

    # --- admin: stations and the schedule -----------------------------------
    "/static/stations.html": (ADMIN, "library.stations.view"),
    "/static/station_editor.html": (ADMIN, "library.stations.view"),
    "/static/lineup.html": (ADMIN, "library.schedule.view"),
    "/static/schedule.html": (ADMIN, "library.schedule.view"),
    "/static/auto_extend.html": (ADMIN, "library.schedule.view"),
    "/static/scheduling_audit.html": (ADMIN, "library.schedule.view"),
    "/static/programming.html": (ADMIN, "library.programming"),
    "/static/sequences.html": (ADMIN, "library.sequences"),
    "/static/program_guide.html": (ADMIN, "system.exports"),
    "/static/genres.html": (ADMIN, "library.genres"),
    "/static/tags.html": (ADMIN, "library.genres"),
    "/static/adult.html": (ADMIN, "library.adult.manage"),

    # --- admin: the library -------------------------------------------------
    "/static/library.html": (ADMIN, "library.browse"),
    "/static/transcode.html": (ADMIN, "library.browse"),
    "/static/commercials.html": (ADMIN, "library.browse"),
    "/static/incoming.html": (ADMIN, "library.browse"),
    "/static/library_health.html": (ADMIN, "library.browse"),
    "/static/tv_shows_admin.html": (ADMIN, "library.browse"),
    "/static/tv_show_detail.html": (ADMIN, "library.browse"),
    "/static/music_videos.html": (ADMIN, None),

    # --- admin: streams and the server ---------------------------------------
    "/static/livetv_settings.html": (ADMIN, "system.livetv"),
    "/static/tuner_settings.html": (ADMIN, "system.livetv"),
    "/static/ppv_stream_settings.html": (ADMIN, "system.ppv"),
    "/static/clients.html": (ADMIN, "system.clients"),
    "/static/features.html": (ADMIN, "system.features"),
    "/static/advanced.html": (ADMIN, "system.features"),
    "/static/api_keys.html": (ADMIN, "system.api_keys"),
    "/static/backups.html": (ADMIN, "system.backups"),
    "/static/logs.html": (ADMIN, "system.logs"),
    "/static/users.html": (ADMIN, None),
    # A TV box's own settings; on the server they are an admin's.
    "/static/controllers.html": (ADMIN, None),
    "/static/player_channels.html": (ADMIN, None),
}

# Pages a TV shows on its own screen (the TV is the caller; each page
# keeps to its channel). Same list the sign-in gate has always let in.
TV_PAGE_PREFIXES = (
    "/static/studio_tv.html",
    "/static/guide_channel.html",
    "/static/games_tv_browse.html",
    "/static/ppv/",
    "/static/weather/",
    "/static/music/",
)

# Addresses that are pages without ending .html.
BARE_PAGES = ("/", "/livetv", "/remote", "/admin")


def is_page(path: str) -> bool:
    return path.endswith(".html") or path in BARE_PAGES


def page_rule(path: str) -> Optional[Tuple[str, Optional[str]]]:
    """(side, permission) for a page, or None for one this table doesn't
    know (an add-on's page; the gate decides those)."""
    rule = PAGES.get(path)
    if rule is not None:
        return rule
    if any(path.startswith(p) for p in TV_PAGE_PREFIXES):
        return (TV, None)
    return None


def manages(user) -> bool:
    """True for a person who looks after any part of the server: an admin,
    or a member whose account includes a library or system permission."""
    if user is None:
        return False
    role = getattr(user, "role", "")
    if role == "admin":
        return True
    if role == "watcher":       # a watcher only watches (krevon/auth.py, three tiers)
        return False
    caps = getattr(user, "capabilities", None) or []
    return any(str(c).startswith(("library.", "system.")) for c in caps)


def landing(user, public: bool = False) -> str:
    """Where signing in takes a person: Watch, for everyone. Through the
    public address nothing plays, so whoever looks after the server
    lands on Admin there."""
    return "/admin" if (public and manages(user)) else "/"


def may_open(user, rule: Tuple[str, Optional[str]]) -> bool:
    """Whether a signed-in person may open a page with this rule."""
    side, permission = rule
    if side in (OPEN, TV):
        return True
    if user is None:
        return False
    if getattr(user, "role", "") == "admin":
        return True
    if permission == MANAGES:
        return manages(user)
    if side == ADMIN and not permission:
        return False
    if not permission:
        return True
    try:
        return bool(user.has_capability(permission))
    except Exception:  # noqa: BLE001
        return False


def refused_page(side: str) -> str:
    """What a signed-in person sees at a page their account doesn't
    include. Plain, in the portal's own look, with the way back."""
    what = ("This page is for the people who look after this server."
            if side == ADMIN else "Your account doesn't include this page.")
    return (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\">"
        "<title>Krevon</title>"
        "<link rel=\"stylesheet\" href=\"/static/themes/default.css?v=portal7\">"
        "<style>body{min-height:100vh;margin:0;display:flex;align-items:center;"
        "justify-content:center;background:var(--krevon-bg,#0d0d0d);color:var(--krevon-fg,#eee);"
        "font-family:ui-sans-serif,system-ui,-apple-system,sans-serif}"
        ".card{background:var(--krevon-card-bg,#181818);border:1px solid var(--krevon-border,#2a2a2a);"
        "border-radius:12px;padding:32px 36px;max-width:26em;margin:1em;"
        "box-shadow:0 12px 48px rgba(0,0,0,0.45)}"
        ".card h1{margin:0 0 12px 0;font-size:24px;color:var(--krevon-accent,#6ea8fe)}"
        ".card p{line-height:1.5;margin:0 0 1em 0}"
        ".card a{color:var(--krevon-accent,#6ea8fe)}</style></head>"
        "<body><div class=\"card\"><h1>Not part of your account</h1>"
        f"<p>{what} If it should be part of yours, ask whoever runs your Krevon server.</p>"
        "<p style=\"margin:0\"><a href=\"/\">Back to Home</a></p></div></body></html>"
    )


# ---------------------------------------------------------------------------
# Requests: who has to be known
# ---------------------------------------------------------------------------
# What answers a caller the server has never met. Kept short on purpose:
# each line is something that has to work before a person is signed in or
# a device is paired.
OPEN_PREFIXES = (
    "/auth/",                        # signing in, and what the sign-in page asks
    "/system/pairing/",              # a TV asking to be let in
    "/system/setup/",                # first-run set-up
    "/updates/",                     # the apps' own updates: signed, and fetched with no credential
)
OPEN_EXACT = (
    "/favicon.ico",
    "/system/health",                # is it up (the container's own check too)
    "/system/ping",
    "/system/setup",
    "/system/away/invite/redeem",    # a device let in by an invite
    "/version",                      # which server this is, before choosing it
)
# Proof is in the address itself: a stream's signed token, the tuner's key.
_OPEN_PATTERNS = (
    re.compile(r"^/library/entries/[^/]+/hls/[^/]+/"),
    re.compile(r"^/ppv/stream/[^/]+/"),
    re.compile(r"^/tuner/[^/]+(/|$)"),
)


def is_open(path: str) -> bool:
    """True for a request that answers anyone who can reach the server."""
    if path in OPEN_EXACT or any(path.startswith(p) for p in OPEN_PREFIXES):
        return True
    # A page's own scripts, styles, fonts and pictures: the same files
    # every install has, nothing in them the household's. (The pages
    # themselves are decided by PAGES.)
    if path.startswith("/static/") and not path.endswith(".html"):
        return True
    return any(p.match(path) for p in _OPEN_PATTERNS)


def report_only() -> bool:
    """True while the server only notes what it would refuse: while the
    household has pairing switched off (its TVs carry no proof, by its
    own choice). Otherwise the rule is in force; nothing else turns it
    off (main_config "known_callers_report_only" did, until 2026-12-14,
    and is no longer read)."""
    try:
        from krevon.station_manager import StationManager
        conf = StationManager().server_conf or {}
        return conf.get("require_paired_players") is False
    except Exception:  # noqa: BLE001 (can't tell: don't cut anything off)
        return True


# Where the second part of an address names a kind of request. Elsewhere
# it names a thing (/schedules/<station>: the first day's report had a
# line for every station), and the first part is the kind.
_TWO_PART_AREAS = ("system", "library", "player", "livetv", "ppv", "games",
                   "media", "runtime", "tags", "watch-progress")


def area(path: str) -> str:
    """A request's address as the report names it: the kind of request,
    so one line stands for all of that kind."""
    parts = [p for p in (path or "").split("/") if p]
    if not parts:
        return "/"
    return "/" + "/".join(parts[:2] if parts[0] in _TWO_PART_AREAS else parts[:1])


_reported: Dict[Tuple[str, str, str], float] = {}
_REPORT_EVERY_S = 3600.0

# What the report has seen, kept for the Features card ("Known devices
# only"): who would be refused, last seen when, how often. A household
# reads this in place of the log before switching the rule on. Kept in
# runtime/unknown_callers.json (written when something new turns up, and
# at most every few minutes otherwise); forgotten after a week unseen.
SEEN_PATH = os.path.join("runtime", "unknown_callers.json")
_SEEN_KEEP_S = 7 * 24 * 3600.0
_SEEN_MAX = 300
_SEEN_WRITE_EVERY_S = 300.0
_seen: Optional[Dict[str, Dict[str, object]]] = None
_seen_written = 0.0
_seen_lock = threading.Lock()


def _seen_loaded() -> Dict[str, Dict[str, object]]:
    global _seen
    if _seen is None:
        try:
            with open(SEEN_PATH, encoding="utf-8") as f:
                data = json.load(f)
            _seen = data if isinstance(data, dict) else {}
        except Exception:  # noqa: BLE001 (no file yet, or unreadable: start empty)
            _seen = {}
    return _seen


def _remember(kind: str, who: str, agent: str, method: str, where: str,
              refused: bool = False) -> None:
    """Note one refusal, or would-be refusal, for the card. Never raises."""
    global _seen_written
    try:
        now = time.time()
        key = "|".join((kind, who, agent, method, where))
        with _seen_lock:
            seen = _seen_loaded()
            row = seen.get(key)
            new = row is None
            if new:
                if len(seen) >= _SEEN_MAX:
                    oldest = min(seen, key=lambda k: float(seen[k].get("last") or 0))
                    seen.pop(oldest, None)
                row = seen[key] = {"kind": kind, "who": who, "agent": agent, "method": method,
                                   "asked": where, "first": now, "count": 0}
            row["last"] = now
            row["count"] = int(row.get("count") or 0) + 1
            row["refused"] = bool(refused)        # what happened the last time
            if new or now - _seen_written > _SEEN_WRITE_EVERY_S:
                _seen_written = now
                for k in [k for k, r in seen.items() if now - float(r.get("last") or 0) > _SEEN_KEEP_S]:
                    seen.pop(k, None)
                os.makedirs(os.path.dirname(SEEN_PATH), exist_ok=True)
                tmp = SEEN_PATH + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(seen, f)
                os.replace(tmp, SEEN_PATH)
    except Exception:  # noqa: BLE001
        pass


def seen() -> list:
    """What would be refused, newest first, a week back."""
    now = time.time()
    with _seen_lock:
        rows = [dict(r) for r in _seen_loaded().values()
                if now - float(r.get("last") or 0) <= _SEEN_KEEP_S]
    rows.sort(key=lambda r: float(r.get("last") or 0), reverse=True)
    return rows


def forget_seen() -> None:
    """Empty the list (the card's Clear: after fixing what it named)."""
    global _seen, _seen_written
    with _seen_lock:
        _seen = {}
        _seen_written = 0.0
        try:
            os.remove(SEEN_PATH)
        except OSError:
            pass


def report(caller: str, agent: str, method: str, path: str, refused: bool = False) -> None:
    """One line for a request from a caller the server doesn't know: who
    (their address and what they say they are) and which kind of
    request; refused, or let through while the rule is switched off. At
    most once an hour for each."""
    where = area(path)
    # A TV's web view names itself with a token of its own
    # ("Krevon-WebRender/1.0 kw=…"): that stays out of the log.
    agent = re.sub(r"\bkw=\S+", "kw=…", agent or "no name")[:70]
    _remember("caller", caller or "?", agent, method, where, refused)
    key = (caller, agent, where)
    now = time.time()
    if now - _reported.get(key, 0.0) < _REPORT_EVERY_S:
        return
    if len(_reported) > 2000:
        _reported.clear()
    _reported[key] = now
    if refused:
        _log.info("unknown caller: %s (%s) asked %s %s with no sign-in and no device "
                  "pairing: refused", caller or "?", agent, method, where)
    else:
        _log.info("unknown caller (report only): %s (%s) asked %s %s with no sign-in "
                  "and no device pairing; it will be refused once this is enforced",
                  caller or "?", agent, method, where)


# ---------------------------------------------------------------------------
# A watcher only watches
# ---------------------------------------------------------------------------
# What a signed-in watcher may change on the server: their own place in
# what they watch, their own lists, renting and starting something, the
# remote. Everything else that changes something belongs to a manager or
# an admin, whether or not a page shows a button for it. Many of those
# requests check for themselves; this is the rule for all of them at
# once. It follows the same report-only switch as unknown callers.
_WATCHER_MAY_CHANGE = tuple(re.compile(p) for p in (
    r"^/auth/",                                             # signing out, their own password
    r"^/watch-progress(/|$)",                               # where they are in what they watch
    r"^/library/entries/[^/]+/(play-native|play-next|up-next-card|phone-copy)$",
    r"^/library/entries/[^/]+/hls/(start|[^/]+/stop)$",     # starting and stopping a stream
    r"^/library/up-next/hide$",
    # what they listened to, and what they like (Liked was left out when
    # it was made, 2026-12-17: a watcher's + was refused, on every screen
    # they are signed in on; only an admin's worked)
    r"^/library/music/(recent|played|categories|history/forget|never|liked)$",
    r"^/library/music/playlists(/|$)",                      # their own lists
    r"^/library/music/podcasts/(follow|unfollow|place)$",   # the shows they follow, their place in an episode
    r"^/library/(tv-shows|movies)/[^/]+/my-list$",          # their own My List (a browser's, 2026-12-16)
    r"^/ppv/\d+/(play_file|key/[^/]+)$",                    # the PPV channel's own controls
    r"^/ppv/credits/(verify-pin|try-purchase|finalize-watch)$",   # renting
    r"^/ppv/stream/",                                       # start, heartbeat, stop
    r"^/games/rent$",
    r"^/games/[^/]+/return$",
    r"^/games/[^/]+/send$",          # a rented game put on a TV (the route decides who)
    r"^/games/rentals/[^/]+$",
    r"^/games/credits/(try-purchase|finalize-watch)$",
    r"^/livetv/channel/\d+/release$",
    r"^/player/",                                           # the remote, and a TV's own controls
))


def watcher_may_change(path: str) -> bool:
    return any(p.match(path or "") for p in _WATCHER_MAY_CHANGE)


def report_watcher(name: str, method: str, path: str, refused: bool = False) -> None:
    """One line, at most hourly, for a watcher's request to change
    something that is a manager's: refused, or let through while the
    rule is switched off."""
    where = area(path)
    _remember("watcher", name or "?", "", method, where, refused)
    key = ("watcher", name or "?", method + " " + where)
    now = time.time()
    if now - _reported.get(key, 0.0) < _REPORT_EVERY_S:
        return
    if len(_reported) > 2000:
        _reported.clear()
    _reported[key] = now
    if refused:
        _log.info("watcher: %s asked %s %s, which is a manager's: refused",
                  name or "?", method, where)
    else:
        _log.info("watcher (report only): %s asked %s %s, which is a manager's; it will "
                  "be refused once this is enforced", name or "?", method, where)


WATCHER_REFUSAL = {
    "detail": "Your account watches and listens. This needs a manager or an admin.",
    "watcher": True,
}

REFUSAL = {
    "detail": "Sign in, or pair this device with the server.",
    "sign_in_required": True,
}


def _reset_for_tests() -> None:
    global _seen, _seen_written
    _reported.clear()
    _seen, _seen_written = {}, 0.0
