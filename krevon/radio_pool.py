"""The songs a radio channel chooses from (2026-12-10).

Library rows become songs: one per recording, the same song in two formats
(an MP3 and a FLAC of it) or as "(Remastered 2011)" counted once, and played
from the file in the format the channel prefers. "(Live)" and "(Acoustic)"
stay songs of their own.

A daypart's rules then say which songs are on then (``matches``).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Set

from krevon import music_genre
from krevon.radio_config import Rules

# "(Remastered 2011)", "[2009 Remaster]", "(Mono)", "(Single Version)",
# "- Remastered 2011", "- 2011 Remaster": the same recording.
_VERSION = re.compile(
    r"\s*(?:[\(\[][^\)\]]*\b(?:remaster(?:ed)?|mono|stereo|single version|album version|"
    r"radio edit|explicit|clean|bonus track|deluxe)\b[^\)\]]*[\)\]]"
    r"|\s-\s(?:\d{4}\s+)?(?:remaster(?:ed)?|mono|stereo|single version|album version|radio edit)\b.*$)",
    re.IGNORECASE)


def _fold(text: Any) -> str:
    from krevon.library_io import _fold as fold
    return " ".join(fold(text).split())


def song_title(title: str) -> str:
    """A title without the tags that only name a version of it."""
    return _VERSION.sub("", title or "").strip() or (title or "").strip()


@dataclass
class Song:
    key: str                     # artist + title, folded
    artist_key: str
    album_key: str
    title: str
    artist: str
    album: str
    year: Optional[int]
    genres: List[str]
    row: Dict[str, Any]          # the file it plays from
    files: List[str] = field(default_factory=list)   # every file of it (realpaths and paths)
    entry_ids: Set[int] = field(default_factory=set)

    @property
    def duration(self) -> float:
        return float(self.row.get("duration") or 0)

    @property
    def realpath(self) -> str:
        return self.row.get("realpath") or ""


def _ext(row: Dict[str, Any]) -> str:
    return os.path.splitext(row.get("realpath") or row.get("path") or "")[1].lower().lstrip(".")


def songs_from(rows: Iterable[Dict[str, Any]], prefer_formats: List[str]) -> List[Song]:
    """Music rows as songs, each played from its preferred file."""
    rank = {f: i for i, f in enumerate(prefer_formats)}
    by_key: Dict[str, Song] = {}
    for r in rows:
        if (r.get("category") or "") != "music" or float(r.get("duration") or 0) <= 0:
            continue
        artist = (r.get("artist_override") or r.get("artist") or r.get("album_artist")
                  or r.get("derived_tag") or "")
        group_artist = (r.get("artist_override") or r.get("album_artist") or r.get("artist")
                        or r.get("derived_tag") or "")
        title = (r.get("track_title_override") or r.get("track_title") or r.get("title") or "")
        album = r.get("album_override") or r.get("album") or ""
        artist_key = _fold(group_artist)
        key = artist_key + "\x1f" + _fold(song_title(title))
        try:
            year = int(str(r.get("release_year") or "")[:4])
        except ValueError:
            year = None
        names = [n for n in (r.get("realpath"), r.get("path")) if n]
        s = by_key.get(key)
        if s is None:
            s = by_key[key] = Song(key=key, artist_key=artist_key, album_key=artist_key + "\x1f" + _fold(album),
                                   title=song_title(title) or "Untitled", artist=artist, album=album, year=year,
                                   genres=music_genre.genres(r.get("genres")), row=r)
        elif rank.get(_ext(r), len(rank)) < rank.get(_ext(s.row), len(rank)):
            s.row = r
        s.files.extend(names)
        if r.get("id") is not None:
            s.entry_ids.add(int(r["id"]))
        if s.year is None and year:
            s.year = year
        for g in music_genre.genres(r.get("genres")):
            if g.casefold() not in {x.casefold() for x in s.genres}:
                s.genres.append(g)
    return list(by_key.values())


def matches(song: Song, rules: Rules, *, allowed_ids: Optional[Set[int]] = None,
            folders: Optional[List[str]] = None) -> bool:
    """Is the song on under these rules? `allowed_ids`: the songs of the
    daypart's mix or playlist (None: no such rule); `folders`: its folders
    as realpath prefixes."""
    if allowed_ids is not None and not (song.entry_ids & allowed_ids):
        return False
    if folders and not any(f.startswith(p) for f in song.files for p in folders):
        return False
    if rules.max_seconds and song.duration > rules.max_seconds:
        return False
    if rules.exclude_artists and song.artist_key in {_fold(a) for a in rules.exclude_artists}:
        return False
    if rules.artists and song.artist_key not in {_fold(a) for a in rules.artists}:
        return False
    if rules.decades and (song.year is None or song.year // 10 * 10 not in rules.decades):
        return False
    if rules.genres:
        mine = [_fold(g) for g in song.genres]
        # "rock" takes "Soft Rock" and "Rock & Roll"; "soft rock" only those.
        if not any(_fold(w) in g for w in rules.genres for g in mine):
            return False
    return True


def folder_prefixes(folders: List[str]) -> List[str]:
    out = []
    for f in folders:
        try:
            p = os.path.realpath(f)
        except (OSError, ValueError):
            p = f
        out.append(p.rstrip(os.sep) + os.sep)
        out.append(f.rstrip("/") + "/")          # the stored form (media/...)
    return out
