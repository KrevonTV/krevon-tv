"""A radio channel's settings (2026-12-10).

A radio channel is a playlist channel of the music folder
(``network_type: "playlist"``, ``playlist_dir`` the music folder) with
``playlist_mode: "radio"``: its songs are chosen by the time of day
(dayparts) under radio rotation rules, ahead of time on the server like any
schedule, so every TV agrees on what plays and tuning in lands mid-song.
A TV that doesn't know radio plays it as the playlist it is.

    "radio": {
      "rotation": {"artist_separation": 8, "song_separation_hours": 6,
                   "album_separation": 3},
      "prefer_formats": ["flac", "m4a", "ogg", "mp3"],
      "dayparts": [
        {"id": "am", "label": "Mellow Mornings", "description": "...",
         "days": ["mon", "tue", "wed", "thu", "fri"],
         "start": "06:00", "end": "10:00",
         "rules": {"genres": ["soft rock", "folk"], "decades": [1970, 1980],
                   "artists": [], "exclude_artists": [], "folders": [],
                   "mix": null, "playlist_id": null, "max_seconds": 420}},
        {"id": "all", "label": "Krevon Radio", "start": "00:00", "end": "24:00"}
      ],
      "station_ids": {"every_songs": 4, "top_of_hour": true, "folder": ""}
    }

Station IDs (2026-12-17): the station's own clips ("You're listening to
...") played before a song: before every fourth song and before the first
song of each hour, unless ``station_ids`` says otherwise (``every_songs``
0: not by count; ``top_of_hour`` false: not by the hour). The clips are
the audio files in the bumps library's folder named after the station (or
the one ``folder`` names). No clips: none are played.

The first daypart whose days and hours hold a moment is the one on then; a
range past midnight (22:00-02:00) belongs to the day it starts on. With no
daypart on, the whole library plays (as "Krevon Radio").
"""
from __future__ import annotations

import datetime
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DEFAULT_LABEL = "Krevon Radio"


@dataclass
class Rotation:
    artist_separation: int = 8          # songs between two by one artist
    song_separation_hours: float = 6.0  # hours before a song plays again
    album_separation: int = 3           # songs between two from one album


@dataclass
class Rules:
    genres: List[str] = field(default_factory=list)
    decades: List[int] = field(default_factory=list)
    artists: List[str] = field(default_factory=list)
    exclude_artists: List[str] = field(default_factory=list)
    folders: List[str] = field(default_factory=list)
    mix: Optional[str] = None
    playlist_id: Optional[int] = None
    max_seconds: Optional[float] = None

    def empty(self) -> bool:
        return not (self.genres or self.decades or self.artists or self.exclude_artists
                    or self.folders or self.mix or self.playlist_id or self.max_seconds)


@dataclass
class Daypart:
    id: str
    label: str
    description: str = ""
    days: List[str] = field(default_factory=lambda: list(DAYS))
    start: int = 0          # minutes after midnight
    end: int = 24 * 60      # minutes after midnight; at or before start = past midnight
    rules: Rules = field(default_factory=Rules)

    def holds(self, when: datetime.datetime) -> bool:
        minute = when.hour * 60 + when.minute
        day = DAYS[when.weekday()]
        if self.start < self.end:
            return day in self.days and self.start <= minute < self.end
        # Past midnight: the evening of a listed day, or the small hours
        # after one.
        if minute >= self.start:
            return day in self.days
        yesterday = DAYS[(when.weekday() - 1) % 7]
        return minute < self.end and yesterday in self.days

    def ends_after(self, when: datetime.datetime) -> datetime.datetime:
        """When this daypart (on at `when`) is over."""
        base = when.replace(hour=0, minute=0, second=0, microsecond=0)
        minute = when.hour * 60 + when.minute
        if self.start < self.end or minute < self.end:
            return base + datetime.timedelta(minutes=self.end)
        return base + datetime.timedelta(days=1, minutes=self.end)


@dataclass
class StationIds:
    every_songs: int = 4       # a station ID before every this-many-th song (0: not by count)
    top_of_hour: bool = True   # and before the first song of each hour
    folder: str = ""           # the bumps folder with the clips ("": the one named after the station)


@dataclass
class RadioConfig:
    rotation: Rotation
    prefer_formats: List[str]
    dayparts: List[Daypart]
    station_ids: StationIds = field(default_factory=StationIds)

    def daypart_at(self, when: datetime.datetime) -> Daypart:
        for d in self.dayparts:
            if d.holds(when):
                return d
        return Daypart(id="", label=DEFAULT_LABEL)


def is_radio(station_conf: Dict[str, Any]) -> bool:
    return (station_conf.get("network_type") == "playlist"
            and (station_conf.get("playlist_mode") or "") == "radio")


def _minutes(text: Any, what: str, problems: List[str]) -> Optional[int]:
    try:
        h, m = str(text).strip().split(":")
        h, m = int(h), int(m)
    except (ValueError, AttributeError):
        problems.append(f"{what} {text!r} isn't a time like 06:30")
        return None
    if not (0 <= h <= 24 and 0 <= m < 60) or (h == 24 and m):
        problems.append(f"{what} {text!r} isn't a time of day")
        return None
    return h * 60 + m


def _strings(v: Any) -> List[str]:
    if isinstance(v, str):
        v = [v]
    return [str(x).strip() for x in (v or []) if str(x).strip()] if isinstance(v, list) else []


def parse(station_conf: Dict[str, Any]) -> RadioConfig:
    """The channel's radio settings; what can't be read is left at its
    default (``problems`` says what)."""
    return parse_with_problems(station_conf)[0]


def parse_with_problems(station_conf: Dict[str, Any]):
    problems: List[str] = []
    raw = station_conf.get("radio") or {}
    if not isinstance(raw, dict):
        problems.append("radio isn't an object")
        raw = {}
    rot = raw.get("rotation") or {}
    rotation = Rotation()
    if isinstance(rot, dict):
        for key, kind in (("artist_separation", int), ("song_separation_hours", float),
                          ("album_separation", int)):
            if key in rot and rot[key] is not None:
                try:
                    value = kind(rot[key])
                    if value < 0:
                        raise ValueError
                    setattr(rotation, key, value)
                except (TypeError, ValueError):
                    problems.append(f"rotation.{key} {rot[key]!r} isn't a number of 0 or more")
    formats = [f.lower().lstrip(".") for f in _strings(raw.get("prefer_formats"))] \
        or ["flac", "m4a", "ogg", "opus", "mp3"]
    dayparts: List[Daypart] = []
    for i, d in enumerate(raw.get("dayparts") or []):
        if not isinstance(d, dict):
            problems.append(f"daypart {i + 1} isn't an object")
            continue
        label = str(d.get("label") or "").strip() or DEFAULT_LABEL
        did = str(d.get("id") or "").strip() or f"part{i + 1}"
        start = _minutes(d.get("start", "00:00"), f"{label}: start", problems)
        end = _minutes(d.get("end", "24:00"), f"{label}: end", problems)
        if start is None or end is None:
            continue
        if start == 24 * 60:
            problems.append(f"{label}: start can't be 24:00")
            continue
        named = _strings(d.get("days"))
        bad = [x for x in named if x.lower()[:3] not in DAYS]
        if bad:
            problems.append(f"{label}: days {bad} aren't mon..sun")
        days = [x.lower()[:3] for x in named if x.lower()[:3] in DAYS] or list(DAYS)
        r = d.get("rules") or {}
        rules = Rules()
        if isinstance(r, dict):
            rules.genres = _strings(r.get("genres"))
            rules.artists = _strings(r.get("artists"))
            rules.exclude_artists = _strings(r.get("exclude_artists"))
            rules.folders = _strings(r.get("folders"))
            for dec in r.get("decades") or []:
                try:
                    rules.decades.append(int(dec) // 10 * 10)
                except (TypeError, ValueError):
                    problems.append(f"{label}: decade {dec!r} isn't a year like 1980")
            rules.mix = (str(r["mix"]).strip() or None) if r.get("mix") else None
            if r.get("playlist_id") not in (None, ""):
                try:
                    rules.playlist_id = int(r["playlist_id"])
                except (TypeError, ValueError):
                    problems.append(f"{label}: playlist_id {r['playlist_id']!r} isn't a number")
            if r.get("max_seconds") not in (None, ""):
                try:
                    rules.max_seconds = float(r["max_seconds"])
                except (TypeError, ValueError):
                    problems.append(f"{label}: max_seconds {r['max_seconds']!r} isn't a number")
        dayparts.append(Daypart(id=did, label=label, description=str(d.get("description") or "").strip(),
                                days=days, start=start, end=end, rules=rules))
    ids = StationIds()
    raw_ids = raw.get("station_ids")
    if raw_ids is not None and not isinstance(raw_ids, dict):
        problems.append("station_ids isn't an object")
    elif isinstance(raw_ids, dict):
        if raw_ids.get("every_songs") is not None:
            try:
                every = int(raw_ids["every_songs"])
                if every < 0:
                    raise ValueError
                ids.every_songs = every
            except (TypeError, ValueError):
                problems.append(f"station_ids.every_songs {raw_ids['every_songs']!r} isn't a number of 0 or more")
        if raw_ids.get("top_of_hour") is not None:
            ids.top_of_hour = bool(raw_ids["top_of_hour"])
        ids.folder = str(raw_ids.get("folder") or "").strip()
    return RadioConfig(rotation=rotation, prefer_formats=formats, dayparts=dayparts, station_ids=ids), problems
