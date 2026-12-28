"""Strangers at the addresses the internet reaches (2026-12-13).

A server with Portal from anywhere or the Direct address switched on is
found by the internet's scanners within minutes (the first evening of the
Direct address: /.env, /wp-login.php, /mcp, /config.json, top-level .md
files, asked one after another from addresses nobody in the house has).
Every one of those was already refused, since nothing there answers
without a sign-in. This adds a tripwire: an address that asks, unsigned,
for something no Krevon page or app ever asks for has told the server
what it is, and is answered "nothing here" for everything, the sign-in
page included, for a day.

What it is careful about:

  * Only at the two internet addresses. Nothing at home, or on the
    household's own network, is ever looked at here.
  * Only somebody not signed in. A person signed in is never shut out,
    whatever address they share with whom (a phone network gives one
    address to many people).
  * The bait is a short list of things that are certainly not Krevon's
    (tests hold every route and every shipped file against it). Being
    refused, asking often, or asking for a page that doesn't exist shuts
    nobody out: a browser tab left open does all three.
  * It is kept in memory: a restart, or the button on the card, lets
    everybody back in.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any, Dict, List

_log = logging.getLogger("Krevon.strangers")

SHUT_FOR_S = 24 * 3600
MAX_KEPT = 2000

# Asked for by scanners looking for other software, its secrets, or its
# set-up pages. Each is a whole path or the start of one ("/x" matches
# "/x" and "/x/..."), compared in lower case.
_BAIT_UNDER = (
    "/phpmyadmin", "/pma", "/cgi-bin", "/actuator", "/owa", "/autodiscover",
    "/solr", "/boaform", "/hnap1", "/_ignition", "/telescope", "/server-status",
    "/manager/html", "/vendor/phpunit", "/mcp", "/api/mcp", "/sse",
    "/config.json", "/config.js", "/api/config", "/js/env.js", "/wordpress",
)
# The start of a path's first part.
_BAIT_STARTS = ("/wp-", "/xmlrpc")
# Other software's pages and kept secrets, wherever they are asked for.
_BAIT_ENDS = (".php", ".asp", ".aspx", ".jsp", ".cgi", ".env", ".sql", ".bak")
# A notes file at the top: a checkout left on a web server.
_TOP_NOTES = re.compile(r"^/[^/]+\.md$")

_lock = threading.Lock()
_shut: Dict[str, float] = {}          # address -> until when
_today = {"day": "", "turned_away": 0, "shut_out": 0}


def is_bait(path: str) -> bool:
    """True for a request no Krevon page or app ever makes."""
    p = (path or "").lower()
    if not p.startswith("/"):
        return False
    # A hidden file or folder (/.env, /.git/config, /.aws/credentials). A
    # browser's own questions under /.well-known/ are not.
    if not p.startswith("/.well-known/"):
        if any(part.startswith(".") for part in p.split("/") if part):
            return True
    if p.endswith(_BAIT_ENDS) or _TOP_NOTES.match(p):
        return True
    if any(p.startswith(s) for s in _BAIT_STARTS):
        return True
    return any(p == u or p.startswith(u + "/") for u in _BAIT_UNDER)


def _count(what: str) -> None:
    day = time.strftime("%Y-%m-%d")
    if _today["day"] != day:
        _today.update({"day": day, "turned_away": 0, "shut_out": 0})
    _today[what] += 1


def is_shut(who: str) -> bool:
    """True while this address is shut out."""
    if not who:
        return False
    with _lock:
        until = _shut.get(who)
        if until is None:
            return False
        if until <= time.time():
            _shut.pop(who, None)
            return False
        return True


def shut(who: str, asked: str = "") -> None:
    """Shut this address out for a day: it asked for bait."""
    if not who:
        return
    now = time.time()
    with _lock:
        new = who not in _shut
        if new and len(_shut) >= MAX_KEPT:
            # Full: the ones whose day is over go, then the oldest.
            for k in [k for k, until in _shut.items() if until <= now]:
                _shut.pop(k, None)
            while len(_shut) >= MAX_KEPT:
                _shut.pop(min(_shut, key=_shut.get), None)
        _shut[who] = now + SHUT_FOR_S
        _count("turned_away")
        if new:
            _count("shut_out")
    if new:
        _log.info("a stranger at the public address asked for %s: %s is shut out for a day",
                  (asked or "")[:80], who)


def turned_away() -> None:
    """One more unsigned request refused at an internet address."""
    with _lock:
        _count("turned_away")


def summary() -> Dict[str, Any]:
    """For the card: how many were turned away today, how many addresses
    are shut out now."""
    now = time.time()
    with _lock:
        day = time.strftime("%Y-%m-%d")
        today = _today if _today["day"] == day else {"turned_away": 0, "shut_out": 0}
        return {
            "turned_away_today": int(today["turned_away"]),
            "shut_out_today": int(today["shut_out"]),
            "shut_out_now": sum(1 for until in _shut.values() if until > now),
        }


def addresses() -> List[str]:
    """The addresses shut out now."""
    now = time.time()
    with _lock:
        return sorted(k for k, until in _shut.items() if until > now)


def forget() -> int:
    """Let everybody back in. Returns how many were shut out."""
    with _lock:
        n = len(_shut)
        _shut.clear()
    if n:
        _log.info("everybody shut out at the public address was let back in (%d)", n)
    return n


def _reset_for_tests() -> None:
    with _lock:
        _shut.clear()
        _today.update({"day": "", "turned_away": 0, "shut_out": 0})
