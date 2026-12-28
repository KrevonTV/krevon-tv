"""Genres from MusicBrainz for songs whose tags have none (2026-12-10).

Many libraries carry no genre tags at all (iTunes purchases ripped without
them, a whole library in "[]"), so the decade mixes came but the genre
mixes never did, and the radio channel's genre dayparts found nothing.

For each album whose songs were read and had no genre (``genres = '[]'``):
the artist on MusicBrainz, its release groups (browsed, genres included),
the album's by its title, and its genres (the ones most voted for, up to
three); when it has none, the artist's; when the artist has none, its other
albums' together. They go to that album's songs only; a song with genres of its own
is never touched.

Through music_enricher's client: its disk cache, its 1.1 s between requests
(MusicBrainz's limit for anonymous clients) and its generic User-Agent.
Albums MusicBrainz has nothing for are noted in a small state file
(runtime/music_genre_online.json) and asked about again after 30 days; a
network failure ends the pass and notes nothing.

main_config.json ``music_genre_lookup``: ``{"enabled": true}`` (off: no
lookups).
"""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from krevon.agent_supervisor import supervised

_log = logging.getLogger("Krevon.music_genre_online")

_STATE_PATH = os.path.join("runtime", "music_genre_online.json")
_RETRY_DAYS = 30
_MAX_GENRES = 3
# A release group from the search counts only when MusicBrainz is this sure.
_MIN_SCORE = 85

_SMALL = {"and", "of", "the", "n", "a", "in", "for"}
_UPPER = {"r&b": "R&B", "edm": "EDM", "idm": "IDM", "uk": "UK", "us": "US", "dj": "DJ",
          "ebm": "EBM", "nwobhm": "NWOBHM", "j-pop": "J-Pop", "k-pop": "K-Pop", "lo-fi": "Lo-Fi"}


class Offline(Exception):
    """MusicBrainz couldn't be reached: try again on a later pass."""


def display_name(name: str) -> str:
    """MusicBrainz's lower-case genre as the library shows one:
    "synth-pop" → "Synth-Pop", "drum and bass" → "Drum and Bass"."""
    name = (name or "").strip()
    if name.lower() in _UPPER:
        return _UPPER[name.lower()]
    words = name.split(" ")
    out = []
    for i, w in enumerate(words):
        if w.lower() in _UPPER:
            out.append(_UPPER[w.lower()])
        elif i > 0 and w.lower() in _SMALL:
            out.append(w.lower())
        else:
            out.append("-".join(p[:1].upper() + p[1:] for p in w.split("-")))
    return " ".join(out)


def pick(genres: List[Dict[str, Any]]) -> List[str]:
    """The most voted genres: up to three, each with at least a third of
    the top one's votes."""
    rows = [(int(g.get("count") or 0), str(g.get("name") or "").strip()) for g in genres or []]
    rows = [r for r in rows if r[1]]
    if not rows:
        return []
    rows.sort(key=lambda r: (-r[0], r[1]))
    top = max(rows[0][0], 1)
    keep = [n for c, n in rows if c >= max(1, top / 3.0)] or [rows[0][1]]
    return [display_name(n) for n in keep[:_MAX_GENRES]]


def _quote(text: str) -> str:
    return re.sub(r'(["\\])', r"\\\1", text or "")


class _Client:
    """MusicBrainz through music_enricher (cache, throttle, User-Agent).
    `get` is (key, url, params) → JSON or None; injectable for tests."""

    # MusicBrainz sheds load with a 503 and "Retry-After: 1" now and then
    # (seen from the master on the first pass, 2026-12-10): wait and ask
    # again before taking it as down.
    RETRY_WAITS = (2.0, 5.0, 10.0)

    def __init__(self, get: Optional[Callable[..., Optional[Dict[str, Any]]]] = None,
                 cached: Optional[Callable[[str], bool]] = None,
                 sleep: Callable[[float], None] = time.sleep):
        self._sleep = sleep
        if get is None:
            from krevon import music_enricher as me
            self._base = me._MB_BASE
            self._get = lambda key, url, params: me._cached_get_json(key, url, params=params)
            self._cached = lambda key: os.path.exists(me._cache_path(key))
        else:
            self._base = "https://musicbrainz.org/ws/2"
            self._get = get
            self._cached = cached or (lambda key: True)

    def _json(self, key: str, path: str, params: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        url = f"{self._base}/{path}"
        data = self._get(key, url, params)
        for wait in self.RETRY_WAITS:
            if data is not None or self._cached(key):
                return data
            self._sleep(wait)
            data = self._get(key, url, params)
        if data is None and not self._cached(key):
            raise Offline(path)          # no answer at all (a 404 is cached)
        return data

    def artist(self, name: str) -> Optional[str]:
        data = self._json(f"artist:search:{name.lower()}", "artist",
                          {"query": f'artist:"{_quote(name)}"', "fmt": "json", "limit": 5})
        hits = (data or {}).get("artists") or []
        hits = [a for a in hits if int(a.get("score") or 0) >= _MIN_SCORE]
        hits.sort(key=lambda a: -int(a.get("score") or 0))
        return hits[0].get("id") if hits else None

    # Searching by artist id ("arid:") answered 503 "busy" every time from
    # the master while other searches answered (2026-12-10): the artist's
    # release groups are browsed instead, their genres with them, one
    # request per hundred, cached and shared by all of the artist's albums.
    MAX_GROUPS = 300

    def release_groups(self, artist_id: str) -> List[Dict[str, Any]]:
        groups: List[Dict[str, Any]] = []
        offset = 0
        while offset < self.MAX_GROUPS:
            data = self._json(f"release-group:browse:{artist_id}:{offset}", "release-group",
                              {"artist": artist_id, "inc": "genres", "fmt": "json",
                               "limit": 100, "offset": offset})
            page = (data or {}).get("release-groups") or []
            groups.extend(page)
            total = int((data or {}).get("release-group-count") or 0)
            offset += 100
            if not page or offset >= total:
                break
        return groups

    def genres_of(self, kind: str, mbid: str) -> List[str]:
        data = self._json(f"{kind}:genres:{mbid}", f"{kind}/{mbid}", {"inc": "genres", "fmt": "json"})
        return pick((data or {}).get("genres") or [])


_EXTRA = re.compile(r"\s*[\(\[][^\)\]]*(edition|remaster|version|deluxe|expanded|anniversary|bonus)"
                    r"[^\)\]]*[\)\]]\s*$", re.I)


def title_key(title: str) -> str:
    """An album title for matching: no "(Deluxe Edition)" and the like at
    the end, case, accents' marks and punctuation aside, "&" as "and"."""
    import unicodedata
    t = title or ""
    while True:
        cut = _EXTRA.sub("", t)
        if cut == t:
            break
        t = cut
    t = unicodedata.normalize("NFKD", t.replace("&", " and "))
    t = "".join(ch for ch in t if not unicodedata.combining(ch))
    return " ".join(re.sub(r"[^\w\s]", " ", t.casefold()).split())


def album_genres(client: _Client, artist: str, album: str) -> List[str]:
    """An album's genres on MusicBrainz ([] when it has none to give)."""
    artist_id = client.artist(artist)
    if not artist_id:
        return []
    groups = client.release_groups(artist_id)
    want = title_key(album)
    if want:
        for group in groups:
            if title_key(str(group.get("title") or "")) == want:
                found = pick(group.get("genres") or [])
                if found:
                    return found
                break
    found = client.genres_of("artist", artist_id)
    if found:
        return found
    # Neither the album nor the artist has any: the artist's other albums'
    # genres together, by their votes.
    votes: Dict[str, int] = {}
    for group in groups:
        for g in group.get("genres") or []:
            name = str(g.get("name") or "").strip()
            if name:
                votes[name] = votes.get(name, 0) + int(g.get("count") or 0)
    return pick([{"name": n, "count": c} for n, c in votes.items()])


def _load_state(path: str) -> Dict[str, float]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return {str(k): float(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _save_state(path: str, state: Dict[str, float]) -> None:
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(state, f)
        os.replace(tmp, path)
    except Exception as e:  # noqa: BLE001
        _log.debug("music genres: couldn't save %s: %s", path, e)


def _albums(con: sqlite3.Connection) -> List[Tuple[str, str, List[int]]]:
    """(artist, album, song ids) for songs read with no genre, newest
    albums first."""
    rows = con.execute(
        "SELECT id, COALESCE(album, '') AS album, "
        "COALESCE(artist_override, album_artist, artist, derived_tag, '') AS a "
        "FROM library_entries WHERE category = 'music' AND genres = '[]' "
        "ORDER BY id DESC").fetchall()
    albums: Dict[Tuple[str, str], Tuple[str, str, List[int]]] = {}
    for r in rows:
        artist = (r[2] or "").strip()
        if not artist:
            continue
        key = (artist.casefold(), (r[1] or "").strip().casefold())
        if key not in albums:
            albums[key] = (artist, (r[1] or "").strip(), [])
        albums[key][2].append(int(r[0]))
    return list(albums.values())


def look_up_some(db_path: str, limit: int, stop: Optional[threading.Event] = None,
                 client: Optional[_Client] = None, state_path: str = _STATE_PATH,
                 now: Optional[float] = None) -> Dict[str, Any]:
    """Ask MusicBrainz about up to `limit` albums with no genre; write what
    it gives. Returns {albums, songs, nothing, left, offline}."""
    now = time.time() if now is None else now
    state = _load_state(state_path)
    client = client or _Client()
    asked = songs = nothing = 0
    offline = False
    con = sqlite3.connect(db_path, timeout=30)
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(library_entries)")}
        if "genres" not in cols:
            return {"albums": 0, "songs": 0, "nothing": 0, "left": 0, "offline": False}
        due = []
        for artist, album, ids in _albums(con):
            key = f"{artist.casefold()}\x1f{album.casefold()}"
            if key in state and now - state[key] < _RETRY_DAYS * 86400:
                continue
            due.append((key, artist, album, ids))
        for key, artist, album, ids in due[:limit]:
            if stop is not None and stop.is_set():
                break
            try:
                found = album_genres(client, artist, album)
            except Offline:
                offline = True
                break
            except Exception as e:  # noqa: BLE001
                _log.debug("music genres: %r / %r failed: %s", artist, album, e)
                continue
            asked += 1
            if not found:
                nothing += 1
                state[key] = now
                continue
            value = json.dumps(found)
            marks = ",".join("?" * len(ids))
            cur = con.execute(
                f"UPDATE library_entries SET genres = ? WHERE genres = '[]' AND id IN ({marks})",
                [value, *ids])
            con.commit()
            songs += cur.rowcount or 0
            state.pop(key, None)
        left = max(0, len(due) - asked)
    finally:
        con.close()
    _save_state(state_path, state)
    return {"albums": asked, "songs": songs, "nothing": nothing, "left": left, "offline": offline}


def _enabled() -> bool:
    try:
        from krevon.station_io import StationIO
        mc = StationIO().load_main_config() or {}
        block = mc.get("music_genre_lookup") if isinstance(mc, dict) else None
        return bool(block.get("enabled", True)) if isinstance(block, dict) else True
    except Exception:  # noqa: BLE001
        return True


class MusicGenreLookupAgent:
    """Looks albums with no genre up on MusicBrainz in the background."""

    STARTUP_DELAY_S = 300.0
    BUSY_WAIT_S = 60.0         # between batches while albums are left
    OFFLINE_WAIT_S = 1800.0    # MusicBrainz didn't answer
    IDLE_WAIT_S = 6 * 3600.0   # all asked (a scan nudges sooner)
    BATCH = 25                 # about two minutes of requests at 1 a second

    def __init__(self):
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = threading.Thread(target=supervised(self._run, "music_genre_lookup_agent", self),
                                        name="music-genre-lookup-agent", daemon=True)

    def start(self) -> None:
        if not self._thread.is_alive():
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def nudge(self) -> None:
        self._wake.set()

    def _run(self) -> None:
        if self._stop.wait(self.STARTUP_DELAY_S):
            return
        from krevon.library_io import LibraryIO
        while not self._stop.is_set():
            self._wake.clear()
            wait = self.IDLE_WAIT_S
            if _enabled():
                try:
                    out = look_up_some(LibraryIO().db_path, self.BATCH, self._stop)
                except Exception as e:  # noqa: BLE001
                    _log.warning("music genres batch failed: %s", e)
                    out = {"albums": 0, "songs": 0, "nothing": 0, "left": 0, "offline": False}
                if out["albums"]:
                    _log.info("music genres: %d album(s) asked on MusicBrainz, %d song(s) given genres, "
                              "%d album(s) with none there, %d left",
                              out["albums"], out["songs"], out["nothing"], out["left"])
                if out["offline"]:
                    _log.info("music genres: MusicBrainz didn't answer; trying again later")
                    wait = self.OFFLINE_WAIT_S
                elif out["left"]:
                    wait = self.BUSY_WAIT_S
            self._wake.wait(wait)


class _Singleton:
    instance: Optional[MusicGenreLookupAgent] = None
    lock = threading.Lock()


def start_singleton() -> MusicGenreLookupAgent:
    with _Singleton.lock:
        if _Singleton.instance is None:
            _Singleton.instance = MusicGenreLookupAgent()
        _Singleton.instance.start()
        return _Singleton.instance


def nudge() -> None:
    """A scan added songs with no genre: ask about them soon."""
    if _Singleton.instance is not None:
        _Singleton.instance.nudge()
