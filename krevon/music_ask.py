"""Music asked for in words (2026-12-11): "mellow 90s", "punk for a
drive", "something like Cowboy Junkies".

What a request means is read two ways. Always, from its plain words: the
genre families it names (krevon/music_mix_families.py), decades ("90s",
"1985"), artists of the library, and moods (a short list, with a few
everyday words for them). And, when there is a local LLM and the GPU is
free, the LLM reads the request too, for the ones that say it otherwise
("for a rainy morning"); what it gives is kept to the same lists. Without
an LLM the plain words are all there is, and that is most requests.

The songs: those that fit what was understood (their genres' families,
their years, their artist, and, with the LLM's notes on the artists
(krevon/music_styles.py), their artist's moods), spread over artists, in a
new order each time. Nothing understood: no songs, and the screen says so.
"""
from __future__ import annotations

import json
import logging
import random
import re
import sqlite3
import urllib.request
from collections import Counter
from typing import Any, Callable, Dict, List, Optional

from krevon import music_mix_families, music_styles
from krevon.music_radio import _songs

_log = logging.getLogger("Krevon.music_ask")

# Everyday words for the moods of music_styles.MOODS.
MOOD_WORDS = {
    "chill": "mellow", "calm": "mellow", "relax": "mellow", "relaxing": "mellow", "quiet": "mellow",
    "soft": "mellow", "easy": "mellow", "sad": "melancholy", "blue": "melancholy", "rainy": "melancholy",
    "happy": "upbeat", "cheerful": "upbeat", "sunny": "upbeat", "fun": "playful", "silly": "playful",
    "angry": "aggressive", "heavy": "aggressive", "hard": "aggressive", "loud": "energetic",
    "fast": "energetic", "workout": "energetic", "driving": "energetic", "party": "danceable",
    "dance": "danceable", "dancing": "danceable", "love": "romantic", "moody": "dark", "spooky": "dark",
    "dreamy": "atmospheric", "spacey": "atmospheric", "unplugged": "acoustic", "synth": "electronic",
    "big": "epic", "cozy": "intimate", "close": "intimate", "rough": "raw", "smooth": "polished",
}
_DECADE = re.compile(r"\b(?:(19|20)(\d)0s|(\d)0s|'(\d)0s|(19|20)(\d\d))\b")

SYSTEM = ("You turn a request for music into search terms. You answer with one JSON object and "
          "nothing else.")


def _words(db_path: str, text: str) -> Dict[str, List[Any]]:
    """What the request's plain words say."""
    low = " " + text.lower() + " "
    # The artists named first, and their names out of the way: "Fast Lads"
    # is not a request for fast music.
    names = {s["artist"] for s in _songs_of(db_path) if len(s["artist"]) >= 3}
    artists: List[str] = []
    for name in sorted(names, key=len, reverse=True):
        pattern = rf"\b{re.escape(name.lower())}\b"
        if re.search(pattern, low):
            artists.append(name)
            low = re.sub(pattern, " ", low)
    genres = music_mix_families.families_of(low)
    # A genre of this library that no family takes ("march") is asked for
    # by its own name.
    slugs = {slug for slug, _, _, _ in music_mix_families.FAMILIES}
    own = {t for s in _songs_of(db_path) for t in s["tags"] if t not in slugs and len(t) >= 3}
    genres += [t for t in sorted(own, key=len, reverse=True)
               if re.search(rf"\b{re.escape(t)}(?:es|s)?\b", low)]
    decades: List[int] = []
    for m in _DECADE.finditer(low):
        if m.group(1):
            decades.append(int(m.group(1) + m.group(2) + "0"))
        elif m.group(3) or m.group(4):
            d = int(m.group(3) or m.group(4))
            decades.append((1900 if d >= 3 else 2000) + d * 10)
        else:
            decades.append(int(m.group(5) + m.group(6)) // 10 * 10)
    moods = [m for m in music_styles.MOODS if re.search(rf"\b{m}\b", low)]
    moods += [mood for word, mood in MOOD_WORDS.items() if re.search(rf"\b{word}\b", low)]
    return {"genres": list(dict.fromkeys(genres)), "decades": sorted(set(decades)),
            "moods": list(dict.fromkeys(moods)), "artists": artists[:5]}


def _songs_of(db_path: str) -> List[Dict[str, Any]]:
    from krevon.library_io import connect_db
    with connect_db(db_path) as cx:
        return _songs(cx)


def _llm(text: str) -> str:
    from krevon import break_judge as bj
    endpoint, model = bj.llm_settings()
    families = ", ".join(f"{slug} ({name})" for slug, name, _, _ in music_mix_families.FAMILIES)
    user = (f"Request: {text}\n\n"
            "Answer with JSON: {\"genres\": [...], \"decades\": [...], \"moods\": [...]}\n"
            f"genres: the ones that fit, by their short name, from: {families}. None if the request names no kind of music.\n"
            "decades: years like 1990, only if the request says a time.\n"
            f"moods: up to 4 that fit, from: {', '.join(music_styles.MOODS)}.")
    payload = {"model": model, "stream": False, "keep_alive": bj.KEEP_ALIVE,
               "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}],
               "options": {"temperature": 0.0, "num_ctx": 4096, "num_predict": 200}}
    req = urllib.request.Request(endpoint.rstrip("/") + "/api/chat",
                                 data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))["message"]["content"]


def _llm_free() -> bool:
    try:
        from krevon import break_judge as bj
        from krevon.break_judge_agent import _endpoint_up, _gpu_shared
        return _endpoint_up(bj.llm_settings()[0]) and not _gpu_shared()
    except Exception:  # noqa: BLE001
        return False


def understand(db_path: str, text: str, ask: Optional[Callable[[str], str]] = None) -> Dict[str, List[Any]]:
    """{genres (family slugs), decades, moods, artists} for a request.
    `ask`: the LLM (None: the local one, when it is up and the GPU free)."""
    got = _words(db_path, text)
    if ask is None and not _llm_free():
        return got
    try:
        from krevon.break_judge import _first_json
        said = _first_json((ask or _llm)(text))
    except Exception as e:  # noqa: BLE001
        _log.info("music_ask: the LLM didn't answer (%s): the request's own words", e)
        return got
    slugs = {slug for slug, _, _, _ in music_mix_families.FAMILIES}
    for g in said.get("genres") or []:
        g = str(g).strip().lower().split(" ")[0]
        if g in slugs and g not in got["genres"]:
            got["genres"].append(g)
    for d in said.get("decades") or []:
        try:
            d = int(d) // 10 * 10
        except (TypeError, ValueError):
            continue
        if 1900 <= d <= 2100 and d not in got["decades"]:
            got["decades"].append(d)
    for m in said.get("moods") or []:
        m = str(m).strip().lower()
        if m in music_styles.MOODS and m not in got["moods"]:
            got["moods"].append(m)
    got["moods"] = got["moods"][:6]
    return got


def mix(db_path: str, text: str, limit: int = 30, ask: Optional[Callable[[str], str]] = None,
        rng: Optional[random.Random] = None, user_id: Optional[str] = None) -> Dict[str, Any]:
    """{name, understood, tracks}: songs that fit the request, as a mix's.
    `user_id`: whose it is; the artists they never want picked (krevon/
    music_never.py) are left out unless the words name them."""
    from krevon.library_io import LibraryIO, connect_db
    rng = rng or random.Random()
    text = " ".join((text or "").split())[:200]
    limit = max(1, min(100, int(limit)))
    want = understand(db_path, text, ask=ask) if text else {"genres": [], "decades": [], "moods": [], "artists": []}
    name = text[:1].upper() + text[1:] if text else ""
    if not any(want.values()):
        return {"name": name, "understood": want, "tracks": [], "track_count": 0}
    styles = music_styles.load(db_path)
    genres, decades, moods = set(want["genres"]), set(want["decades"]), set(want["moods"])
    artists = {a.lower() for a in want["artists"]}
    # Artists the LLM said sound like the ones asked for count too.
    for a in list(artists):
        artists_like = (styles.get(a) or {}).get("similar") or []
        artists.update(str(n).lower() for n in artists_like)
    asked_for = {a.lower() for a in want["artists"]}
    never: set = set()
    if user_id is not None:
        from krevon import music_never
        never = music_never.song_ids(db_path, user_id)
    scored = []
    with connect_db(db_path) as cx:
        cx.row_factory = sqlite3.Row
        for s in _songs(cx):
            a = s["artist"].lower()
            if s["id"] in never and a not in asked_for:
                continue
            fit = 0.0
            if genres:
                hit = len(genres & set(s["tags"]))
                if not hit and not artists:
                    continue                                   # a kind of music was asked for
                fit += 3.0 * hit
            if decades:
                if s["year"] and s["year"] // 10 * 10 in decades:
                    fit += 2.0
                elif not (genres or artists or moods):
                    continue                                   # only a time was asked for
            if a in asked_for:
                fit += 4.0
            elif a in artists:
                fit += 2.5
            if moods:
                theirs = set((styles.get(a) or {}).get("moods") or [])
                fit += 2.0 * len(moods & theirs) / len(moods)
            if fit <= 0:
                continue
            scored.append((fit + rng.random() * 1.5, s))
        scored.sort(key=lambda p: p[0], reverse=True)
        counts: Counter = Counter()
        chosen: List[Dict[str, Any]] = []
        cap = max(3, limit // 6)
        for times in (1, 2, 4, 1000):
            for _, s in scored:
                if len(chosen) >= limit:
                    break
                a = s["artist"].lower()
                if s in chosen or counts[a] >= cap * times:
                    continue
                counts[a] += 1
                chosen.append(s)
        groups: Dict[str, List[Dict[str, Any]]] = {}
        for s in chosen:
            groups.setdefault(s["artist"].lower(), []).append(s)
        ordered: List[Dict[str, Any]] = []
        last = None
        while groups:
            others = [g for g in groups if g != last] or list(groups)
            pick = max(others, key=lambda g: len(groups[g]))
            ordered.append(groups[pick].pop(0))
            if not groups[pick]:
                del groups[pick]
            last = pick
        ids = [s["id"] for s in ordered]
        tracks: List[Dict[str, Any]] = []
        if ids:
            c = cx.cursor()
            c.execute(f"SELECT {LibraryIO._MIX_SONG_COLS} FROM library_entries le "
                      f"WHERE le.id IN ({','.join('?' * len(ids))})", ids)
            found = {int(r["entry_id"]): LibraryIO._mix_song(r) for r in c.fetchall()}
            c.close()
            tracks = [found[i] for i in ids if i in found]
    return {"name": name, "understood": want, "tracks": tracks, "track_count": len(tracks)}
