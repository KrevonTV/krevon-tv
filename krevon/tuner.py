"""Krevon as a tuner for Plex, Jellyfin and other TV apps (2026-12-08).

Those apps already know how to watch a network tuner (an HDHomeRun) and
how to read a channel list (M3U) and a programme guide (XMLTV). Krevon
answers as such a tuner, so its channels show up in their Live TV with
the real schedule:

* ``discover.json``, ``lineup.json``, ``lineup_status.json`` and
  ``device.xml``: what a network tuner answers.
* ``auto/v<N>``: channel N as one continuous MPEG-TS stream, as a tuner
  sends it. It is the channel's live HLS (krevon/livetv_broadcaster.py)
  with its segments sent one after another: no second encoder, and a
  browser and Plex watching one channel share one encode.
* ``channels.m3u``: the channel list for apps that take M3U.
* ``guide.xml``: seven days of the schedule in XMLTV.

Everything lives under ``/tuner/<key>/``. The apps can't sign in, so the
key in the address is what keeps the streams to the people who were
given it. It is made when the tuner is switched on, and a new key can be
made (the old addresses then stop working). Off by default.

Offered: standard and playlist stations (the ones the live HLS can
play), not hidden, not adult, and not left out with the station's
``tuner_offered`` switch.
"""
from __future__ import annotations

import asyncio
import datetime
import hmac
import json
import logging
import os
import re
import secrets
import threading
import sqlite3
import time
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple
from xml.sax.saxutils import escape as _sax_escape
from xml.sax.saxutils import quoteattr as _sax_attr

# Characters XML 1.0 does not allow at all: one in a description (TMDB and
# NFO text carry them now and then) made the whole 7-day guide unreadable
# to Plex and Jellyfin (review 2026-12-09).
_XML_BAD = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def _xml_escape(text) -> str:
    return _sax_escape(_XML_BAD.sub("", str(text)))


def _xml_attr(text) -> str:
    return _sax_attr(_XML_BAD.sub("", str(text)))


# Streams of each channel being sent now (apps and Plex). A channel is
# asked to stop only when its last one hangs up: any one hanging up used
# to ask, and a cap eviction in the next moment could stop a channel
# someone else was still watching (review 2026-12-09). Also the limit on
# how many can be open: each is a converter ffmpeg.
_streams: Dict[int, int] = {}
_streams_lock = threading.Lock()
STREAMS_PER_CHANNEL = 6
STREAMS_PER_TUNER = 4


# Places taken by a request before its stream starts sending (the check
# and the count were separate, with an await between: requests arriving
# together all passed the limits; review 2026-12-09). One its stream
# never claims (the app hung up first) lapses after this long.
_reserved: list = []          # [(channel, monotonic time)]
_RESERVATION_SECONDS = 30.0


def _live_reservations(now: float) -> list:
    _reserved[:] = [(c, t) for c, t in _reserved if now - t < _RESERVATION_SECONDS]
    return _reserved


def streams_open(channel: Optional[int] = None) -> int:
    with _streams_lock:
        pending = _live_reservations(time.monotonic())
        if channel is not None:
            return _streams.get(channel, 0) + sum(1 for c, _ in pending if c == channel)
        return sum(_streams.values()) + len(pending)


def reserve_stream(channel: int, total_cap: int) -> bool:
    """Take a place for a stream of `channel` if there is one, in one step."""
    with _streams_lock:
        pending = _live_reservations(time.monotonic())
        here = _streams.get(channel, 0) + sum(1 for c, _ in pending if c == channel)
        everywhere = sum(_streams.values()) + len(pending)
        if here >= STREAMS_PER_CHANNEL or everywhere >= total_cap:
            return False
        _reserved.append((channel, time.monotonic()))
        return True


def unreserve_stream(channel: int) -> None:
    """A place taken that no stream will use (the channel didn't start)."""
    with _streams_lock:
        for i, (c, _t) in enumerate(_reserved):
            if c == channel:
                del _reserved[i]
                return


def _stream_began(channel: int) -> None:
    with _streams_lock:
        for i, (c, _t) in enumerate(_reserved):
            if c == channel:          # the place its request took
                del _reserved[i]
                break
        _streams[channel] = _streams.get(channel, 0) + 1


def _stream_ended(channel: int) -> bool:
    """True when it was the channel's last stream."""
    with _streams_lock:
        left = _streams.get(channel, 0) - 1
        if left > 0:
            _streams[channel] = left
            return False
        _streams.pop(channel, None)
        return True

_log = logging.getLogger("Krevon.tuner")

CONF_KEY = "tuner"
OFFERED_TYPES = ("standard", "playlist")
GUIDE_DAYS = 7
# The guide starts a little before now, so what is on now is in it.
GUIDE_LOOKBACK = datetime.timedelta(hours=2)
_GUIDE_CACHE_SECONDS = 300.0

_BROADCAST_ROOT = os.path.join("runtime", "livetv")
# How often the stream looks for a new segment (segments are ~2 s).
_POLL_SECONDS = 0.5
# No first segment, or no new one, for this long: ask the registry to
# start the channel again (it restarts a dead encoder) …
_RESTART_AFTER_SECONDS = 20.0
# … and give up after this long, so the app tunes again by itself.
_GIVE_UP_AFTER_SECONDS = 60.0


# ---------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------


def settings(conf: Optional[dict] = None) -> Dict[str, Any]:
    """{"enabled": bool, "key": str}. Off, with no key, until switched on."""
    if conf is None:
        from krevon.station_manager import StationManager
        conf = StationManager().server_conf or {}
    raw = conf.get(CONF_KEY) or {}
    if not isinstance(raw, dict):
        raw = {}
    key = raw.get("key")
    return {"enabled": bool(raw.get("enabled")) and bool(key),
            "key": key if isinstance(key, str) else ""}


def _new_key() -> str:
    return secrets.token_urlsafe(12)


def save(*, enabled: Optional[bool] = None, new_key: bool = False) -> Dict[str, Any]:
    """Switch the tuner on or off, or make a new key. Switching it on
    the first time makes the key. Writes main_config.json and reloads
    server_conf; returns the new settings."""
    from krevon import livetv_config
    out = {}

    def _change(cfg):
        raw = dict(cfg.get(CONF_KEY)) if isinstance(cfg.get(CONF_KEY), dict) else {}
        if enabled is not None:
            raw["enabled"] = bool(enabled)
        if new_key or (raw.get("enabled") and not raw.get("key")):
            raw["key"] = _new_key()
        cfg[CONF_KEY] = raw
        out.update(raw)
    livetv_config.update_main_config(_change)
    raw = out
    try:
        from krevon.station_manager import StationManager
        StationManager().load_main_config()
    except Exception as e:  # noqa: BLE001
        _log.warning("tuner settings saved but not reloaded: %s", e)
    _guide_cache.clear()
    try:
        from krevon import tuner_discovery
        tuner_discovery.sync()
    except Exception as e:  # noqa: BLE001
        _log.warning("tuner discovery not updated: %s", e)
    return settings({CONF_KEY: raw})


def key_ok(given: str, conf: Optional[dict] = None) -> bool:
    """Is the tuner on, and is this its key?"""
    s = settings(conf)
    if not s["enabled"] or not given:
        return False
    return hmac.compare_digest(given.encode(), s["key"].encode())


# ---------------------------------------------------------------------
# Channels
# ---------------------------------------------------------------------


def _adult_root(conf: dict) -> str:
    roots = conf.get("library_roots") or {}
    return (roots.get("adult") or "").strip().rstrip("/")


def _canonical(path: str) -> str:
    """A folder as one spelling: its real path, "/" between names, no
    trailing "/" (and in one case on Windows, whose real paths have
    "\\" and ignore case: the "/" comparisons below missed every Windows
    path; CI 2026-12-09)."""
    path = (path or "").strip()
    if not path:
        return ""
    try:
        path = os.path.realpath(path)
    except (OSError, ValueError):
        pass
    path = os.path.normcase(path).replace("\\", "/")
    return path.rstrip("/")


def offered(station: dict, conf: Optional[dict] = None) -> bool:
    """Is this station one the tuner offers?"""
    conf = conf or {}
    if (station.get("network_type") or "standard").lower() not in OFFERED_TYPES:
        return False
    if station.get("hidden") or (station.get("category") or "").lower() == "adult":
        return False
    if station.get("tuner_offered") is False:
        return False
    adult = _canonical(_adult_root(conf))
    # An adult channel's folder: a playlist's (what loop channels are now)
    # or the station's content folder; never offered. Nor a folder that
    # holds the adult folder (a playlist of a parent folder took the
    # adult videos too), compared as real paths, so another spelling of
    # the same folder isn't let through (review 2026-12-09).
    for key in ("playlist_dir", "content_dir"):
        cd = _canonical(station.get(key) or "")
        if adult and cd and (cd == adult or cd.startswith(adult + "/")
                             or adult.startswith(cd + "/")):
            return False
    try:
        int(station.get("channel_number"))
    except (TypeError, ValueError):
        return False
    return True


def offered_stations(stations: Optional[List[dict]] = None,
                     conf: Optional[dict] = None) -> List[dict]:
    """The stations the tuner offers, by channel number."""
    if stations is None or conf is None:
        from krevon.station_manager import StationManager
        sm = StationManager()
        stations = sm.stations if stations is None else stations
        conf = (sm.server_conf or {}) if conf is None else conf
    out = [s for s in stations or [] if offered(s, conf)]
    out.sort(key=lambda s: int(s["channel_number"]))
    return out


def tuner_count(conf: Optional[dict] = None) -> int:
    """As many tuners as channels the server encodes at once."""
    if conf is None:
        from krevon.station_manager import StationManager
        conf = StationManager().server_conf or {}
    try:
        return max(1, int(conf.get("livetv_max_concurrent_channels", 2)))
    except (TypeError, ValueError):
        return 2


# ---------------------------------------------------------------------
# What a network tuner answers
# ---------------------------------------------------------------------

# HDHomeRun device IDs end in a check digit; apps may test it.
_ID_LOOKUP = (0xA, 0x5, 0xF, 0x6, 0x7, 0xC, 0x1, 0xB,
              0x9, 0x2, 0x8, 0xD, 0x4, 0x3, 0xE, 0x0)


def id_checksum_ok(device_id: int) -> bool:
    c = 0
    for shift in (28, 20, 12, 4):
        c ^= _ID_LOOKUP[(device_id >> shift) & 0xF]
    for shift in (24, 16, 8, 0):
        c ^= (device_id >> shift) & 0xF
    return c == 0


def device_id(key: str) -> str:
    """A stable device ID for this key (8 hex digits, valid check digit).
    A new key is a new device to the apps."""
    import hashlib
    base = int.from_bytes(hashlib.sha256(("krevon-tuner:" + key).encode()).digest()[:4], "big")
    base &= 0xFFFFFFF0
    c = 0
    for shift in (28, 20, 12, 4):
        c ^= _ID_LOOKUP[(base >> shift) & 0xF]
    for shift in (24, 16, 8):
        c ^= (base >> shift) & 0xF
    return f"{base | c:08X}"


def discover(base: str, key: str, conf: Optional[dict] = None) -> Dict[str, Any]:
    from krevon import __version__
    return {
        "FriendlyName": "Krevon",
        # The manufacturer and model a network tuner reports; the apps
        # recognise a tuner by them.
        "Manufacturer": "Silicondust",
        "ManufacturerURL": "https://krevon.tv",
        "ModelNumber": "HDTC-2US",
        "FirmwareName": "hdhomeruntc_atsc",
        "FirmwareVersion": __version__,
        "TunerCount": tuner_count(conf),
        "DeviceID": device_id(key),
        "DeviceAuth": "krevon",
        "BaseURL": base,
        "LineupURL": f"{base}/lineup.json",
    }


def lineup_status() -> Dict[str, Any]:
    return {"ScanInProgress": 0, "ScanPossible": 1,
            "Source": "Cable", "SourceList": ["Cable"]}


def lineup(base: str, stations: List[dict]) -> List[Dict[str, Any]]:
    return [{"GuideNumber": str(int(s["channel_number"])),
             "GuideName": s.get("network_name") or f"Channel {s['channel_number']}",
             "HD": 1,
             "URL": f"{base}/auto/v{int(s['channel_number'])}"}
            for s in stations]


def device_xml(base: str, key: str) -> str:
    did = device_id(key)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<root xmlns="urn:schemas-upnp-org:device-1-0">\n'
        '  <specVersion><major>1</major><minor>0</minor></specVersion>\n'
        f'  <URLBase>{_xml_escape(base)}</URLBase>\n'
        '  <device>\n'
        '    <deviceType>urn:schemas-upnp-org:device:MediaServer:1</deviceType>\n'
        '    <friendlyName>Krevon</friendlyName>\n'
        '    <manufacturer>Silicondust</manufacturer>\n'
        '    <modelName>HDTC-2US</modelName>\n'
        '    <modelNumber>HDTC-2US</modelNumber>\n'
        f'    <serialNumber>{did}</serialNumber>\n'
        f'    <UDN>uuid:krevon-tuner-{did.lower()}</UDN>\n'
        '  </device>\n'
        '</root>\n'
    )


def _logo_url(root: str, station: dict) -> Optional[str]:
    logo = (station.get("channel_logo") or "").strip()
    if not logo:
        return None
    if logo.startswith(("http://", "https://")):
        return logo
    return f"{root}/{logo.lstrip('/')}"


def channel_id(n: int, device: Optional[str]) -> str:
    """A channel's id in the guide and the M3U: its number and this
    server's tuner id ("17.krevon-1a2b3c4d"). Plex keeps guide data by
    these ids across all its guides, so two Krevon servers both saying
    "17" mixed: one server's channel showed the other's titles, and a
    channel only the other had appeared in its list (2026-12-08). The
    number stays a display name (and <lcn>), so the apps still match
    channels by number."""
    return f"{n}.krevon-{device.lower()}" if device else str(n)


def m3u(base: str, root: str, stations: List[dict], device: Optional[str] = None) -> str:
    """The channel list as M3U, with the guide's address in the header."""
    lines = [f'#EXTM3U url-tvg="{base}/guide.xml" x-tvg-url="{base}/guide.xml"']
    for s in stations:
        n = int(s["channel_number"])
        name = (s.get("network_name") or f"Channel {n}").replace('"', "'").replace(",", " ")
        attrs = [f'tvg-id="{channel_id(n, device)}"', f'tvg-chno="{n}"', f'tvg-name="{name}"']
        logo = _logo_url(root, s)
        if logo:
            attrs.append(f'tvg-logo="{logo}"')
        attrs.append('group-title="Krevon"')
        lines.append(f"#EXTINF:-1 {' '.join(attrs)},{name}")
        lines.append(f"{base}/auto/v{n}")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------
# The guide (XMLTV)
# ---------------------------------------------------------------------


OFF_AIR_TITLE = "Off the air"


class Programme:
    """One guide entry. `path` is the show's or movie's file; an off-air
    stretch has none and the title OFF_AIR_TITLE."""
    __slots__ = ("channel", "start", "stop", "path", "title")

    def __init__(self, channel: int, start: datetime.datetime,
                 stop: datetime.datetime, path: Optional[str], title: str):
        self.channel, self.start, self.stop = channel, start, stop
        self.path, self.title = path, title


def _parse_dt(s: str) -> Optional[datetime.datetime]:
    try:
        return datetime.datetime.fromisoformat(s)
    except (TypeError, ValueError):
        return None


def split_block(channel: int, start: datetime.datetime, end: datetime.datetime,
                title: str, plan: Any) -> List[Programme]:
    """A block's programmes: one per show or movie in its plan. The
    breaks and cards around a programme belong to it; a block with
    several features (a back-to-back stretch, a playlist, a stack of
    movies) splits where each new one starts."""
    if not isinstance(plan, list):
        plan = []
    starts: List[Tuple[float, str]] = []
    offset = 0.0
    last_path = None
    for item in plan:
        if not isinstance(item, dict):
            continue
        try:
            dur = max(0.0, float(item.get("duration") or 0))
        except (TypeError, ValueError):
            dur = 0.0
        if item.get("content_type") == "feature" and item.get("path"):
            if item["path"] != last_path:
                starts.append((offset, item["path"]))
                last_path = item["path"]
        offset += dur
    if not starts:
        return []
    total = (end - start).total_seconds()
    out: List[Programme] = []
    for i, (off, path) in enumerate(starts):
        p_start = start if i == 0 else start + datetime.timedelta(seconds=min(off, total))
        p_end = end if i == len(starts) - 1 else \
            start + datetime.timedelta(seconds=min(starts[i + 1][0], total))
        if p_end > p_start:
            out.append(Programme(channel, p_start, p_end, path, title or ""))
    return out


def programmes(conn, stations: List[dict], start: datetime.datetime,
               end: datetime.datetime) -> List[Programme]:
    """Every programme on these stations that overlaps [start, end), by
    channel then time. One programme running on across blocks (the same
    file, back to back) is one entry."""
    by_name = {s["network_name"]: int(s["channel_number"]) for s in stations}
    if not by_name:
        return []
    # A playlist channel (MTV: a block per video, a few minutes each) is
    # what the Guide shows for it: the channel's guide description (else
    # its name) across its schedule, an entry per hour, not every video.
    playlist_title = {s["network_name"]: ((s.get("guide_description") or "").strip()
                                          or s["network_name"])
                      for s in stations if (s.get("network_type") or "").lower() == "playlist"}
    marks = ",".join("?" * len(by_name))
    rows = conn.execute(
        f"SELECT station, start_time, end_time, title, plan_json, block_kind FROM liquid_blocks "
        f"WHERE station IN ({marks}) AND end_time > ? AND start_time < ? "
        # A playlist channel's blocks (MTV's) have no kind: they were left
        # out, and the apps showed "Unknown Airing" there all day.
        f"AND (block_kind IS NULL OR block_kind IN ('content', 'random_fill', 'stack', 'offair')) "
        f"ORDER BY station, start_time",
        (*by_name.keys(), start.isoformat(sep=" ", timespec="seconds"),
         end.isoformat(sep=" ", timespec="seconds"))).fetchall()
    out: List[Programme] = []
    for station, s_iso, e_iso, title, plan_json, kind in rows:
        b_start, b_end = _parse_dt(s_iso), _parse_dt(e_iso)
        if b_start is None or b_end is None or b_end <= b_start:
            continue
        if kind == "offair":
            # Named, so the apps don't show "Unknown Airing" there.
            pieces = [Programme(by_name[station], b_start, b_end, None, OFF_AIR_TITLE)]
        elif station in playlist_title:
            pieces = [Programme(by_name[station], b_start, b_end, None, playlist_title[station])]
        else:
            try:
                plan = json.loads(plan_json) if plan_json else []
            except (TypeError, ValueError):
                plan = []
            pieces = split_block(by_name[station], b_start, b_end, title, plan)
        for p in pieces:
            prev = out[-1] if out else None
            # The same file running on (or off air running on) is one entry.
            if (prev is not None and prev.channel == p.channel and prev.stop == p.start
                    and prev.path == p.path
                    and (p.path is not None or prev.title == p.title)):
                prev.stop = p.stop
            else:
                out.append(p)
    out = [piece for p in out for piece in (_by_hour(p) if p.path is None
                                            and p.title != OFF_AIR_TITLE else [p])]
    out.sort(key=lambda p: (p.channel, p.start))
    return out


def _by_hour(p: Programme) -> List[Programme]:
    """A long stretch cut at each hour, so the apps show it as hours."""
    out: List[Programme] = []
    start = p.start
    while start < p.stop:
        hour = start.replace(minute=0, second=0, microsecond=0) + datetime.timedelta(hours=1)
        stop = min(hour, p.stop)
        out.append(Programme(p.channel, start, stop, None, p.title))
        start = stop
    return out


def _xmltv_time(dt: datetime.datetime) -> str:
    """Schedule times are the server's local time; XMLTV wants the offset."""
    aware = dt.astimezone() if dt.tzinfo is None else dt
    return aware.strftime("%Y%m%d%H%M%S %z")


def _image_url(raw: Optional[str], root: str) -> Optional[str]:
    """An image address the app can fetch: TMDB paths go to TMDB, the
    server's own image routes get the address the app reached us at."""
    if not raw:
        return None
    if raw.startswith(("http://", "https://")):
        from urllib.parse import urlsplit
        parts = urlsplit(raw)
        if parts.hostname in ("127.0.0.1", "localhost", "::1"):
            rest = parts.path + (f"?{parts.query}" if parts.query else "")
            return f"{root}{rest}"
        return raw
    if raw.startswith("/library/") or raw.startswith("/runtime/"):
        return f"{root}{raw}"
    if raw.startswith("/"):
        return f"https://image.tmdb.org/t/p/w780{raw}"
    return None


def _off_air_xml(p: Programme, device: Optional[str] = None) -> str:
    back = p.stop.strftime("%I:%M %p").lstrip("0")
    return "\n".join([
        f'  <programme start="{_xmltv_time(p.start)}" stop="{_xmltv_time(p.stop)}" '
        f'channel="{channel_id(p.channel, device)}">',
        f"    <title>{OFF_AIR_TITLE}</title>",
        f"    <desc>Back at {back}.</desc>",
        "  </programme>"])


def _programme_xml(p: Programme, meta: Optional[dict], root: str,
                   first_aired: Optional[datetime.datetime] = None,
                   device: Optional[str] = None) -> str:
    if p.path is None and p.title == OFF_AIR_TITLE:
        return _off_air_xml(p, device)
    if p.path is None:
        # A playlist channel's stretch: what the Guide shows for it.
        return "\n".join([
            f'  <programme start="{_xmltv_time(p.start)}" stop="{_xmltv_time(p.stop)}" '
            f'channel="{channel_id(p.channel, device)}">',
            f"    <title>{_xml_escape(p.title)}</title>",
            "  </programme>"])
    meta = meta or {}
    show = meta.get("show_title")
    is_movie = not show and bool(meta.get("title"))
    title = show or meta.get("title") or p.title or "Krevon"
    parts = [f'  <programme start="{_xmltv_time(p.start)}" stop="{_xmltv_time(p.stop)}" '
             f'channel="{channel_id(p.channel, device)}">',
             f"    <title>{_xml_escape(title)}</title>"]
    ep_title = meta.get("episode_title") if not is_movie else None
    if ep_title:
        parts.append(f"    <sub-title>{_xml_escape(ep_title)}</sub-title>")
    desc = meta.get("episode_overview") if not is_movie else meta.get("description")
    desc = desc or meta.get("description")
    if desc:
        parts.append(f"    <desc>{_xml_escape(desc)}</desc>")
    year = meta.get("release_year")
    if is_movie and year:
        parts.append(f"    <date>{_xml_escape(str(year))}</date>")
    parts.append(f"    <category>{'Movie' if is_movie else 'Series'}</category>")
    if is_movie:
        img = _image_url(meta.get("image_url"), root) or _image_url(meta.get("movie_backdrop_path"), root)
    else:
        img = _image_url(meta.get("episode_still_path"), root)
    if img:
        parts.append(f"    <icon src={_xml_attr(img)}/>")
    season, episode = meta.get("season_number"), meta.get("episode_number")
    if not is_movie and isinstance(season, int) and isinstance(episode, int) \
            and season > 0 and episode > 0:
        parts.append(f'    <episode-num system="xmltv_ns">{season - 1}.{episode - 1}.</episode-num>')
        parts.append(f'    <episode-num system="onscreen">S{season:02d}E{episode:02d}</episode-num>')
    # Krevon's NEW is the first airing on this channel (first_aired_io):
    # aired here before → a repeat; this is that first airing → new.
    # Unknown: neither (the apps decide).
    if first_aired is not None:
        if first_aired < p.start:
            parts.append(f'    <previously-shown start="{_xmltv_time(first_aired)}"/>')
        elif first_aired < p.stop:
            # The first airing is this one: it is recorded at the episode's
            # own start, after a block's opening bump or ident, so it is
            # within this entry, not always at its first second (review
            # 2026-12-09: almost nothing was marked new).
            parts.append("    <new/>")
    parts.append("  </programme>")
    return "\n".join(parts)


def _first_airings(conn, stations: List[dict]) -> Dict[Tuple[str, str], datetime.datetime]:
    """{(station, realpath): first airing on that station}; empty when
    the table isn't there yet."""
    names = [s["network_name"] for s in stations]
    if not names:
        return {}
    out: Dict[Tuple[str, str], datetime.datetime] = {}
    try:
        rows = conn.execute(
            f"SELECT station, realpath, first_aired_at FROM station_first_aired "
            f"WHERE station IN ({','.join('?' * len(names))})", names).fetchall()
    except sqlite3.OperationalError as e:
        if "no such table" in str(e):
            return {}
        raise                      # a failed read: the guide isn't whole
    for station, rp, at in rows:
        dt = _parse_dt(at)
        if dt is not None:
            out[(station, rp)] = dt.replace(tzinfo=None)
    return out


class GuideReadFailed(Exception):
    pass


def xmltv(root: str, stations: List[dict], *, db_path: Optional[str] = None,
          now: Optional[datetime.datetime] = None, days: int = GUIDE_DAYS,
          device: Optional[str] = None, strict: bool = False) -> str:
    """The guide for these stations, from a little before now to `days` ahead."""
    from krevon import db_util
    from krevon.exports import program_guide
    now = now or datetime.datetime.now()
    start, end = now - GUIDE_LOOKBACK, now + datetime.timedelta(days=days)
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<!DOCTYPE tv SYSTEM "xmltv.dtd">',
           '<tv generator-info-name="Krevon" generator-info-url="https://krevon.tv">']
    for s in stations:
        n = int(s["channel_number"])
        name = s.get("network_name") or f"Channel {n}"
        out.append(f'  <channel id="{channel_id(n, device)}">')
        out.append(f"    <display-name>{_xml_escape(name)}</display-name>")
        out.append(f"    <display-name>{n}</display-name>")
        out.append(f"    <lcn>{n}</lcn>")
        logo = _logo_url(root, s)
        if logo:
            out.append(f"    <icon src={_xml_attr(logo)}/>")
        out.append("  </channel>")
    try:
        with db_util.connect_db(db_path or program_guide._db_path()) as conn:
            progs = programmes(conn, stations, start, end)
            aired = _first_airings(conn, stations)
            names = {int(s["channel_number"]): s["network_name"] for s in stations}
            cache: Dict[str, Optional[dict]] = {}
            real: Dict[str, str] = {}      # one realpath per file, not per airing
            for p in progs:
                meta = program_guide._lookup_library_meta(conn, p.path, cache) if p.path else None
                first = None
                if p.path:
                    if p.path not in real:
                        real[p.path] = os.path.realpath(p.path)
                    first = aired.get((names.get(p.channel), real[p.path]))
                out.append(_programme_xml(p, meta, root, first, device))
    except Exception as e:  # noqa: BLE001
        if strict:
            raise GuideReadFailed(str(e)) from e
        _log.warning("tuner guide: schedule read failed: %s", e)
    out.append("</tv>")
    return "\n".join(out) + "\n"


_guide_cache: Dict[Tuple[str, str], Tuple[float, Any, str]] = {}
_guide_lock = threading.Lock()
# One build at a time: Plex and Jellyfin asking together share it.
_guide_build_lock = threading.Lock()
_GUIDE_CACHE_MAX = 16          # one per address the apps use; bounded


def schedule_fingerprint(db_path: Optional[str] = None) -> Any:
    """Changes whenever a schedule does: rows added or removed (row count,
    newest id) or rewritten in place (newest last_modified_at, which every
    rebuild's upsert stamps, and the plans' total length). Rebuilds also
    run outside this process, so the guide asks the database rather than
    waiting to be told (~50 ms on a year of schedule; the guide is asked
    for a few times a day). The plans' and titles' length is there
    because the two writers stamp last_modified_at differently (UTC and
    local time): west of UTC a rewrite by the local-time one didn't move
    the newest stamp (review 2026-12-09)."""
    from krevon import db_util
    from krevon.exports import program_guide
    try:
        with db_util.connect_db(db_path or program_guide._db_path()) as conn:
            return tuple(conn.execute(
                "SELECT count(*), max(id), max(last_modified_at), total(length(plan_json)), "
                "total(length(title)) FROM liquid_blocks").fetchone())
    except Exception:  # noqa: BLE001
        return None


def cached_xmltv(root: str, stations: List[dict], device: Optional[str] = None) -> str:
    """The guide, built again when any schedule has changed, and at least
    every few minutes (titles and pictures change in the library too)."""
    sig = (root, device or "", ",".join(f"{s['channel_number']}:{s['network_name']}" for s in stations))
    fp = schedule_fingerprint()
    now = time.monotonic()
    with _guide_lock:
        seen = hit = _guide_cache.get(sig)
        if hit and fp is not None and hit[1] == fp and now - hit[0] < _GUIDE_CACHE_SECONDS:
            return hit[2]
    with _guide_build_lock:
        with _guide_lock:       # built by the request before us meanwhile?
            hit = _guide_cache.get(sig)
        if hit is not None and hit is not seen and fp is not None and hit[1] == fp:
            return hit[2]
        return _build_guide(sig, fp, root, stations, device)


def _build_guide(sig, fp, root: str, stations: List[dict], device: Optional[str]) -> str:
    now = time.monotonic()
    # A guide that could not be read whole is not kept: the last whole one
    # goes out instead, and the next request tries again. It used to be
    # cached for five minutes with no programmes in it (a "database is
    # locked" during a rebuild), and the apps keep a guide for a day
    # (review 2026-12-09).
    try:
        body = xmltv(root, stations, device=device, strict=True)
    except GuideReadFailed as e:
        _log.info("tuner guide: schedule not readable just now (%s); the last guide goes out", e)
        with _guide_lock:
            hit = _guide_cache.get(sig)
        if hit:
            return hit[2]
        # No whole guide to fall back on: the apps are told to try again
        # (an empty guide with "200 OK" was kept by them; review
        # 2026-12-09).
        raise
    with _guide_lock:
        if sig not in _guide_cache and len(_guide_cache) >= _GUIDE_CACHE_MAX:
            _guide_cache.pop(min(_guide_cache, key=lambda k: _guide_cache[k][0]), None)
        _guide_cache[sig] = (now, fp, body)
    return body


def forget_guide() -> None:
    """Schedules changed: the next guide request builds afresh."""
    with _guide_lock:
        _guide_cache.clear()


# ---------------------------------------------------------------------
# The stream
# ---------------------------------------------------------------------


def _manifest_path(channel: int) -> str:
    ch_dir = os.path.join(_BROADCAST_ROOT, f"ch_{channel}")
    master = os.path.join(ch_dir, "master", "stream.m3u8")
    return master if os.path.isfile(master) else os.path.join(ch_dir, "primary", "stream.m3u8")


def parse_manifest(text: str) -> Tuple[int, List[str]]:
    """(media sequence of the first segment, segment names in order)."""
    seq, names = 0, []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            try:
                seq = int(line.split(":", 1)[1])
            except ValueError:
                seq = 0
        elif line and not line.startswith("#"):
            names.append(line)
    return seq, names


def segment_path(channel: int, name: str) -> Optional[str]:
    """Where a playlist's segment is on disk, as the HLS route finds it:
    a bare name is the single encoder's; "16x9/seg.ts" a variant's."""
    if ".." in name or "\\" in name:
        return None
    parts = name.split("/")
    ch_dir = os.path.join(_BROADCAST_ROOT, f"ch_{channel}")
    if len(parts) == 1 and parts[0]:
        return os.path.join(ch_dir, "primary", parts[0])
    if len(parts) == 2 and all(parts):
        return os.path.join(ch_dir, parts[0], parts[1])
    return None


def _read(path: str) -> Optional[bytes]:
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


async def ts_stream(channel: int, registry=None) -> AsyncIterator[bytes]:
    """Channel N's live segments, one after another, from the newest one
    now, until the app hangs up. Every segment sent tells the encoder
    someone is still watching; hanging up asks it to stop (after the
    usual grace, and only if nobody else is watching)."""
    if registry is None:
        from krevon.livetv_broadcaster import BroadcasterRegistry
        registry = BroadcasterRegistry.shared()
    sent: Optional[int] = None
    last_new = time.monotonic()
    restarted = False
    _stream_began(channel)
    try:
        while True:
            text = await asyncio.to_thread(_read, _manifest_path(channel))
            seq, names = parse_manifest(text.decode("utf-8", "replace")) if text else (0, [])
            if names:
                newest = seq + len(names) - 1
                if sent is not None and newest < sent:
                    sent = None            # the encoder started over
                if sent is None:
                    sent = newest - 1      # begin with the newest segment
                for i, name in enumerate(names):
                    if seq + i <= sent:
                        continue
                    path = segment_path(channel, name)
                    body = await asyncio.to_thread(_read, path) if path else None
                    sent = seq + i
                    if not body:
                        continue
                    # Off the event loop: it takes the registry's lock,
                    # which a channel starting up holds for seconds (every
                    # request on the server waited; review 2026-12-09).
                    await asyncio.to_thread(registry.mark_viewer_alive, channel)
                    last_new = time.monotonic()
                    restarted = False
                    yield body
            quiet = time.monotonic() - last_new
            if quiet > _GIVE_UP_AFTER_SECONDS:
                _log.info("tuner: channel %d sent nothing for %.0f s; ending the stream",
                          channel, quiet)
                return
            if quiet > _RESTART_AFTER_SECONDS and not restarted:
                restarted = True
                await asyncio.to_thread(registry.get_or_start, channel)
            await asyncio.sleep(_POLL_SECONDS)
    finally:
        if _stream_ended(channel):
            try:
                registry.request_release(channel)
            except Exception:  # noqa: BLE001
                pass


# ---------------------------------------------------------------------
# What the apps get: the stream with AC3 sound
# ---------------------------------------------------------------------

# A real network tuner sends AC3 sound, and the apps are made for it. A
# freshly installed Plex can't even read AAC sound until it has
# downloaded its AAC decoder, which Live TV never asks for ("sample rate
# not set", "Could not tune channel"; tried 2026-12-08). So each app
# stream gets a small converter: the picture is copied, the sound
# becomes AC3. Browsers keep the AAC stream as before.
_AC3_KBPS = 192


def converter_argv() -> List[str]:
    return [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
        # Our pieces carry their sound from the start, so a short look
        # is enough; a long one would hold back the first picture.
        "-probesize", "500000", "-analyzeduration", "1000000",
        "-fflags", "+discardcorrupt",
        "-f", "mpegts", "-i", "pipe:0",
        "-map", "0:v?", "-map", "0:a?",
        "-c:v", "copy",
        "-c:a", "ac3", "-b:a", f"{_AC3_KBPS}k",
        "-f", "mpegts", "-muxdelay", "0", "pipe:1",
    ]


async def app_stream(channel: int, registry=None) -> AsyncIterator[bytes]:
    """Channel N as the apps get it: ts_stream through the converter.
    Without ffmpeg (it is part of every install, so only in a broken
    one) the stream goes out as it is."""
    import shutil
    if shutil.which("ffmpeg") is None:
        _log.warning("tuner: ffmpeg not found; channel %d goes out with AAC sound", channel)
        async for chunk in ts_stream(channel, registry):
            yield chunk
        return
    # Its errors to a scratch file (a pipe nobody reads could fill and
    # stall it), read back if it ends on its own (review 2026-12-09: a
    # failed conversion left nothing to go on).
    import tempfile
    errors = tempfile.TemporaryFile()
    proc = await asyncio.create_subprocess_exec(
        *converter_argv(), stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=errors)
    killed = False

    async def feed():
        source = ts_stream(channel, registry)
        try:
            async for piece in source:
                proc.stdin.write(piece)
                await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            await source.aclose()
            try:
                proc.stdin.close()
            except Exception:  # noqa: BLE001
                pass

    feeder = asyncio.create_task(feed())
    try:
        while True:
            chunk = await proc.stdout.read(65536)
            if not chunk:
                break
            yield chunk
    finally:
        feeder.cancel()
        try:
            await feeder
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass
        if proc.returncode is None:
            killed = True
            proc.kill()
        try:
            await proc.wait()
        except Exception:  # noqa: BLE001
            pass
        try:
            if not killed and proc.returncode not in (0, None):
                from krevon.phone_copies import _tail
                said = _tail(errors, 600).strip()
                _log.info("tuner: channel %d's converter stopped (exit %s): %s",
                          channel, proc.returncode, said or "no message")
        finally:
            errors.close()

