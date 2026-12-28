"""Artist bios (2026-12-17).

An artist's page has a description, and it was only ever what the person
who looks after the library typed: nearly every artist had none. An artist
with no description now gets a short one from Wikipedia, found through
MusicBrainz (the artist there names its Wikidata entry, which names the
English Wikipedia page, whose opening paragraph is the bio). It is kept in
the library's own ``description`` (so every screen and every TV box has
it with nothing new to ask for) and ends with a credit line, which is also
how Krevon knows the words are not the owner's: what the owner writes is
never replaced.

A wrong bio is worse than none, so an artist found by name alone must be
MusicBrainz's sure match with the same name; an artist the owner pinned to
a MusicBrainz id is taken at their word.

Asked of: musicbrainz.org (artist, url relations), wikidata.org (the
entry's English Wikipedia page), en.wikipedia.org (the page's summary).
All three need no key; the answers are kept on disk for 30 days
(music_enricher's cache) and asked for no faster than MusicBrainz allows.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import time
import unicodedata
import urllib.parse
from typing import Any, Dict, Optional

_log = logging.getLogger("Krevon.music_bio")

# The last line of a bio Krevon wrote. Wikipedia's text is CC BY-SA: it
# is shown with where it is from.
CREDIT = "From Wikipedia."
# About a paragraph: an artist's page is not an encyclopedia.
MAX_CHARS = 700
# An artist with no bio to be had is asked about again after this long.
TRY_AGAIN_DAYS = 7
TRIED_PATH = os.path.join("runtime", "music_bio_tried.json")
# MusicBrainz's own score for a name search, out of 100.
SURE_SCORE = 95

# Names that are not an artist.
_NOT_AN_ARTIST = {"variousartists", "various", "va", "unknown", "unknownartist", "soundtrack",
                  "originalsoundtrack", "originalcast", "cast"}


def fold(name: str) -> str:
    """A name without case, accents, a leading "the" or punctuation."""
    text = unicodedata.normalize("NFKD", name or "")
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = re.sub(r"^the\s+", "", text.strip())
    return re.sub(r"[^a-z0-9]+", "", text)


def is_ours(description: Optional[str]) -> bool:
    """These words are a bio Krevon wrote, not the owner's."""
    return (description or "").rstrip().endswith(CREDIT)


def shorten(text: str, limit: int = MAX_CHARS) -> str:
    """The text cut at the end of a sentence, at most `limit` long."""
    text = re.sub(r"\s+", " ", text or "").strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if end >= limit // 3:
        return cut[:end + 1]
    return cut[:cut.rfind(" ")].rstrip(",;:") + "…"


class Later(Exception):
    """A service did not answer (busy, or the network): this artist is
    asked about again at the next pass, not left for a week."""


# MusicBrainz answers "busy" (503) now and then even to a polite caller
# (seen 2026-12-17 on the first real try): asked once more after this long.
_BUSY_WAIT = 2.5


def _get(key: str, url: str, params: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """The kept or fetched answer; None when the service said there is no
    such thing; Later when it did not answer at all."""
    from krevon import music_enricher
    for wait in (0, _BUSY_WAIT):
        if wait:
            time.sleep(wait)
        data = music_enricher._cached_get_json(key, url, params=params)
        if data is not None:
            return None if data.get("_not_found") else data
        if os.path.exists(music_enricher._cache_path(key)):
            return None                      # it answered: nothing there
    raise Later(key)


def _sure_mbid(name: str) -> Optional[str]:
    """MusicBrainz's id for the artist of this name, only when it is sure
    of the match and the name is the same. The search is the one the
    cover art lookup makes (same kept answer)."""
    data = _get(f"artist:search:{name.lower()}", "https://musicbrainz.org/ws/2/artist",
                {"query": f'artist:"{name}"', "fmt": "json", "limit": 5})
    artists = sorted((data or {}).get("artists") or [], key=lambda a: int(a.get("score", 0)), reverse=True)
    if not artists:
        return None
    top = artists[0]
    if int(top.get("score", 0)) < SURE_SCORE or fold(top.get("name") or "") != fold(name):
        return None
    # Two artists of the same name, both a sure match: not sure which.
    if len(artists) > 1 and int(artists[1].get("score", 0)) >= SURE_SCORE and fold(artists[1].get("name") or "") == fold(name):
        return None
    return top.get("id")


def _wikipedia_title(mbid: str) -> Optional[str]:
    """The artist's English Wikipedia page, by MusicBrainz's links."""
    data = _get(f"artist:urls:{mbid}", f"https://musicbrainz.org/ws/2/artist/{mbid}",
                {"inc": "url-rels", "fmt": "json"})
    entry = None
    for rel in (data or {}).get("relations") or []:
        url = ((rel.get("url") or {}).get("resource") or "")
        if rel.get("type") == "wikipedia" and "//en.wikipedia.org/wiki/" in url:
            return urllib.parse.unquote(url.rsplit("/wiki/", 1)[1]).replace("_", " ")
        if rel.get("type") == "wikidata" and "/wiki/Q" in url:
            entry = url.rsplit("/", 1)[1]
    if not entry or not re.fullmatch(r"Q\d+", entry):
        return None
    wd = _get(f"wikidata:enwiki:{entry}", "https://www.wikidata.org/w/api.php",
              {"action": "wbgetentities", "ids": entry, "props": "sitelinks",
               "sitefilter": "enwiki", "format": "json"})
    link = ((((wd or {}).get("entities") or {}).get(entry) or {}).get("sitelinks") or {}).get("enwiki") or {}
    return link.get("title") or None


def _summary(title: str) -> Optional[str]:
    """The opening paragraph of a Wikipedia page; None for a page that
    only lists what a name can mean."""
    page = urllib.parse.quote(title.replace(" ", "_"), safe="")
    data = _get(f"wikipedia:summary:{title}", f"https://en.wikipedia.org/api/rest_v1/page/summary/{page}")
    if not data or data.get("type") != "standard":
        return None
    text = shorten(data.get("extract") or "")
    return text if len(text) >= 60 else None


def lookup(name: str, mbid: Optional[str] = None) -> Optional[str]:
    """A bio for the artist, ending in the credit line, or None. `mbid`:
    the MusicBrainz id the owner pinned (taken at their word)."""
    if not (name or "").strip() or fold(name) in _NOT_AN_ARTIST:
        return None
    mbid = mbid or _sure_mbid(name)
    if not mbid:
        return None
    title = _wikipedia_title(mbid)
    if not title:
        return None
    text = _summary(title)
    return f"{text}\n\n{CREDIT}" if text else None


def enabled(conf: Optional[Dict[str, Any]] = None) -> bool:
    """The Features switch "artist_bios": on unless turned off."""
    if conf is None:
        try:
            from krevon.station_manager import StationManager
            conf = StationManager().server_conf or {}
        except Exception:  # noqa: BLE001
            conf = {}
    feats = conf.get("features") or {}
    return not (isinstance(feats, dict) and feats.get("artist_bios") is False)


def fill_artist(io, name: str, mbid: Optional[str] = None, description: Optional[str] = None) -> bool:
    """Give the artist a bio when it has no description. True when one
    was written. Never replaces words that are there."""
    if (description or "").strip() or not enabled():
        return False
    text = lookup(name, mbid)
    if not text:
        return False
    return io.update_artist_fields(name, {"description": text}) > 0


def _tried() -> Dict[str, float]:
    try:
        with open(TRIED_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return {str(k): float(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _keep_tried(tried: Dict[str, float]) -> None:
    try:
        os.makedirs(os.path.dirname(TRIED_PATH) or ".", exist_ok=True)
        tmp = TRIED_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(tried, f)
        os.replace(tmp, TRIED_PATH)
    except OSError as e:
        _log.info("could not keep which artists were asked about: %s", e)


def fill_missing(db_path: str, limit: int = 25) -> Dict[str, int]:
    """Bios for the artists with no description, a few at a time (each
    is up to three lookups, no faster than one a second): the artists with
    the most songs first. An artist with none to be had is left alone for
    TRY_AGAIN_DAYS. {"asked", "written"}."""
    from krevon.db_util import connect_db
    from krevon.library_io import LibraryIO
    if not enabled():
        return {"asked": 0, "written": 0}
    who = "COALESCE(artist_override, album_artist, artist, derived_tag, '')"
    with connect_db(db_path) as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            f"""SELECT MIN({who}) AS name,
                       MAX(COALESCE(description, '')) AS words,
                       MAX(COALESCE(musicbrainz_artist_id, '')) AS mbid,
                       COUNT(*) AS songs
                FROM library_entries
                WHERE category = 'music'
                GROUP BY LOWER({who})
                HAVING TRIM(words) = '' AND TRIM(name) != ''
                ORDER BY songs DESC, name""").fetchall()
    tried = _tried()
    now = time.time()
    again = now - TRY_AGAIN_DAYS * 86400
    io = None
    asked = written = unanswered = 0
    for row in rows:
        # Three in a row unanswered: the service or the network is down,
        # and the rest wait for the next pass.
        if asked >= limit or unanswered >= 3:
            break
        name = row["name"]
        key = fold(name)
        if not key or key in _NOT_AN_ARTIST or tried.get(key, 0) > again:
            continue
        asked += 1
        try:
            io = io or LibraryIO()
            if fill_artist(io, name, row["mbid"] or None):
                written += 1
            tried[key] = now
            unanswered = 0
        except Later:
            unanswered += 1                  # not marked: asked again next pass
        except Exception as e:  # noqa: BLE001
            tried[key] = now
            _log.info("bio for %r failed (non-fatal): %s", name, e)
    if asked:
        _keep_tried({k: v for k, v in tried.items() if v > again})
        _log.info("artist bios: asked about %d, wrote %d", asked, written)
    return {"asked": asked, "written": written}
