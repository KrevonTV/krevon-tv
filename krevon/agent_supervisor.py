"""Background agents restart themselves instead of dying silently.

Every agent runs `while not stopped: <tick>` in a daemon thread, with a
try around the tick — but config parsing (float()/int() of a value
hand-edited to null), the "ran today?" DB check and similar lines sat
OUTSIDE that try in several agents. One exception there ended the
thread for good: no more transcripts, subtitles, health pass or
backups, with only a traceback on the container's stderr (wide review
2026-10-01). `supervised` wraps an agent's run method: if it raises,
the traceback is logged as a WARNING (an agent dying is exactly what the
zero-warnings rule should surface) and the run starts again a minute
later, until the agent is stopped.

It also keeps a record of each agent for the Health page (2026-12-15):
running, waiting to start again after it died (when, how often, the
error's last line), or stopped (it returned: stopped, or switched off).
It tells of an agent that died, not of one stuck inside a step.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable, Optional

_log = logging.getLogger("Krevon.agent_supervisor")

RETRY_SECONDS = 60.0

_agents: dict = {}
_agents_lock = threading.Lock()


def _note(name: str, **fields) -> None:
    with _agents_lock:
        row = _agents.setdefault(name, {"name": name, "state": "running", "restarts": 0,
                                        "started_at": None, "last_died_at": None,
                                        "last_error": None})
        row.update(fields)


def snapshot() -> list:
    """Every agent this process has started, by name: its state
    ("running", "restarting", "stopped"), when it was last started, how
    often it has died and when, and the last error's last line."""
    with _agents_lock:
        return [dict(row) for _, row in sorted(_agents.items())]


def _stop_event_of(agent) -> Optional[threading.Event]:
    for attr in ("_stop", "_stop_event", "_stopped", "_shutdown"):
        ev = getattr(agent, attr, None)
        if isinstance(ev, threading.Event):
            return ev
    return None


def supervised(run: Callable[[], None], name: str,
               agent=None, retry_seconds: float = RETRY_SECONDS
               ) -> Callable[[], None]:
    """Thread target that keeps `run` alive. A normal return (the agent
    was stopped, or is disabled) ends it as before."""
    def _target() -> None:
        while True:
            _note(name, state="running", started_at=time.time())
            try:
                run()
                _note(name, state="stopped")
                return
            except Exception as e:  # noqa: BLE001
                _log.warning("%s died — restarting in %.0f s", name,
                             retry_seconds, exc_info=True)
                with _agents_lock:
                    died = int((_agents.get(name) or {}).get("restarts") or 0) + 1
                _note(name, state="restarting", restarts=died, last_died_at=time.time(),
                      last_error=f"{type(e).__name__}: {e}"[:300])
            stop = _stop_event_of(agent) if agent is not None else None
            if stop is not None:
                if stop.wait(retry_seconds):
                    _note(name, state="stopped")
                    return
            else:
                time.sleep(retry_seconds)
    return _target
