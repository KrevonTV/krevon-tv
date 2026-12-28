"""Podcasts (2026-12-17): what the screens ask (krevon/podcasts.py keeps it).

A place inside Music, each person's own:

  GET  /library/music/podcasts                    {shows, continue, new}
  GET  /library/music/podcasts/search?q=          {results}: Apple's directory
  GET  /library/music/podcasts/suggestions        {results}: shows to try
  POST /library/music/podcasts/follow             {feed_url, found?} -> {ok, show}
  POST /library/music/podcasts/unfollow           {show_id} -> {ok}
  GET  /library/music/podcasts/shows/{id}         a show and its episodes
  POST /library/music/podcasts/place              {episode_id, position, played?}
  GET  /library/music/podcasts/episodes/{id}/audio   the episode, handed on
  GET  /library/music/podcasts/shows/{id}/image   a followed show's picture
  GET  /library/music/podcasts/image?u=           one of the directory's pictures

Every show and episode says where its picture is on this server (`art`):
the screens load nothing from other sites.

Each person's follows and places are the server's, for every screen of
theirs; a TV box asks the server (as it does for Liked), hands its
pictures on from there, and its player takes an episode's audio from the
server itself (player._resolve_track). What a person may
be told is said in plain words with 400 ({"detail": ...}).
"""
from __future__ import annotations

import logging
import threading
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from starlette.background import BackgroundTask

from krevon import podcasts
from krevon.server.api.role_guard import is_player

_log = logging.getLogger("Krevon.podcasts_api")

router = APIRouter(prefix="/library/music/podcasts", tags=["podcasts"])


def _db() -> str:
    from krevon.library_io import LibraryIO
    return LibraryIO().db_path


def _who(request: Request, named: Optional[str] = None) -> str:
    """The person this request is for (as Music's other per-person routes)."""
    from krevon.server.api import library
    return library._person(request, named)[0]


def _master(method: str, subpath: str, request: Request, body=None, params=None, named=None):
    """A TV box's podcasts are the server's."""
    from krevon.server.api import library
    return library._history_master(method, subpath, request, body=body, params=params, named=named,
                                   what="podcasts")


def _said(problem: podcasts.Problem) -> HTTPException:
    return HTTPException(status_code=400, detail=str(problem))


def _named(body: Dict[str, Any]) -> str:
    from krevon.server.api import library
    return library._named(body.get("person"))


def _show_art(show_id) -> str:
    return f"/library/music/podcasts/shows/{int(show_id)}/image"


def _with_art(show: Dict[str, Any]) -> Dict[str, Any]:
    """A kept show (or an episode that names its show), with where its
    picture is on this server."""
    sid = show.get("show_id") if "show_id" in show else show.get("id")
    return dict(show, art=_show_art(sid) if sid is not None and show.get("image_url") else None)


def _found_art(found: Dict[str, Any]) -> Dict[str, Any]:
    """One of the directory's shows, with its picture by way of this server."""
    from urllib.parse import quote
    url = found.get("image_url") or ""
    return dict(found, art=("/library/music/podcasts/image?u=" + quote(url, safe="")) if url else None)


def _later(db: str, show_id: int) -> None:
    """New episodes looked for behind the page (the page shows what is
    kept at once; a feed asked lately is not asked again)."""
    def run():
        try:
            podcasts.refresh(db, show_id)
        except Exception as e:  # noqa: BLE001
            _log.info("podcasts: show %s not read again: %s", show_id, e)
    threading.Thread(target=run, name="podcast-refresh", daemon=True).start()


@router.get("")
def mine(request: Request, limit: int = 30):
    """A person's Podcasts page: the shows they follow (the one with the
    newest episode first, each with how many episodes they have not
    finished), the episodes they are part way through, and the newest
    episodes they have not started."""
    if is_player():
        return _master("GET", "", request, params={"limit": limit})
    db, uid = _db(), _who(request)
    got = podcasts.newest(db, uid, limit=limit)
    return {"continue": [_with_art(e) for e in got["continue"]], "new": [_with_art(e) for e in got["new"]],
            "shows": [_with_art(s) for s in podcasts.shows(db, uid)]}


@router.get("/search")
def search(request: Request, q: str = ""):
    """Shows of that name in Apple's podcast directory ({results}); each
    says whether this person follows it already."""
    if is_player():
        return _master("GET", "/search", request, params={"q": q})
    try:
        found = podcasts.search(q)
    except podcasts.Problem as e:
        raise _said(e)
    return {"results": _marked(found, request)}


@router.get("/suggestions")
def suggestions(request: Request):
    """Shows this person might follow ({results}): what is most listened
    to now in the categories of the shows they follow, then overall."""
    if is_player():
        return _master("GET", "/suggestions", request)
    return {"results": [_found_art(f) for f in podcasts.suggestions(_db(), _who(request))]}


def _marked(found, request: Request):
    have = {s["feed_url"]: s["id"] for s in podcasts.shows(_db(), _who(request))}
    return [dict(_found_art(f), following=f["feed_url"] in have, show_id=have.get(f["feed_url"])) for f in found]


@router.post("/follow")
async def follow(request: Request):
    """{feed_url, found?}: this person follows the show at that feed's
    address (`found`: what the directory said of it, as /search gave it).
    A show nobody followed before is read now: 400 with why when the
    address is no podcast's feed."""
    body = await request.json()
    b = body if isinstance(body, dict) else {}
    named = _named(b)
    if is_player():
        return _master("POST", "/follow", request, body=b, named=named)
    found = b.get("found") if isinstance(b.get("found"), dict) else None
    from starlette.concurrency import run_in_threadpool
    try:
        show = await run_in_threadpool(podcasts.follow, _db(), _who(request, named), str(b.get("feed_url") or ""), found)
    except podcasts.Problem as e:
        raise _said(e)
    return {"ok": True, "show": _with_art(show)}


@router.post("/unfollow")
async def unfollow(request: Request):
    """{show_id}: no longer followed ({ok}; it was not followed: still ok)."""
    body = await request.json()
    b = body if isinstance(body, dict) else {}
    named = _named(b)
    if is_player():
        return _master("POST", "/unfollow", request, body=b, named=named)
    try:
        show_id = int(b.get("show_id"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="show_id is the show's number")
    podcasts.unfollow(_db(), _who(request, named), show_id)
    return {"ok": True}


@router.get("/shows/{show_id}")
def one_show(show_id: int, request: Request, limit: int = 100, offset: int = 0):
    """A show and its episodes, the newest first, with this person's
    place in each ({..., following, total, episodes})."""
    if is_player():
        return _master("GET", f"/shows/{int(show_id)}", request, params={"limit": limit, "offset": offset})
    db = _db()
    got = podcasts.show(db, _who(request), show_id, limit=limit, offset=offset)
    if got is None:
        raise HTTPException(status_code=404, detail="No such show.")
    _later(db, got["id"])
    return _with_art(got)


@router.post("/place")
async def place(request: Request):
    """{episode_id, position, played?}: where this person is in an
    episode (seconds). Near its end it is finished; `played` true says so
    outright, false puts it back to not heard. {ok, position, played}."""
    body = await request.json()
    b = body if isinstance(body, dict) else {}
    named = _named(b)
    if is_player():
        return _master("POST", "/place", request, body=b, named=named)
    try:
        episode_id = int(b.get("episode_id"))
        position = float(b.get("position") or 0)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="episode_id and position are numbers")
    played = b.get("played")
    try:
        return podcasts.set_place(_db(), _who(request, named), episode_id, position,
                                  played if isinstance(played, bool) else None)
    except podcasts.Problem as e:
        raise _said(e)


# What of the host's answer is passed on to the player.
_PASSED_ON = ("content-length", "content-range", "accept-ranges", "last-modified", "etag")


@router.get("/episodes/{episode_id}/audio")
def audio(episode_id: int, request: Request):
    """The episode's audio, asked of its host by the server and handed
    on, the part the player asks for (Range) and all (see
    podcasts.open_audio). 404: no such episode; 502: its host didn't
    answer or refused."""
    if is_player():
        # A TV's own player takes an episode from the server itself
        # (player._resolve_track): nothing asks a TV box for it.
        raise HTTPException(status_code=501, detail="Ask the server for an episode's audio.")
    e = podcasts.episode(_db(), episode_id)
    if e is None:
        raise HTTPException(status_code=404, detail="No such episode.")
    try:
        r = podcasts.open_audio(e["audio_url"], request.headers.get("range"))
    except podcasts.Problem as problem:
        raise HTTPException(status_code=502, detail=str(problem))
    if r.status_code not in (200, 206):
        status = r.status_code
        r.close()
        raise HTTPException(status_code=502, detail=f"The episode's host answered {status}.")
    kind = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    if not kind.startswith("audio/"):
        kind = e["audio_type"] if str(e["audio_type"] or "").startswith("audio/") else "audio/mpeg"
    headers = {k: v for k, v in r.headers.items() if k.lower() in _PASSED_ON}
    headers.setdefault("Accept-Ranges", "bytes")
    headers["Cache-Control"] = "private, max-age=0, no-store"
    return StreamingResponse(r.iter_content(64 * 1024), status_code=r.status_code, media_type=kind,
                             headers=headers, background=BackgroundTask(r.close))


def _picture(found) -> FileResponse:
    if not found:
        raise HTTPException(status_code=404, detail="No picture.")
    path, kind = found
    return FileResponse(path, media_type=kind, headers={"Cache-Control": "private, max-age=86400"})


async def _from_server(request: Request):
    """On a TV box: the server's answer to the same address, handed on
    (the pictures are kept there, as album covers are). None elsewhere."""
    if not is_player():
        return None
    from krevon.server.api import _master_proxy
    return await _master_proxy.proxy_get_to_master_if_player(request)


@router.get("/shows/{show_id}/image")
async def show_image(show_id: int, request: Request):
    """A followed show's picture, kept on the server (podcasts.show_art)."""
    handed = await _from_server(request)
    if handed is not None:
        return handed
    from starlette.concurrency import run_in_threadpool
    return _picture(await run_in_threadpool(podcasts.show_art, _db(), show_id))


@router.get("/image")
async def directory_image(request: Request, u: str = ""):
    """One of the directory's pictures (a show in a search or among the
    suggestions), by way of the server. Apple's picture host only."""
    handed = await _from_server(request)
    if handed is not None:
        return handed
    from starlette.concurrency import run_in_threadpool
    return _picture(await run_in_threadpool(podcasts.directory_art, u))
