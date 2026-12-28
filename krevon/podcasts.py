"""Podcasts (schema 17, 2026-12-17).

A person follows a show; the server reads the show's feed, keeps its list
of episodes, and remembers where each person is in each episode. Shows are
found in Apple's podcast directory (no key or account: search by name, and
the charts by category for suggestions) or by pasting a feed's address.

What is kept (the library's database, so every screen has it):

  podcast_shows      a show, once however many people follow it: its
                     feed's address, name, author, words, picture, and
                     Apple's id and categories when it was found there
  podcast_episodes   its episodes as the feed lists them: the feed's own
                     id for each (guid), title, words, when it came out,
                     how long, and where its audio is
  podcast_follows    who follows which show
  podcast_places     where a person is in an episode, and whether they
                     have finished it

The server is the one that talks to the outside: Apple's directory gets
the words searched for and nothing about who asked, and a feed's host gets
a request from the server like any podcast app's. A feed's address is
checked before it is fetched (http or https, to a public address, at each
redirect) so a pasted address can't be used to reach into the home network,
and a feed is read with a size limit and without expanding XML entities.
"""
from __future__ import annotations

import datetime
import email.utils
import html
import ipaddress
import json
import logging
import os
import re
import socket
import sqlite3
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Tuple

_log = logging.getLogger("Krevon.podcasts")

APPLE_SEARCH = "https://itunes.apple.com/search"
APPLE_LOOKUP = "https://itunes.apple.com/lookup"
MAX_FEED_BYTES = 20 * 1024 * 1024
MAX_REDIRECTS = 5
TIMEOUT = 20
MAX_EPISODES = 500          # of a feed, the newest: some feeds list thousands
MAX_WORDS = 2000            # of a description
# A feed is asked for again no sooner than this (a show's page opened
# twice, the agent's round).
REFRESH_AFTER = 30 * 60
# An episode with this little left is finished.
FINISHED_WITHIN = 45.0

_ITUNES = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"
_CONTENT = "{http://purl.org/rss/1.0/modules/content/}"
_TAG = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"[ \t\r\f\v]+")


class Problem(ValueError):
    """Something a person can be told ("That address isn't a podcast feed")."""


# ---------------------------------------------------------------------------
# Fetching from outside
# ---------------------------------------------------------------------------

def public_url(url: str) -> str:
    """The address, if the server may fetch it: http or https, to a host
    whose every address is public. Problem otherwise."""
    text = (url or "").strip()
    if text.lower().startswith("feed://"):
        text = "https://" + text[7:]
    parsed = urllib.parse.urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise Problem("That isn't a web address.")
    try:
        infos = socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
    except (socket.gaierror, UnicodeError) as e:
        raise Problem("That address couldn't be found.") from e
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
                or ip.is_multicast or ip.is_unspecified):
            raise Problem("That address isn't on the internet.")
    return text


def _user_agent() -> str:
    from krevon import USER_AGENT
    return USER_AGENT


def fetch(url: str, *, etag: str = "", modified: str = "", limit: int = MAX_FEED_BYTES
          ) -> Tuple[int, bytes, Dict[str, str], str]:
    """GET a public address: (status, body, headers, the address it ended
    at). Each redirect is checked like the first address; a body past
    `limit` is a Problem. 304 comes back with an empty body."""
    import requests
    headers = {"User-Agent": _user_agent(), "Accept": "application/rss+xml, application/xml, text/xml, */*"}
    if etag:
        headers["If-None-Match"] = etag
    if modified:
        headers["If-Modified-Since"] = modified
    at = public_url(url)
    for _ in range(MAX_REDIRECTS + 1):
        try:
            r = requests.get(at, headers=headers, timeout=TIMEOUT, stream=True, allow_redirects=False)
        except requests.RequestException as e:
            raise Problem("That address didn't answer.") from e
        try:
            if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("Location"):
                at = public_url(urllib.parse.urljoin(at, r.headers["Location"]))
                continue
            if r.status_code == 304:
                return 304, b"", dict(r.headers), at
            body = b""
            for chunk in r.iter_content(64 * 1024):
                body += chunk
                if len(body) > limit:
                    raise Problem("That feed is too big to read.")
            return r.status_code, body, dict(r.headers), at
        finally:
            r.close()
    raise Problem("That address sends the server round in circles.")


# ---------------------------------------------------------------------------
# Reading a feed
# ---------------------------------------------------------------------------

def plain(text: Optional[str], limit: int = MAX_WORDS) -> str:
    """A feed's words as plain text: tags out, entities read, blank lines
    kept as paragraph breaks, cut to `limit`."""
    text = text or ""
    text = re.sub(r"(?i)<\s*(br|/p|/div|/li)\s*/?>", "\n", text)
    text = html.unescape(_TAG.sub("", text))
    lines = [_SPACE.sub(" ", line).strip() for line in text.split("\n")]
    out: List[str] = []
    for line in lines:
        if line or (out and out[-1]):
            out.append(line)
    text = "\n".join(out).strip()
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


def seconds(text: Optional[str]) -> Optional[float]:
    """An episode's length as feeds say it: "3723", "62:03" or "1:02:03"."""
    text = (text or "").strip()
    if not text:
        return None
    try:
        parts = [float(p) for p in text.split(":")]
    except ValueError:
        return None
    if not 1 <= len(parts) <= 3 or any(p < 0 for p in parts):
        return None
    total = 0.0
    for p in parts:
        total = total * 60 + p
    return total if total > 0 else None


def when(text: Optional[str]) -> Optional[str]:
    """A feed's date (RFC 822, or ISO) as UTC, "2026-12-17 14:00:00"."""
    text = (text or "").strip()
    if not text:
        return None
    try:
        d = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        try:
            d = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    if d.tzinfo is not None:
        d = d.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    return d.isoformat(sep=" ", timespec="seconds")


def _text(node, *names: str) -> str:
    for name in names:
        found = node.find(name)
        if found is not None and (found.text or "").strip():
            return found.text.strip()
    return ""


def parse_feed(data: bytes) -> Dict[str, Any]:
    """{"show": {title, author, description, image_url}, "episodes":
    [{guid, title, description, published_at, duration, audio_url,
    audio_type, size}]}, the newest first, at most MAX_EPISODES. Problem
    when it is not a podcast's feed."""
    # No entity is expanded: a feed that declares its own is refused (the
    # way a small file is made to fill the memory).
    if not isinstance(data, (bytes, bytearray)) or b"<!ENTITY" in bytes(data[:1_000_000]).upper():
        raise Problem("That feed can't be read.")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        raise Problem("That address isn't a podcast feed.") from e
    channel = root.find("channel")
    if channel is None:
        raise Problem("That address isn't a podcast feed.")
    image = ""
    node = channel.find(_ITUNES + "image")
    if node is not None and node.get("href"):
        image = node.get("href").strip()
    if not image:
        image = _text(channel, "image/url")
    show = {
        "title": plain(_text(channel, "title"), 200),
        "author": plain(_text(channel, _ITUNES + "author", "managingEditor"), 200),
        "description": plain(_text(channel, "description", _ITUNES + "summary")),
        "image_url": image if image.lower().startswith(("http://", "https://")) else "",
    }
    episodes: List[Dict[str, Any]] = []
    seen = set()
    for item in channel.findall("item"):
        audio = None
        for enc in item.findall("enclosure"):
            url = (enc.get("url") or "").strip()
            kind = (enc.get("type") or "").strip().lower()
            if url.lower().startswith(("http://", "https://")) and (kind.startswith("audio/") or not kind
                                                                     or kind == "application/octet-stream"):
                audio = (url, kind, enc.get("length"))
                break
        if audio is None:
            continue                         # a video episode, or one with nothing to play
        guid = _text(item, "guid") or audio[0]
        if guid in seen:
            continue
        seen.add(guid)
        try:
            size = int(audio[2]) if audio[2] and int(audio[2]) > 0 else None
        except (TypeError, ValueError):
            size = None
        episodes.append({
            "guid": guid[:500],
            "title": plain(_text(item, "title", _ITUNES + "title"), 300) or "Untitled",
            "description": plain(_text(item, "description", _CONTENT + "encoded", _ITUNES + "summary")),
            "published_at": when(_text(item, "pubDate")),
            "duration": seconds(_text(item, _ITUNES + "duration")),
            "audio_url": audio[0],
            "audio_type": audio[1],
            "size": size,
        })
    if not show["title"] or not episodes:
        raise Problem("That address isn't a podcast feed.")
    episodes.sort(key=lambda e: e["published_at"] or "", reverse=True)
    return {"show": show, "episodes": episodes[:MAX_EPISODES]}


# ---------------------------------------------------------------------------
# Apple's directory
# ---------------------------------------------------------------------------

_kept: Dict[str, Tuple[float, Any]] = {}
_kept_lock = threading.Lock()
_KEEP_FOR = 15 * 60


def _directory(url: str, params: Optional[Dict[str, Any]] = None) -> Any:
    """A JSON answer of Apple's directory, kept for a quarter of an hour."""
    import requests
    key = url + "?" + urllib.parse.urlencode(sorted((params or {}).items()))
    now = time.monotonic()
    with _kept_lock:
        have = _kept.get(key)
        if have and now - have[0] < _KEEP_FOR:
            return have[1]
    try:
        r = requests.get(url, params=params or {}, timeout=TIMEOUT, headers={"User-Agent": _user_agent()})
        r.raise_for_status()
        data = r.json()
    except (requests.RequestException, ValueError) as e:
        raise Problem("The podcast directory didn't answer.") from e
    with _kept_lock:
        _kept[key] = (now, data)
        if len(_kept) > 200:
            for old in sorted(_kept, key=lambda k: _kept[k][0])[:100]:
                _kept.pop(old, None)
    return data


def _found(r: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """One of the directory's shows as Krevon lists it (None: no feed)."""
    feed = (r.get("feedUrl") or "").strip()
    if not feed.lower().startswith(("http://", "https://")):
        return None
    return {
        "apple_id": str(r.get("collectionId") or r.get("trackId") or ""),
        "title": str(r.get("collectionName") or r.get("trackName") or "").strip(),
        "author": str(r.get("artistName") or "").strip(),
        "feed_url": feed,
        "image_url": str(r.get("artworkUrl600") or r.get("artworkUrl100") or ""),
        "category": str(r.get("primaryGenreName") or ""),
        "genres": [str(g) for g in (r.get("genreIds") or []) if str(g) != "26"],   # 26 is "Podcasts" itself
        "episodes": r.get("trackCount"),
    }


def search(term: str, country: str = "us", limit: int = 25) -> List[Dict[str, Any]]:
    """Shows of that name in Apple's directory."""
    term = " ".join((term or "").split())[:100]
    if not term:
        return []
    data = _directory(APPLE_SEARCH, {"media": "podcast", "term": term, "country": country,
                                     "limit": max(1, min(50, int(limit)))})
    return [f for f in (_found(r) for r in (data or {}).get("results") or []) if f and f["title"]]


def chart(genre: Optional[str] = None, country: str = "us", limit: int = 25) -> List[Dict[str, Any]]:
    """The shows most listened to now (in one category, by Apple's id for
    it), as the directory's own lookup describes them."""
    limit = max(1, min(50, int(limit)))
    part = f"/genre={int(genre)}" if genre and str(genre).isdigit() else ""
    data = _directory(f"https://itunes.apple.com/{country}/rss/toppodcasts/limit={limit}{part}/json")
    ids = []
    for entry in ((data or {}).get("feed") or {}).get("entry") or []:
        try:
            ids.append(str(entry["id"]["attributes"]["im:id"]))
        except (KeyError, TypeError):
            continue
    if not ids:
        return []
    looked = _directory(APPLE_LOOKUP, {"id": ",".join(ids), "entity": "podcast", "country": country})
    by_id = {}
    for r in (looked or {}).get("results") or []:
        f = _found(r)
        if f:
            by_id[f["apple_id"]] = f
    return [by_id[i] for i in ids if i in by_id]


# ---------------------------------------------------------------------------
# What is kept
# ---------------------------------------------------------------------------

def _connect(db_path: str) -> sqlite3.Connection:
    from krevon.db_util import connect_db
    cx = connect_db(db_path)
    cx.row_factory = sqlite3.Row
    return cx


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None).isoformat(sep=" ", timespec="seconds")


def _show_row(r: sqlite3.Row) -> Dict[str, Any]:
    try:
        genres = json.loads(r["genres"] or "[]")
    except ValueError:
        genres = []
    return {"id": r["id"], "title": r["title"], "author": r["author"], "description": r["description"],
            "image_url": r["image_url"], "feed_url": r["feed_url"], "apple_id": r["apple_id"],
            "genres": genres, "checked_at": r["checked_at"], "problem": r["problem"] or ""}


def _take(cx: sqlite3.Connection, show_id: int, parsed: Dict[str, Any]) -> int:
    """The feed's episodes into the show: new ones added, known ones kept
    up to date (a title or an audio address changed). How many are new."""
    new = 0
    for e in parsed["episodes"]:
        was = cx.execute("SELECT id FROM podcast_episodes WHERE show_id = ? AND guid = ?",
                         (show_id, e["guid"])).fetchone()
        if was is None:
            cx.execute("INSERT INTO podcast_episodes (show_id, guid, title, description, published_at, duration, "
                       "audio_url, audio_type, size) VALUES (?,?,?,?,?,?,?,?,?)",
                       (show_id, e["guid"], e["title"], e["description"], e["published_at"], e["duration"],
                        e["audio_url"], e["audio_type"], e["size"]))
            new += 1
        else:
            cx.execute("UPDATE podcast_episodes SET title = ?, description = ?, published_at = ?, "
                       "duration = COALESCE(?, duration), audio_url = ?, audio_type = ?, size = COALESCE(?, size) "
                       "WHERE id = ?",
                       (e["title"], e["description"], e["published_at"], e["duration"], e["audio_url"],
                        e["audio_type"], e["size"], was["id"]))
    return new


def refresh(db_path: str, show_id: int, force: bool = False) -> Dict[str, Any]:
    """Read the show's feed again: {"new": how many episodes, "checked":
    whether it was asked}. A feed asked within REFRESH_AFTER is left unless
    forced; one that fails keeps what it had and says why (problem)."""
    with _connect(db_path) as cx:
        show = cx.execute("SELECT * FROM podcast_shows WHERE id = ?", (int(show_id),)).fetchone()
    if show is None:
        raise Problem("No such show.")
    if not force and show["checked_at"]:
        try:
            age = (datetime.datetime.fromisoformat(_now()) - datetime.datetime.fromisoformat(show["checked_at"])).total_seconds()
            if age < REFRESH_AFTER:
                return {"new": 0, "checked": False}
        except ValueError:
            pass
    problem, parsed, etag, modified = "", None, show["etag"], show["modified"]
    try:
        status, body, headers, _ = fetch(show["feed_url"], etag=show["etag"], modified=show["modified"])
        if status == 200:
            parsed = parse_feed(body)
            lower = {k.lower(): v for k, v in headers.items()}
            etag, modified = lower.get("etag", ""), lower.get("last-modified", "")
        elif status != 304:
            problem = f"The feed answered {status}."
    except Problem as e:
        problem = str(e)
    new = 0
    with _connect(db_path) as cx:
        if parsed is not None:
            new = _take(cx, show["id"], parsed)
            s = parsed["show"]
            cx.execute("UPDATE podcast_shows SET title = ?, author = CASE WHEN ? != '' THEN ? ELSE author END, "
                       "description = ?, image_url = CASE WHEN ? != '' THEN ? ELSE image_url END WHERE id = ?",
                       (s["title"], s["author"], s["author"], s["description"], s["image_url"], s["image_url"], show["id"]))
        cx.execute("UPDATE podcast_shows SET checked_at = ?, problem = ?, etag = ?, modified = ? WHERE id = ?",
                   (_now(), problem, etag, modified, show["id"]))
        cx.commit()
    return {"new": new, "checked": True, "problem": problem}


def follow(db_path: str, user_id: str, feed_url: str, found: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The person follows the show at this feed address; a show nobody
    followed before is read now (Problem when it is no podcast's feed).
    `found`: what the directory said of it (its Apple id, picture and
    categories). Returns the show."""
    if not user_id:
        raise Problem("Sign in to follow a show.")
    feed_url = public_url(feed_url)
    with _connect(db_path) as cx:
        show = cx.execute("SELECT * FROM podcast_shows WHERE feed_url = ?", (feed_url,)).fetchone()
    if show is None:
        status, body, headers, ended_at = fetch(feed_url)
        if status != 200:
            raise Problem("That address isn't a podcast feed.")
        parsed = parse_feed(body)
        s, f = parsed["show"], (found or {})
        lower = {k.lower(): v for k, v in headers.items()}
        with _connect(db_path) as cx:
            # Two people following the same new show at once: the first one in made it.
            cx.execute("INSERT OR IGNORE INTO podcast_shows (feed_url, title, author, description, image_url, "
                       "apple_id, genres, etag, modified, checked_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (feed_url, s["title"], s["author"] or str(f.get("author") or ""), s["description"],
                        s["image_url"] or str(f.get("image_url") or ""), str(f.get("apple_id") or ""),
                        json.dumps([str(g) for g in (f.get("genres") or [])][:8]),
                        lower.get("etag", ""), lower.get("last-modified", ""), _now()))
            show = cx.execute("SELECT * FROM podcast_shows WHERE feed_url = ?", (feed_url,)).fetchone()
            _take(cx, show["id"], parsed)
            cx.commit()
    with _connect(db_path) as cx:
        cx.execute("INSERT OR IGNORE INTO podcast_follows (user_id, show_id) VALUES (?, ?)", (user_id, show["id"]))
        cx.commit()
        show = cx.execute("SELECT * FROM podcast_shows WHERE id = ?", (show["id"],)).fetchone()
    return _show_row(show)


def unfollow(db_path: str, user_id: str, show_id: int) -> bool:
    """No longer followed. A show nobody follows any more goes, with its
    episodes and everyone's places in them (nothing is left behind)."""
    with _connect(db_path) as cx:
        n = cx.execute("DELETE FROM podcast_follows WHERE user_id = ? AND show_id = ?",
                       (user_id, int(show_id))).rowcount
        left = cx.execute("SELECT COUNT(*) FROM podcast_follows WHERE show_id = ?", (int(show_id),)).fetchone()[0]
        if not left:
            cx.execute("DELETE FROM podcast_places WHERE episode_id IN "
                       "(SELECT id FROM podcast_episodes WHERE show_id = ?)", (int(show_id),))
            cx.execute("DELETE FROM podcast_episodes WHERE show_id = ?", (int(show_id),))
            cx.execute("DELETE FROM podcast_shows WHERE id = ?", (int(show_id),))
        cx.commit()
    if not left:
        forget_art(int(show_id))
    return n > 0


def _episode_row(r: sqlite3.Row) -> Dict[str, Any]:
    position = float(r["position"] or 0)
    return {"id": r["id"], "show_id": r["show_id"], "title": r["title"], "description": r["description"],
            "published_at": r["published_at"], "duration": r["duration"], "size": r["size"],
            "position": position, "played": bool(r["played"]),
            "started": position > 0 and not r["played"]}


_EPISODES = ("SELECT e.*, COALESCE(p.position, 0) AS position, COALESCE(p.played, 0) AS played, p.updated_at AS heard_at "
             "FROM podcast_episodes e LEFT JOIN podcast_places p ON p.episode_id = e.id AND p.user_id = ? ")


def shows(db_path: str, user_id: str) -> List[Dict[str, Any]]:
    """The shows a person follows, the one with the newest episode first,
    each with how many of its episodes they have not finished."""
    with _connect(db_path) as cx:
        rows = cx.execute(
            "SELECT s.*, (SELECT MAX(published_at) FROM podcast_episodes WHERE show_id = s.id) AS newest, "
            "(SELECT COUNT(*) FROM podcast_episodes e WHERE e.show_id = s.id AND NOT EXISTS "
            " (SELECT 1 FROM podcast_places p WHERE p.episode_id = e.id AND p.user_id = f.user_id AND p.played = 1)) AS unplayed, "
            "(SELECT COUNT(*) FROM podcast_episodes WHERE show_id = s.id) AS episodes "
            "FROM podcast_follows f JOIN podcast_shows s ON s.id = f.show_id WHERE f.user_id = ? "
            "ORDER BY newest DESC, s.title", (user_id,)).fetchall()
    return [dict(_show_row(r), newest=r["newest"], unplayed=r["unplayed"], episodes=r["episodes"]) for r in rows]


def show(db_path: str, user_id: str, show_id: int, limit: int = 100, offset: int = 0) -> Optional[Dict[str, Any]]:
    """A show and its episodes, the newest first, with this person's place
    in each; whether they follow it."""
    with _connect(db_path) as cx:
        s = cx.execute("SELECT * FROM podcast_shows WHERE id = ?", (int(show_id),)).fetchone()
        if s is None:
            return None
        rows = cx.execute(_EPISODES + "WHERE e.show_id = ? ORDER BY e.published_at DESC, e.id DESC LIMIT ? OFFSET ?",
                          (user_id, s["id"], max(1, min(500, int(limit))), max(0, int(offset)))).fetchall()
        total = cx.execute("SELECT COUNT(*) FROM podcast_episodes WHERE show_id = ?", (s["id"],)).fetchone()[0]
        following = cx.execute("SELECT 1 FROM podcast_follows WHERE user_id = ? AND show_id = ?",
                               (user_id, s["id"])).fetchone() is not None
    return dict(_show_row(s), following=following, total=total, episodes=[_episode_row(r) for r in rows])


def newest(db_path: str, user_id: str, limit: int = 30) -> Dict[str, List[Dict[str, Any]]]:
    """For a person's Podcasts page: the episodes they are part way
    through (the last heard first), and the newest unfinished episodes of
    the shows they follow."""
    limit = max(1, min(100, int(limit)))
    with _connect(db_path) as cx:
        going = cx.execute(
            _EPISODES + "JOIN podcast_shows s ON s.id = e.show_id "
            "WHERE p.position > 0 AND p.played = 0 ORDER BY p.updated_at DESC LIMIT ?", (user_id, limit)).fetchall()
        fresh = cx.execute(
            _EPISODES + "JOIN podcast_follows f ON f.show_id = e.show_id AND f.user_id = ? "
            "WHERE COALESCE(p.played, 0) = 0 AND COALESCE(p.position, 0) = 0 "
            "ORDER BY e.published_at DESC, e.id DESC LIMIT ?", (user_id, user_id, limit)).fetchall()
        names = {r["id"]: (r["title"], r["image_url"]) for r in cx.execute("SELECT id, title, image_url FROM podcast_shows")}

    def named(r):
        title, image = names.get(r["show_id"], ("", ""))
        return dict(_episode_row(r), show_title=title, image_url=image)

    return {"continue": [named(r) for r in going], "new": [named(r) for r in fresh]}


def episode(db_path: str, episode_id: int) -> Optional[Dict[str, Any]]:
    """An episode as kept (with where its audio is, for the server)."""
    with _connect(db_path) as cx:
        r = cx.execute("SELECT * FROM podcast_episodes WHERE id = ?", (int(episode_id),)).fetchone()
    return dict(r) if r is not None else None


def set_place(db_path: str, user_id: str, episode_id: int, position: float,
              played: Optional[bool] = None) -> Dict[str, Any]:
    """Where a person is in an episode. Within FINISHED_WITHIN of its end
    it is finished; `played` says so outright (true: finished, false: not
    heard, the place put back to the start)."""
    if not user_id:
        raise Problem("Sign in to keep your place.")
    e = episode(db_path, episode_id)
    if e is None:
        raise Problem("No such episode.")
    position = max(0.0, float(position or 0))
    length = float(e["duration"] or 0)
    if played is None:
        done = bool(length and position >= max(length - FINISHED_WITHIN, length * 0.97))
    else:
        done = bool(played)
        if not played:
            position = 0.0
    with _connect(db_path) as cx:
        if not done and position == 0 and played is False:
            cx.execute("DELETE FROM podcast_places WHERE user_id = ? AND episode_id = ?", (user_id, int(episode_id)))
        else:
            cx.execute("INSERT INTO podcast_places (user_id, episode_id, position, played, updated_at) VALUES (?,?,?,?,?) "
                       "ON CONFLICT(user_id, episode_id) DO UPDATE SET position = excluded.position, "
                       "played = excluded.played, updated_at = excluded.updated_at",
                       (user_id, int(episode_id), 0.0 if done else position, 1 if done else 0, _now()))
        cx.commit()
    return {"ok": True, "position": 0.0 if done else position, "played": done}


def suggestions(db_path: str, user_id: str, country: str = "us", limit: int = 24) -> List[Dict[str, Any]]:
    """Shows a person might follow: what is most listened to now in the
    categories of the shows they follow (their most followed categories
    first), then overall; never one they follow already."""
    mine = shows(db_path, user_id)
    have_feeds = {s["feed_url"] for s in mine}
    have_ids = {s["apple_id"] for s in mine if s["apple_id"]}
    counts: Dict[str, int] = {}
    for s in mine:
        for g in s["genres"][:3]:
            counts[g] = counts.get(g, 0) + 1
    wanted = [g for g, _ in sorted(counts.items(), key=lambda p: (-p[1], p[0]))][:3] + [None]
    out: List[Dict[str, Any]] = []
    seen = set()
    for genre in wanted:
        try:
            found = chart(genre, country=country, limit=25)
        except Problem as e:
            _log.info("podcast suggestions: %s", e)
            continue
        took = 0
        for f in found:
            if f["feed_url"] in have_feeds or f["apple_id"] in have_ids or f["apple_id"] in seen:
                continue
            seen.add(f["apple_id"])
            out.append(f)
            took += 1
            if took >= max(4, limit // len(wanted)) and genre is not None:
                break
        if len(out) >= limit:
            break
    return out[:limit]


# ---------------------------------------------------------------------------
# An episode's audio, handed on
# ---------------------------------------------------------------------------
#
# Krevon's pages and apps load nothing from other sites, so an episode is
# played through the server: it asks the episode's host (the part of the
# file the player wants) and hands the bytes on. The host sees the server,
# like any podcast app, and not the phone or TV. An episode's address often
# goes through two or three counting services before the file: each hop is
# checked like a feed's.

MAX_AUDIO_REDIRECTS = 8
_RANGE = re.compile(r"bytes=\d*-\d*")


def open_audio(url: str, byte_range: Optional[str] = None):
    """The open answer of the episode's host (a requests response, still
    streaming: the caller reads it and closes it). `byte_range`: the
    player's Range header, passed on when it is a plain one."""
    import requests
    headers = {"User-Agent": _user_agent()}
    if byte_range and _RANGE.fullmatch(byte_range.strip()):
        headers["Range"] = byte_range.strip()
    at = public_url(url)
    for _ in range(MAX_AUDIO_REDIRECTS + 1):
        try:
            r = requests.get(at, headers=headers, timeout=TIMEOUT, stream=True, allow_redirects=False)
        except requests.RequestException as e:
            raise Problem("The episode's host didn't answer.") from e
        if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("Location"):
            where = r.headers["Location"]
            r.close()
            at = public_url(urllib.parse.urljoin(at, where))
            continue
        return r
    raise Problem("The episode's address sends the server round in circles.")


# ---------------------------------------------------------------------------
# New episodes, looked for in the background
# ---------------------------------------------------------------------------

def refresh_all(db_path: str, limit: int = 200) -> Dict[str, int]:
    """Every followed show's feed read again (the ones not asked for
    longest first; a feed asked within REFRESH_AFTER is left)."""
    with _connect(db_path) as cx:
        ids = [r[0] for r in cx.execute(
            "SELECT s.id FROM podcast_shows s WHERE EXISTS (SELECT 1 FROM podcast_follows f WHERE f.show_id = s.id) "
            "ORDER BY COALESCE(s.checked_at, '') LIMIT ?", (int(limit),))]
    asked = new = 0
    for show_id in ids:
        try:
            got = refresh(db_path, show_id)
        except Problem:
            continue
        if got.get("checked"):
            asked += 1
            new += int(got.get("new") or 0)
    return {"shows": len(ids), "asked": asked, "new": new}


class PodcastAgent:
    """Looks for new episodes of the shows people follow, every half hour.
    With nobody following anything it asks nothing."""

    STARTUP_DELAY_S = 120.0
    EVERY_S = float(REFRESH_AFTER)

    def __init__(self):
        from krevon.agent_supervisor import supervised
        self._stop = threading.Event()
        self._thread = threading.Thread(target=supervised(self._run, "podcast_agent", self),
                                        name="podcast-agent", daemon=True)

    def start(self) -> None:
        if not self._thread.is_alive():
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        if self._stop.wait(self.STARTUP_DELAY_S):
            return
        while not self._stop.is_set():
            try:
                from krevon.library_io import LibraryIO
                got = refresh_all(LibraryIO().db_path)
                if got["new"]:
                    _log.info("podcasts: %d new episode(s) across %d show(s)", got["new"], got["shows"])
            except Exception as e:  # noqa: BLE001
                _log.info("podcasts: looking for new episodes failed (non-fatal): %s", e)
            if self._stop.wait(self.EVERY_S):
                return


class _Singleton:
    instance: Optional[PodcastAgent] = None
    lock = threading.Lock()


def start_singleton() -> PodcastAgent:
    with _Singleton.lock:
        if _Singleton.instance is None:
            _Singleton.instance = PodcastAgent()
        _Singleton.instance.start()
        return _Singleton.instance


# ---------------------------------------------------------------------------
# Pictures, handed on
# ---------------------------------------------------------------------------
#
# A show's picture is on its publisher's host and the directory's are on
# Apple's. The screens load nothing from other sites, so the server fetches
# a picture once, keeps it (runtime/podcast_art/) and hands it on. A
# followed show's picture is kept while the show is; the directory's (the
# shows in a search or among the suggestions) for a week, a few hundred at
# most. Only a followed show's own picture and Apple's picture host are
# ever fetched: this is not a way to fetch any address through the server.

ART_DIR = os.path.join("runtime", "podcast_art")
MAX_ART_BYTES = 6 * 1024 * 1024
ART_AGAIN_AFTER = 7 * 86400
DIRECTORY_ART_KEPT = 400
_ART_HOSTS = (".mzstatic.com",)
_ART_KINDS = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}


def _sniff(data: bytes) -> Optional[str]:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return None


def _kept_art(stem: str, fresh_for: Optional[float]) -> Optional[Tuple[str, str]]:
    for kind, ext in _ART_KINDS.items():
        path = os.path.join(ART_DIR, stem + ext)
        if os.path.isfile(path) and (fresh_for is None or time.time() - os.path.getmtime(path) < fresh_for):
            return path, kind
    return None


def _fetch_art(url: str, stem: str) -> Optional[Tuple[str, str]]:
    """The picture at a public address, kept as runtime/podcast_art/<stem>.<ext>:
    (path, kind), or None when it is no picture or didn't come."""
    try:
        status, body, _, _ = fetch(url, limit=MAX_ART_BYTES)
    except Problem as e:
        _log.info("podcast picture not fetched: %s", e)
        return None
    kind = _sniff(body) if status == 200 else None
    if not kind:
        return None
    os.makedirs(ART_DIR, exist_ok=True)
    for ext in _ART_KINDS.values():                       # an older copy of another kind goes
        old = os.path.join(ART_DIR, stem + ext)
        if os.path.isfile(old) and ext != _ART_KINDS[kind]:
            os.remove(old)
    path = os.path.join(ART_DIR, stem + _ART_KINDS[kind])
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(body)
    os.replace(tmp, path)
    return path, kind


def show_art(db_path: str, show_id: int) -> Optional[Tuple[str, str]]:
    """A followed show's picture on disk: (path, kind). Fetched the first
    time, and again when the copy is a week old (the old one is handed on
    if the new one doesn't come)."""
    stem = f"show-{int(show_id)}"
    have = _kept_art(stem, ART_AGAIN_AFTER)
    if have:
        return have
    with _connect(db_path) as cx:
        row = cx.execute("SELECT image_url FROM podcast_shows WHERE id = ?", (int(show_id),)).fetchone()
    if row is None or not row["image_url"]:
        return None
    return _fetch_art(row["image_url"], stem) or _kept_art(stem, None)


def directory_art(url: str) -> Optional[Tuple[str, str]]:
    """One of the directory's pictures (Apple's picture host only)."""
    import hashlib
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
    except ValueError:
        return None
    if not url.lower().startswith("https://") or not any(host.endswith(h) for h in _ART_HOSTS):
        return None
    stem = "dir-" + hashlib.sha1(url.encode("utf-8")).hexdigest()[:20]
    have = _kept_art(stem, ART_AGAIN_AFTER)
    if have:
        return have
    got = _fetch_art(url, stem)
    if got:
        _prune_directory_art()
    return got


def _prune_directory_art() -> None:
    try:
        names = [n for n in os.listdir(ART_DIR) if n.startswith("dir-")]
        if len(names) <= DIRECTORY_ART_KEPT:
            return
        paths = sorted((os.path.join(ART_DIR, n) for n in names), key=os.path.getmtime)
        for path in paths[:len(paths) - DIRECTORY_ART_KEPT // 2]:
            os.remove(path)
    except OSError as e:
        _log.info("podcast pictures not tidied: %s", e)


def forget_art(show_id: int) -> None:
    """A show nobody follows any more: its picture goes too."""
    for ext in _ART_KINDS.values():
        try:
            os.remove(os.path.join(ART_DIR, f"show-{int(show_id)}{ext}"))
        except OSError:
            pass
