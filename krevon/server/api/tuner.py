"""Krevon as a tuner for Plex, Jellyfin and other TV apps: the addresses
those apps read (under /tuner/<key>/) and the settings page's API
(/system/tuner). See krevon/tuner.py."""
from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from krevon import auth as kauth
from krevon import tuner
from krevon.server.api.role_guard import is_player, require_master

_log = logging.getLogger("Krevon.tuner_api")

router = APIRouter(prefix="/tuner/{key}", tags=["tuner"])
admin_router = APIRouter(prefix="/system/tuner", tags=["tuner"])

_NO_CACHE = {"Cache-Control": "no-cache"}


def _conf() -> dict:
    from krevon.station_manager import StationManager
    return StationManager().server_conf or {}


def _guard(key: str) -> dict:
    """The tuner answers only on a master, only when it is on, and only
    at its key; anything else is "not found", as if it weren't there."""
    if is_player():
        raise HTTPException(status_code=404, detail="Not found.")
    conf = _conf()
    if not tuner.key_ok(key, conf):
        raise HTTPException(status_code=404, detail="Not found.")
    return conf


def _root(request: Request) -> str:
    """The address the app reached us at, without a trailing slash."""
    return str(request.base_url).rstrip("/")


def _base(request: Request, key: str) -> str:
    return f"{_root(request)}/tuner/{key}"


# ---------------------------------------------------------------------
# What the apps read
# ---------------------------------------------------------------------


@router.get("/discover.json")
def discover(key: str, request: Request):
    conf = _guard(key)
    return JSONResponse(tuner.discover(_base(request, key), key, conf), headers=_NO_CACHE)


@router.get("/lineup_status.json")
def lineup_status(key: str):
    _guard(key)
    return JSONResponse(tuner.lineup_status(), headers=_NO_CACHE)


@router.get("/lineup.json")
def lineup(key: str, request: Request):
    conf = _guard(key)
    stations = tuner.offered_stations(conf=conf)
    return JSONResponse(tuner.lineup(_base(request, key), stations), headers=_NO_CACHE)


@router.api_route("/lineup.post", methods=["GET", "POST"])
def lineup_post(key: str):
    """Apps ask a tuner to scan for channels; Krevon's are always known."""
    _guard(key)
    return Response(status_code=200)


@router.get("/device.xml")
def device_xml(key: str, request: Request):
    _guard(key)
    return Response(tuner.device_xml(_base(request, key), key),
                    media_type="application/xml", headers=_NO_CACHE)


@router.get("/channels.m3u")
def channels_m3u(key: str, request: Request):
    conf = _guard(key)
    stations = tuner.offered_stations(conf=conf)
    return Response(tuner.m3u(_base(request, key), _root(request), stations, tuner.device_id(key)),
                    media_type="audio/x-mpegurl", headers=_NO_CACHE)


@router.get("/guide.xml")
async def guide_xml(key: str, request: Request):
    conf = _guard(key)
    stations = tuner.offered_stations(conf=conf)
    try:
        body = await asyncio.to_thread(tuner.cached_xmltv, _root(request), stations,
                                       tuner.device_id(key))
    except tuner.GuideReadFailed:
        return Response("The guide can't be read just now; try again shortly.",
                        status_code=503, headers={**_NO_CACHE, "Retry-After": "60"})
    return Response(body, media_type="application/xml", headers=_NO_CACHE)


@router.get("/auto/v{channel}")
async def stream(key: str, channel: str):
    """Channel N as one continuous MPEG-TS stream, with AC3 sound."""
    conf = _guard(key)
    try:
        number = int(float(channel))
    except (ValueError, OverflowError):            # "1e999" overflowed into a 500
        raise HTTPException(status_code=404, detail="Not found.")
    if not any(int(s["channel_number"]) == number
               for s in tuner.offered_stations(conf=conf)):
        raise HTTPException(status_code=404, detail="Not found.")
    # Each stream is a converter ffmpeg: a bound on how many are open, per
    # channel and in all (review 2026-12-09: a client stuck retrying, or
    # anyone with the address, could open hundreds).
    try:
        tuners = max(1, int(tuner.tuner_count(conf)))
    except Exception:  # noqa: BLE001
        tuners = 2
    if not tuner.reserve_stream(number, tuners * tuner.STREAMS_PER_TUNER):
        raise HTTPException(status_code=503, detail="Too many streams are open.")
    from krevon.livetv_broadcaster import BroadcasterRegistry
    registry = BroadcasterRegistry.shared()
    try:
        started = await asyncio.to_thread(registry.get_or_start, number)
    except BaseException:
        tuner.unreserve_stream(number)
        raise
    if started is None:
        # All tuners are in use (or live TV is switched off).
        tuner.unreserve_stream(number)
        raise HTTPException(status_code=503, detail="All tuners are in use.")
    return StreamingResponse(tuner.app_stream(number, registry), media_type="video/mp2t",
                             headers=_NO_CACHE)


# ---------------------------------------------------------------------
# The settings page
# ---------------------------------------------------------------------


def _left_out(conf: dict) -> list:
    """Stations the tuner could offer but that are switched off for it."""
    from krevon.station_manager import StationManager
    out = []
    for s in StationManager().stations or []:
        if s.get("tuner_offered") is False and tuner.offered({**s, "tuner_offered": True}, conf):
            out.append({"channel_number": int(s["channel_number"]),
                        "network_name": s.get("network_name")})
    out.sort(key=lambda s: s["channel_number"])
    return out


def _addresses(request: Request, key: str, conf: dict) -> list:
    """The tuner's addresses by way of each route to this server
    (2026-12-08): the address the page was opened with (tv.example.com,
    say), the home network's and Tailscale's. The page lets the owner
    pick one wherever they opened it. A server in a Docker container on a
    bridge network sees only the container's own address, which no app
    can reach: none is offered then."""
    import ipaddress
    import os

    from krevon import listen_port, net_addresses

    def entry(kind, label, base):
        return {"kind": kind, "label": label, "tuner_url": base,
                "guide_url": f"{base}/guide.xml", "m3u_url": f"{base}/channels.m3u"}

    page = _base(request, key)
    out = [entry("page", request.url.hostname or "This address", page)]
    try:
        lan, tailscale = net_addresses.addresses()
        port = listen_port.port(conf)
    except Exception:  # noqa: BLE001
        return out
    # In a container on Docker's bridge network the address found is the
    # container's own (172.16.0.0/12), which no app can reach. With host
    # networking (the shipped compose file) the host's interfaces are
    # visible, docker0 among them, and a home network that really is
    # 172.16-31.x must be shown (review 2026-12-09).
    in_container = (os.path.exists("/.dockerenv")
                    and not os.path.exists("/sys/class/net/docker0"))
    for kind, label, ip in (("home", "Home network", lan), ("tailscale", "Tailscale", tailscale)):
        if not ip:
            continue
        try:
            if in_container and ipaddress.ip_address(ip) in ipaddress.ip_network("172.16.0.0/12"):
                continue   # the container's own bridge address
        except ValueError:
            continue
        base = f"http://{ip}:{port}/tuner/{key}"
        if base != page:
            out.append(entry(kind, f"{label} ({ip})", base))
    return out


def _page_state(request: Request) -> dict:
    conf = _conf()
    s = tuner.settings(conf)
    stations = tuner.offered_stations(conf=conf)
    base = _base(request, s["key"]) if s["key"] else None
    return {
        "enabled": s["enabled"],
        "tuner_url": base,
        "guide_url": f"{base}/guide.xml" if base else None,
        "m3u_url": f"{base}/channels.m3u" if base else None,
        "addresses": _addresses(request, s["key"], conf) if s["key"] else [],
        "tuner_count": tuner.tuner_count(conf),
        "livetv_enabled": bool(conf.get("livetv_enabled", True)),
        "channels": [{"channel_number": int(x["channel_number"]),
                      "network_name": x.get("network_name")} for x in stations],
        "left_out": _left_out(conf),
    }


@admin_router.get("", dependencies=[Depends(kauth.require_capability("system.livetv"))])
def get_settings(request: Request):
    require_master()
    return _page_state(request)


@admin_router.put("", dependencies=[Depends(kauth.require_capability("system.livetv"))])
async def put_settings(request: Request):
    """Body {"enabled": true|false}. Switching on the first time makes
    the key."""
    require_master()
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="Body must be JSON.")
    enabled = body.get("enabled") if isinstance(body, dict) else None
    if not isinstance(enabled, bool):
        raise HTTPException(status_code=400, detail="enabled must be true or false.")
    tuner.save(enabled=enabled)
    _log.info("tuner for Plex/Jellyfin switched %s", "on" if enabled else "off")
    return _page_state(request)


@admin_router.post("/new-key", dependencies=[Depends(kauth.require_capability("system.livetv"))])
def new_key(request: Request):
    """A new key: the old addresses stop working."""
    require_master()
    tuner.save(new_key=True)
    _log.info("tuner for Plex/Jellyfin: new key made")
    return _page_state(request)
