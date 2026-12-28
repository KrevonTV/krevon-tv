"""Lyrics looked up on LRCLIB and saved beside the songs (2026-12-12).

Off unless the owner turns it on (Server > Features, "Lyrics lookup").
On, the server asks LRCLIB (lrclib.net: free, no key, no account) for the
lyrics of songs that have none, or only lines without times, and writes
what it finds as ``Song.lrc`` beside the song: in the music folder, where
a server set up again, or another server reading the same folder, has
them at once. What is sent for a song: its title, artist, album and
length.

What is written, and what is left alone:

  * a song with no lyrics: a ``.lrc`` with timed lines when LRCLIB has
    them, with plain lines when that is all it has;
  * a song whose lyrics have no times (a ``.lrc`` or its tags): a timed
    ``.lrc`` when one is found. A plain ``.lrc`` the owner made goes to the
    folder's .Trash first (same relative path, emptied 30 days later, as
    everything Krevon takes out of a media folder); one Krevon wrote is
    written over;
  * a song with timed lyrics (a ``.lrc`` or its tags): never asked about,
    never touched. Tags are never changed. A ``.lrc`` that is a link is
    never read, replaced or written over.

A file Krevon writes starts with ``[re:Krevon]`` and ``[by:lrclib.net]``
(LRC's own header lines for the tool and the source; players leave them
out), so any server can tell found lyrics from the owner's own.

"Wrong lyrics" (the portal, a song's row): the found file goes to .Trash
and a ``.lrc`` of header lines only stays in its place. It shows nothing
and says, to every server reading the folder, not to ask again; "Look
again" takes it away.

Matching is exact: LRCLIB's ``/api/get`` by title and artist, and the
length must agree within two seconds (LRCLIB matches it that way when it
is sent; it is checked again here), and timed lines must not go on past
the song's end (LRCLIB holds some entries filed under a wrong length). Up
to three asks a song: with its
album, without it ("Deluxe", "Remastered" in the name), and with the
album's artist when the song's own differs. A song whose length is not
known is asked about with its album only.

Pace: one request at a time, two seconds apart (30 a minute; LRCLIB asks
for no more than a few a second, named clients more), with Krevon's own
User-Agent. A 429 or 503 that says how long to wait is waited for once;
any other failure ends the pass and notes nothing. What LRCLIB has
nothing for is noted (runtime/music_lyrics_lookup.json) and asked again
after 90 days, as are songs whose best is still plain; nothing is written
for them. The song now playing is asked about first (the lyrics route
says so when it has no timed lyrics to give).
"""
from __future__ import annotations

import collections
import errno
import json
import logging
import os
import re
import shutil
import sqlite3
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from krevon import music_lyrics
from krevon.agent_supervisor import supervised

_log = logging.getLogger("Krevon.music_lyrics_lookup")

BASE = "https://lrclib.net/api"
PACE_S = 2.0
# How close LRCLIB's length must be to the song's (its own rule).
LENGTH_SLACK_S = 2.0
# Timed lines may start this long after the song's end and still be its own.
RUN_PAST_S = 5.0
# A wait LRCLIB asks for that is short enough to sit out inside a pass.
SHORT_WAIT_S = 30.0
MAX_TEXT_BYTES = music_lyrics.MAX_FILE_BYTES
_STATE_PATH = os.path.join("runtime", "music_lyrics_lookup.json")

MARK = music_lyrics.MARK
SOURCE_LINE = "[by:lrclib.net]"
WRONG_LINE = ("[#:Marked as the wrong lyrics for this song. Krevon will not look them up again "
              "while this file is here.]")

# What a song's last look came to, and after how many days it is looked
# at again (None: never; the file says it).
OWN = "own"                    # timed lyrics of the owner's
FOUND = "found"                # timed lyrics Krevon wrote
PLAIN_OWN = "plain_own"        # the owner's plain lyrics; nothing timed on LRCLIB
PLAIN_FOUND = "plain_found"    # plain lyrics Krevon wrote; nothing timed on LRCLIB
NONE = "none"                  # LRCLIB has nothing for it
INSTRUMENTAL = "instrumental"  # LRCLIB says it has no words
WRONG = "wrong"                # marked wrong: not asked again
_AGAIN_DAYS = {OWN: 365, FOUND: 365, PLAIN_OWN: 90, PLAIN_FOUND: 90, NONE: 90,
               INSTRUMENTAL: 365, WRONG: None}

# Most songs settled from the files alone in one pass (no request made).
_FILE_CHECKS_A_PASS = 400


class Offline(Exception):
    """LRCLIB gave no usable answer; `wait` is how long it asked for."""

    def __init__(self, why: str, wait: Optional[float] = None):
        super().__init__(why)
        self.wait = wait


class Unwritable(Exception):
    """The music folder can't be written to."""


# ---- LRCLIB ---------------------------------------------------------------

def _fetch(params: Dict[str, Any]) -> Tuple[int, Any, Optional[float]]:
    """(status, JSON or None, seconds LRCLIB asked us to wait or None)."""
    import requests
    from krevon import USER_AGENT
    r = requests.get(f"{BASE}/get", params=params, timeout=20,
                     headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    wait = None
    try:
        wait = float(r.headers.get("Retry-After", ""))
    except (TypeError, ValueError):
        pass
    data = None
    if r.status_code == 200:
        try:
            data = r.json()
        except ValueError:
            data = None
    return r.status_code, data, wait


class Client:
    """LRCLIB's exact lookup, one request at a time, PACE_S apart.
    `fetch` is (params) -> (status, JSON, wait); injectable for tests."""

    def __init__(self, fetch: Optional[Callable[[Dict[str, Any]], Tuple[int, Any, Optional[float]]]] = None,
                 sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic):
        self._fetch = fetch or _fetch
        self._sleep = sleep
        self._clock = clock
        self._last: Optional[float] = None
        self._lock = threading.Lock()
        self.requests = 0

    def _ask(self, params: Dict[str, Any]) -> Tuple[int, Any, Optional[float]]:
        with self._lock:
            if self._last is not None:
                gap = self._clock() - self._last
                if gap < PACE_S:
                    self._sleep(PACE_S - gap)
            try:
                return self._fetch(params)
            except Exception as e:  # noqa: BLE001 — no network, a timeout, a bad answer
                raise Offline(str(e)) from None
            finally:
                self._last = self._clock()
                self.requests += 1

    def get(self, title: str, artist: str, album: str = "",
            duration: Optional[float] = None) -> Optional[Dict[str, Any]]:
        """LRCLIB's record for the song, or None when it has none."""
        params: Dict[str, Any] = {"track_name": title, "artist_name": artist}
        if album:
            params["album_name"] = album
        if duration:
            params["duration"] = int(round(duration))
        status, data, wait = self._ask(params)
        if status in (429, 503) and wait is not None and wait <= SHORT_WAIT_S:
            self._sleep(max(wait, 1.0))
            status, data, wait = self._ask(params)
        if status == 404:
            return None
        if status != 200:
            raise Offline(f"LRCLIB answered {status}", wait)
        return data if isinstance(data, dict) else None


def _usable(text: Any) -> str:
    if not isinstance(text, str):
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if not text.strip() or len(text.encode("utf-8", "replace")) > MAX_TEXT_BYTES:
        return ""
    return text


def _record(rec: Optional[Dict[str, Any]], duration: Optional[float]) -> Optional[Dict[str, Any]]:
    """What a record of LRCLIB's gives for a song of this length:
    {"synced": text or "", "plain": text or "", "instrumental": bool},
    or None when it is another recording or holds nothing."""
    if not rec:
        return None
    try:
        theirs = float(rec.get("duration") or 0)
    except (TypeError, ValueError):
        theirs = 0.0
    if duration and theirs and abs(theirs - duration) > LENGTH_SLACK_S:
        return None
    synced = _usable(rec.get("syncedLyrics"))
    if synced:
        parsed = music_lyrics.parse(synced)
        if not parsed or not parsed["synced"]:
            synced = ""
        elif duration and parsed["lines"][-1]["t"] > duration + RUN_PAST_S:
            # LRCLIB holds entries filed under a wrong length (a six-minute
            # song's lines under two minutes; seen 2026-12-12): lines that
            # go on after the song has ended are another recording's.
            return None
    plain = _usable(rec.get("plainLyrics"))
    if plain and not music_lyrics.parse(plain):
        plain = ""
    instrumental = bool(rec.get("instrumental")) and not synced and not plain
    if not synced and not plain and not instrumental:
        return None
    return {"synced": synced, "plain": plain, "instrumental": instrumental}


def find(client: Client, title: str, artist: str, album: str = "", album_artist: str = "",
         duration: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """The best LRCLIB has for a song, in up to three asks: timed lyrics
    end the search, plain ones are kept while the rest is asked."""
    title, artist = (title or "").strip(), (artist or "").strip()
    album, album_artist = (album or "").strip(), (album_artist or "").strip()
    if not title or not (artist or album_artist):
        return None
    asks: List[Tuple[str, str]] = []
    if artist and album:
        asks.append((artist, album))
    if duration:
        # Without a length to hold it to, only the album tells two
        # recordings of a title apart.
        if artist:
            asks.append((artist, ""))
        if album_artist and album_artist.casefold() != artist.casefold() \
                and album_artist.casefold() != "various artists":
            asks.append((album_artist, album))
    best: Optional[Dict[str, Any]] = None
    for who, on in asks[:3]:
        got = _record(client.get(title, who, on, duration), duration)
        if not got:
            continue
        if got["synced"]:
            return got
        if best is None or (got["plain"] and not best["plain"]):
            best = got
    return best


# ---- the files ---------------------------------------------------------------

def have(song: str) -> Dict[str, Any]:
    """What the song has now: {"kind": "synced" | "plain" | None, "where":
    "lrc" | "tags" | None, "krevon": Krevon wrote the file, "wrong": it is
    the marker left by "Wrong lyrics", "sidecar": the .lrc's path or None,
    "link": a link stands where the .lrc would be}."""
    out: Dict[str, Any] = {"kind": None, "where": None, "krevon": False, "wrong": False,
                           "sidecar": None, "link": False}
    stem = os.path.splitext(song)[0]
    out["link"] = any(os.path.islink(stem + ext) for ext in (".lrc", ".LRC", ".Lrc"))
    side = music_lyrics._sidecar(song)
    if side:
        out["sidecar"] = side
        text = music_lyrics._read_text(side) or ""
        out["krevon"] = music_lyrics.made_by_krevon(text)
        got = music_lyrics.parse(text)
        if got:
            out["kind"] = "synced" if got["synced"] else "plain"
            out["where"] = "lrc"
            if got["synced"]:
                return out
        elif out["krevon"]:
            out["wrong"] = True
            return out
    tags = music_lyrics._from_tags(song)
    if tags and (tags["synced"] or out["kind"] is None):
        out["kind"] = "synced" if tags["synced"] else "plain"
        out["where"] = "tags"
    return out


def _tag_value(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("]", ")").replace("[", "(")).strip()


def build(text: str, title: str = "", artist: str = "", album: str = "",
          duration: Optional[float] = None) -> str:
    """The .lrc Krevon writes: LRC's header lines, then LRCLIB's lines."""
    head = []
    if _tag_value(title):
        head.append(f"[ti:{_tag_value(title)}]")
    if _tag_value(artist):
        head.append(f"[ar:{_tag_value(artist)}]")
    if _tag_value(album):
        head.append(f"[al:{_tag_value(album)}]")
    if duration and duration > 0:
        whole = int(round(duration))
        head.append(f"[length:{whole // 60:02d}:{whole % 60:02d}]")
    head += [MARK, SOURCE_LINE, ""]
    return "\n".join(head) + "\n" + text.strip("\n") + "\n"


def _to_trash(path: str) -> str:
    """Move a file to its media folder's .Trash (same relative path)."""
    from krevon.media_path import media_folder_of
    root = os.path.realpath(media_folder_of(path))
    real = os.path.realpath(path)
    try:
        rel = os.path.relpath(real, root)
    except ValueError:
        rel = os.path.basename(real)
    if rel.startswith(".."):
        rel = os.path.basename(real)
    dest = os.path.join(root, ".Trash", rel)
    base, n = dest, 2
    while os.path.exists(dest):
        dest = f"{base} ({n})"
        n += 1
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    try:
        os.rename(path, dest)
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
        shutil.move(path, dest)
    return dest


def _write(song: str, text: str) -> str:
    """Write the song's .lrc (never through or over a link), readable and
    writable by whoever can read and write the song, and its owner's where
    the folder lets this server say so (an NFS share that maps the server
    to an account of its own keeps that account: seen on the first real
    write, 2026-12-12). Returns its path."""
    folder = os.path.dirname(os.path.realpath(song))
    stem = os.path.splitext(os.path.basename(song))[0]
    target = os.path.join(folder, stem + ".lrc")
    if os.path.islink(target):
        raise OSError(errno.ELOOP, "a link stands where the lyrics would be written", target)
    tmp = os.path.join(folder, f".{stem}.lrc.krevon-{os.getpid()}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(tmp, flags, 0o644)
    except FileExistsError:
        os.remove(tmp)                      # a pass that died mid-write
        fd = os.open(tmp, flags, 0o644)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        try:
            st = os.stat(song)
            os.chmod(tmp, (st.st_mode & 0o666) or 0o644)
            if hasattr(os, "chown"):
                os.chown(tmp, st.st_uid, st.st_gid)
        except OSError:
            pass                            # the file is still the song's lyrics
        os.replace(tmp, target)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return target


def save(song: str, text: str, now_has: Dict[str, Any]) -> Dict[str, Any]:
    """Put `text` (a whole .lrc) beside the song. A plain .lrc of the
    owner's goes to .Trash first. {"path", "trashed": path or None}."""
    trashed = None
    try:
        side = now_has.get("sidecar")
        if side and not now_has.get("krevon"):
            trashed = _to_trash(side)
        elif side and os.path.basename(side) != os.path.splitext(os.path.basename(song))[0] + ".lrc":
            os.remove(side)                 # Krevon's own, under another case of ".lrc"
        return {"path": _write(song, text), "trashed": trashed}
    except OSError as e:
        raise Unwritable(_why_unwritable(e)) from None


def _why_unwritable(e: OSError) -> str:
    if e.errno == errno.EROFS:
        return "The music folder is read-only for this server"
    if e.errno in (errno.EACCES, errno.EPERM):
        return "This server isn't allowed to write in the music folder"
    if e.errno == errno.ENOSPC:
        return "The music folder's disk is full"
    return f"Lyrics couldn't be written in the music folder ({e.strerror or e})"


# ---- what was asked, and when -------------------------------------------------

_STATE_LOCK = threading.Lock()


class State:
    """runtime/music_lyrics_lookup.json: each song's last look ({"songs":
    {realpath: [result, when]}}) and a few lines for the Features card
    ({"notes": {...}}). A file of its own, as the genre lookup's: the
    library database is copied to every TV, and these are the server's.

    Changes are kept here and put into the file by commit(), which reads
    the file again first: the background pass and the portal's "Wrong
    lyrics" both write it, and neither loses the other's lines."""

    def __init__(self, path: str = _STATE_PATH):
        self.path = path
        self._set: Dict[str, List[Any]] = {}
        self._forget: set = set()
        self._only: Optional[set] = None
        self._notes: Dict[str, Optional[str]] = {}

    def _load(self) -> Dict[str, Any]:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        songs = data.get("songs")
        notes = data.get("notes")
        return {"songs": songs if isinstance(songs, dict) else {},
                "notes": notes if isinstance(notes, dict) else {}}

    def _merged(self) -> Dict[str, Any]:
        data = self._load()
        songs = data["songs"]
        if self._only is not None:
            songs = {p: v for p, v in songs.items() if p in self._only}
        for p in self._forget:
            songs.pop(p, None)
        songs.update(self._set)
        data["songs"] = songs
        for name, value in self._notes.items():
            if value is None:
                data["notes"].pop(name, None)
            else:
                data["notes"][name] = value
        return data

    @staticmethod
    def _entry(v: Any) -> Optional[Tuple[str, float]]:
        try:
            return str(v[0]), float(v[1])
        except (TypeError, ValueError, IndexError):
            return None

    def all(self) -> Dict[str, Tuple[str, float]]:
        out = {}
        for p, v in self._merged()["songs"].items():
            entry = self._entry(v)
            if entry:
                out[p] = entry
        return out

    def get(self, path: str) -> Optional[Tuple[str, float]]:
        return self._entry(self._merged()["songs"].get(path))

    def set(self, path: str, result: str, now: float) -> None:
        self._forget.discard(path)
        self._set[path] = [result, now]

    def forget(self, path: str) -> None:
        self._set.pop(path, None)
        self._forget.add(path)

    def keep_only(self, paths: Iterable[str]) -> None:
        """Songs no longer in the library are forgotten."""
        self._only = set(paths)

    def note(self, name: str, value: Optional[str]) -> None:
        self._notes[name] = value

    def notes(self) -> Dict[str, str]:
        return {str(n): str(v) for n, v in self._merged()["notes"].items()}

    def commit(self) -> None:
        if not (self._set or self._forget or self._notes or self._only is not None):
            return
        with _STATE_LOCK:
            data = self._merged()
            try:
                os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
                tmp = f"{self.path}.{os.getpid()}.part"
                with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                    json.dump(data, f)
                os.replace(tmp, self.path)
            except OSError as e:
                _log.debug("lyrics lookup: couldn't save %s: %s", self.path, e)
                return
        self._set, self._forget, self._notes, self._only = {}, set(), {}, None

    def close(self) -> None:
        self.commit()


def due(entry: Optional[Tuple[str, float]], now: float) -> bool:
    """Is a song with this last look to be looked at again?"""
    if entry is None:
        return True
    days = _AGAIN_DAYS.get(entry[0], 90)
    return days is not None and now - entry[1] >= days * 86400


# ---- a pass --------------------------------------------------------------------

def _songs(db_path: str) -> List[Dict[str, Any]]:
    """The library's songs, the newest first."""
    con = sqlite3.connect(db_path, timeout=30)
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(library_entries)")}
        pick = lambda name: name if name in cols else "NULL"          # noqa: E731
        rows = con.execute(
            f"SELECT id, realpath, COALESCE({pick('track_title_override')}, track_title, title, ''), "
            f"COALESCE(artist, ''), COALESCE(album, ''), "
            f"COALESCE({pick('artist_override')}, {pick('album_artist')}, ''), duration "
            "FROM library_entries WHERE category = 'music' AND realpath IS NOT NULL ORDER BY id DESC").fetchall()
    finally:
        con.close()
    return [{"id": r[0], "realpath": r[1], "title": r[2], "artist": r[3], "album": r[4],
             "album_artist": r[5], "duration": float(r[6]) if r[6] else None} for r in rows]


def _one(song: Dict[str, Any], client: Client, write: bool) -> Dict[str, Any]:
    """Look at one song, ask when it needs asking, write when there is
    something better to write. {"result", "asked", "wrote": "synced" |
    "plain" | None, "trashed", "had"}. Offline and Unwritable pass through."""
    path = song["realpath"]
    has = have(path)
    out: Dict[str, Any] = {"result": None, "asked": False, "wrote": None, "trashed": None,
                           "had": has["kind"]}
    if has["wrong"]:
        out["result"] = WRONG
        return out
    if has["kind"] == "synced":
        out["result"] = FOUND if has["krevon"] and has["where"] == "lrc" else OWN
        return out
    plain_now = PLAIN_FOUND if has["krevon"] and has["where"] == "lrc" else PLAIN_OWN
    if has["link"] or not os.path.isfile(path):
        # Nothing may be written here (a link where the .lrc goes), or the
        # song is not on the disk just now: look again another time.
        out["result"] = plain_now if has["kind"] else NONE
        return out
    got = find(client, song["title"], song["artist"], song["album"], song["album_artist"],
               song["duration"])
    out["asked"] = True
    if got and got["synced"]:
        text, kind = got["synced"], "synced"
    elif got and got["plain"] and has["kind"] is None:
        text, kind = got["plain"], "plain"
    else:
        if has["kind"]:
            out["result"] = plain_now
        else:
            out["result"] = INSTRUMENTAL if got and got["instrumental"] else NONE
        return out
    out["wrote"] = kind
    out["result"] = FOUND if kind == "synced" else PLAIN_FOUND
    if write:
        saved = save(path, build(text, song["title"], song["artist"], song["album"], song["duration"]), has)
        out["trashed"] = saved["trashed"]
    elif has["sidecar"] and not has["krevon"]:
        out["trashed"] = has["sidecar"]
    return out


def look_up_some(db_path: str, limit: int, stop: Optional[threading.Event] = None,
                 client: Optional[Client] = None, state_path: str = _STATE_PATH,
                 now: Optional[float] = None, first: Iterable[str] = ()) -> Dict[str, Any]:
    """Look at songs that are due, asking LRCLIB about up to `limit` of
    them; the songs in `first` (realpaths) before the rest. Returns
    {asked, synced, plain, replaced, nothing, left, offline, wait,
    unwritable}."""
    now = time.time() if now is None else now
    client = client or Client()
    out: Dict[str, Any] = {"asked": 0, "synced": 0, "plain": 0, "replaced": 0, "nothing": 0, "left": 0,
                           "offline": False, "wait": None, "unwritable": None}
    songs = _songs(db_path)
    state = State(state_path)
    try:
        state.keep_only(s["realpath"] for s in songs)
        state.commit()
        seen = state.all()
        ahead = [p for p in first]
        by_path = {s["realpath"]: s for s in songs}
        order = [by_path[p] for p in ahead if p in by_path]
        order += [s for s in songs if s["realpath"] not in ahead and due(seen.get(s["realpath"]), now)]
        checked = 0
        done = 0
        for song in order:
            if (stop is not None and stop.is_set()) or out["asked"] >= limit or checked >= _FILE_CHECKS_A_PASS:
                break
            try:
                one = _one(song, client, write=True)
            except Offline as e:
                out["offline"], out["wait"] = True, e.wait
                break
            except Unwritable as e:
                out["unwritable"] = str(e)
                break
            except Exception as e:  # noqa: BLE001 — one song never ends the pass
                _log.debug("lyrics lookup: %s: %s", song["realpath"], e)
                one = {"result": NONE, "asked": False, "wrote": None, "trashed": None}
            done += 1
            checked += 0 if one["asked"] else 1
            out["asked"] += 1 if one["asked"] else 0
            if one["wrote"]:
                out[one["wrote"]] += 1
                out["replaced"] += 1 if one["trashed"] else 0
            elif one["asked"]:
                out["nothing"] += 1
            state.set(song["realpath"], one["result"], now)
            if one["asked"] or done % 50 == 0:
                state.commit()    # as it goes: a pass that is stopped loses nothing it asked
        out["left"] = max(0, len(order) - done)
        state.note("unwritable", out["unwritable"])
        if not out["offline"] and not out["unwritable"]:
            state.note("last_pass", str(now))
        state.commit()
    finally:
        state.close()
    return out


def preview(db_path: str, songs: int = 25, where: str = "", client: Optional[Client] = None) -> List[Dict[str, Any]]:
    """A dry run: what a pass would do for up to `songs` songs that need
    asking (those whose path contains `where`, when given), asking LRCLIB
    but writing and noting nothing."""
    client = client or Client()
    report: List[Dict[str, Any]] = []
    for song in _songs(db_path):
        if len(report) >= songs:
            break
        if where and where not in song["realpath"]:
            continue
        try:
            one = _one(song, client, write=False)
        except Offline as e:
            report.append({"song": song["realpath"], "offline": str(e)})
            break
        if not one["asked"]:
            continue
        report.append({"song": song["realpath"], "title": song["title"], "artist": song["artist"],
                       "had": one["had"], "would_write": one["wrote"], "would_trash": one["trashed"],
                       "result": one["result"]})
    return report


# ---- "Wrong lyrics" and "Look again" ------------------------------------------

def mark_wrong(song: str, state_path: str = _STATE_PATH, now: Optional[float] = None) -> Dict[str, Any]:
    """The lyrics Krevon found for this song are the wrong ones: they go to
    .Trash and a marker stays, so they are not looked up again."""
    has = have(song)
    if has["wrong"]:
        return {"ok": True, "already": True}
    if not (has["sidecar"] and has["krevon"]):
        return {"ok": False, "why": "own"}
    try:
        trashed = _to_trash(has["sidecar"])
        _write(song, "\n".join([MARK, WRONG_LINE]) + "\n")
    except OSError as e:
        return {"ok": False, "why": "unwritable", "detail": _why_unwritable(e)}
    state = State(state_path)
    try:
        state.set(song, WRONG, time.time() if now is None else now)
        state.commit()
    finally:
        state.close()
    return {"ok": True, "trashed": trashed}


def look_again(song: str, state_path: str = _STATE_PATH) -> Dict[str, Any]:
    """Take the "wrong lyrics" marker away (it is Krevon's own file, with
    no lyrics in it) and forget what was noted, so the song is asked about
    on the next pass."""
    has = have(song)
    if has["wrong"] and has["sidecar"]:
        try:
            os.remove(has["sidecar"])
        except OSError as e:
            return {"ok": False, "why": "unwritable", "detail": _why_unwritable(e)}
    state = State(state_path)
    try:
        state.forget(song)
        state.commit()
    finally:
        state.close()
    ask_first(song)
    return {"ok": True}


# ---- the switch, the card, the agent -------------------------------------------

def enabled(conf: Optional[Dict[str, Any]] = None) -> bool:
    """The Features switch "lyrics_lookup": off unless turned on."""
    if conf is None:
        try:
            from krevon.station_manager import StationManager
            conf = StationManager().server_conf or {}
        except Exception:  # noqa: BLE001
            conf = {}
    feats = conf.get("features") or {}
    return isinstance(feats, dict) and feats.get("lyrics_lookup") is True


def status(db_path: str, state_path: str = _STATE_PATH, now: Optional[float] = None) -> Dict[str, Any]:
    """For the Features card: how many songs have lyrics of the owner's,
    how many were found (and how many of those timed), how many LRCLIB has
    nothing for, how many were marked wrong, how many are still to ask."""
    now = time.time() if now is None else now
    paths = [s["realpath"] for s in _songs(db_path)]
    out: Dict[str, Any] = {"songs": len(paths), "own": 0, "found": 0, "found_timed": 0, "none": 0,
                           "wrong": 0, "left": 0, "unwritable": None, "last_pass": None}
    if not os.path.exists(state_path):
        out["left"] = len(paths)
        return out
    state = State(state_path)
    try:
        seen = state.all()
        notes = state.notes()
    finally:
        state.close()
    for p in paths:
        entry = seen.get(p)
        if entry is None:
            out["left"] += 1
            continue
        result = entry[0]
        if result in (OWN, PLAIN_OWN):
            out["own"] += 1
        elif result in (FOUND, PLAIN_FOUND):
            out["found"] += 1
            out["found_timed"] += 1 if result == FOUND else 0
        elif result == WRONG:
            out["wrong"] += 1
        else:
            out["none"] += 1
    out["unwritable"] = notes.get("unwritable")
    try:
        out["last_pass"] = float(notes["last_pass"]) if "last_pass" in notes else None
    except ValueError:
        pass
    return out


def wanted(song: str, state_path: str = _STATE_PATH, now: Optional[float] = None) -> bool:
    """Is this song due a look (never asked, or long enough ago)? Read
    from what was noted; the files are not touched."""
    if not os.path.exists(state_path):
        return True
    state = State(state_path)
    try:
        return due(state.get(song), time.time() if now is None else now)
    finally:
        state.close()


class MusicLyricsLookupAgent:
    """Asks LRCLIB about the library's songs in the background."""

    STARTUP_DELAY_S = 300.0
    BUSY_WAIT_S = 5.0          # between batches while songs are left
    OFFLINE_WAIT_S = 1800.0    # LRCLIB didn't answer
    IDLE_WAIT_S = 6 * 3600.0   # all looked at (a scan, a song played, the switch nudge sooner)
    BATCH = 15                 # asks a batch: up to a minute and a half at one every two seconds

    def __init__(self):
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._first: "collections.deque[str]" = collections.deque(maxlen=50)
        self._thread = threading.Thread(target=supervised(self._run, "music_lyrics_lookup_agent", self),
                                        name="music-lyrics-lookup-agent", daemon=True)

    def start(self) -> None:
        if not self._thread.is_alive():
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def nudge(self) -> None:
        self._wake.set()

    def ask_first(self, song: str) -> None:
        if song not in self._first:
            self._first.append(song)
        self._wake.set()

    def _run(self) -> None:
        # A song played or the switch turned on ends the wait after a start.
        self._wake.wait(self.STARTUP_DELAY_S)
        if self._stop.is_set():
            return
        from krevon.library_io import LibraryIO
        client = Client()
        while not self._stop.is_set():
            self._wake.clear()
            wait = self.IDLE_WAIT_S
            if enabled():
                first = list(self._first)
                self._first.clear()
                try:
                    out = look_up_some(LibraryIO().db_path, self.BATCH, self._stop, client=client, first=first)
                except Exception as e:  # noqa: BLE001
                    _log.warning("lyrics lookup batch failed: %s", e)
                    out = {"asked": 0, "synced": 0, "plain": 0, "replaced": 0, "nothing": 0, "left": 0,
                           "offline": False, "wait": None, "unwritable": None}
                if out["asked"]:
                    _log.info("lyrics lookup: %d song(s) asked on LRCLIB, %d given timed lyrics, %d plain, "
                              "%d with nothing there, %d left",
                              out["asked"], out["synced"], out["plain"], out["nothing"], out["left"])
                if out["unwritable"]:
                    _log.info("lyrics lookup: %s; trying again later", out["unwritable"])
                elif out["offline"]:
                    _log.info("lyrics lookup: LRCLIB didn't answer; trying again later")
                    wait = max(self.OFFLINE_WAIT_S, out["wait"] or 0.0)
                elif out["left"] or self._first:
                    wait = self.BUSY_WAIT_S
            else:
                self._first.clear()
            self._wake.wait(wait)


class _Singleton:
    instance: Optional[MusicLyricsLookupAgent] = None
    lock = threading.Lock()


def start_singleton() -> MusicLyricsLookupAgent:
    with _Singleton.lock:
        if _Singleton.instance is None:
            _Singleton.instance = MusicLyricsLookupAgent()
        _Singleton.instance.start()
        return _Singleton.instance


def nudge() -> None:
    """A scan added songs, or the switch was turned on: look soon."""
    if _Singleton.instance is not None:
        _Singleton.instance.nudge()


def ask_first(song: str) -> bool:
    """This song (its realpath) is playing: ask about it before the rest.
    False when nothing is running to ask."""
    if _Singleton.instance is None:
        return False
    _Singleton.instance.ask_first(song)
    return True
