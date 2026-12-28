"""Library health API — the nightly pass's findings
(krevon/library_health.py) for Library Admin → Health, and the leftovers
the server can clear (krevon/tidy_up.py). Admin-only."""
from __future__ import annotations

import logging
import threading

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from krevon.auth import require_admin

_log = logging.getLogger("Krevon.api.library_health")

router = APIRouter(prefix="/library-health", tags=["library-health"])

_running = threading.Lock()


@router.get("", dependencies=[Depends(require_admin)])
def health_summary():
    from krevon import library_health
    out = library_health.summary()
    out["running"] = _running.locked()
    return out


@router.post("/run", dependencies=[Depends(require_admin)])
def health_run(decode: bool = False):
    """Run the checks now (decode checks are left to the nightly pass
    unless asked for — they can take a while)."""
    if _running.locked():
        return {"started": False, "running": True}

    def _go():
        with _running:
            try:
                from krevon import library_health
                _log.info("library health (manual): %s",
                          library_health.run(decode=decode))
            except Exception as e:  # noqa: BLE001
                _log.warning("library health run failed: %s", e)

    threading.Thread(target=_go, name="library-health-run",
                     daemon=True).start()
    return {"started": True}


def _user(request: Request) -> str:
    from krevon.auth import current_user_from_request
    u = current_user_from_request(request)
    return getattr(u, "username", None) or "operator"


def _db_path() -> str:
    from krevon.library_io import LibraryIO
    return LibraryIO().db_path


@router.get("/leftovers", dependencies=[Depends(require_admin)])
def leftovers():
    """Records the server still keeps about things that are gone, by kind,
    with what would go (krevon/tidy_up.py). Nothing is changed."""
    from krevon import tidy_up
    from krevon.server.api.role_guard import require_master
    require_master()
    return {"kinds": tidy_up.find(_db_path())}


class _Clear(BaseModel):
    # The count the page showed: a different count now clears nothing.
    expect: Optional[int] = None


@router.post("/leftovers/{key}/clear", dependencies=[Depends(require_admin)])
def leftovers_clear(key: str, body: _Clear, request: Request):
    """Clear one kind's leftovers. Only records go; no file is touched."""
    from krevon import tidy_up
    from krevon.server.api.role_guard import require_master
    require_master()
    try:
        removed = tidy_up.clear(_db_path(), key, expect=body.expect, by=_user(request))
    except KeyError:
        raise HTTPException(status_code=404, detail="No such kind of leftover")
    except tidy_up.Changed:
        raise HTTPException(status_code=409, detail="The list changed since it was shown. Look again, then clear.")
    return {"ok": True, "removed": removed}


@router.post("/{finding_id}/ack", dependencies=[Depends(require_admin)])
def health_ack(finding_id: int, request: Request, undo: bool = False):
    from krevon import library_health
    library_health.ack(finding_id, _user(request), undo=undo)
    return {"ok": True}
