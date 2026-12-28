"""One-time steps a server takes at its start.

A server starts in one of two ways, each with its own list of start
steps: headless_server.py (the container and the server apps) and
server.run_with_shutdown_queue (the API process of a TV that is also the
household's server). A tidy-up written into only one of them never ran
in the other: until 2026-12-13 a headless server, which is nearly every
server, never took the retired settings out of its station files and
never cleared the Coming Up cards that still carried music.

Steps of that kind live here, and both ways of starting call once().
Each step is safe to run again (it marks itself done, or finds nothing
left to do), is the household's server's alone (never a TV box's), and
never stops the start: a failure is logged and the next step runs.

A new one-time step goes in STEPS, not in either start list.
"""
from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Tuple

_log = logging.getLogger("Krevon.start_steps")


def _retired_settings() -> None:
    # Settings Krevon no longer has (aspect, panscan, scrambling) out of
    # the station files.
    from krevon import retired_settings
    retired_settings.strip()


def _coming_up_cards() -> None:
    # The Coming Up cards rendered before 2026-12-07 carry music and the
    # old background: removed once, and rendered again by their agent.
    from krevon import coming_up_bumper
    coming_up_bumper.purge_cards_with_music_once()


def _account_tiers() -> None:
    # Accounts have three tiers (admin, manager, watcher): each one's is
    # written into the store.
    from krevon import auth
    auth.settle_account_tiers()


# (what it is, in the log's words; the step)
STEPS: List[Tuple[str, Callable[[], None]]] = [
    ("retired settings tidy", _retired_settings),
    ("Coming Up cards tidy", _coming_up_cards),
    ("accounts check", _account_tiers),
]


def once(conf: Dict[str, Any]) -> int:
    """Run every step on the household's server (a server, or a TV that
    is also the server). Returns how many ran without raising."""
    if (conf or {}).get("role") not in ("master", "standalone"):
        return 0
    ran = 0
    for what, step in STEPS:
        try:
            step()
            ran += 1
        except Exception as e:  # noqa: BLE001 (a start is never stopped by a tidy-up)
            _log.info("%s skipped: %s", what, e)
    return ran
