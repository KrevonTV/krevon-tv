"""What the local LLM knows of each artist (optional; 2026-12-11).

Krevon radio goes by a song's genres, its year and its artist. Genres on
files are coarse ("Rock") or missing, so with a local LLM set up (Server ->
Features -> Local LLM) each artist is described once: which other artists
in this library sound most like them, and a few moods from a short list.
Radio then leans to those artists and moods. Without an LLM nothing here
runs and radio is as it was.

Kept in a file beside the library (music_styles.json), not in the
database: it is this server's own working, made again if lost. A few
artists a night (music_styles_nightly, 03:30), only while the LLM is up
and the GPU isn't busy with something people wait on; the model is asked
for JSON and only names that are really in the library are kept.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
import urllib.request
from typing import Any, Callable, Dict, List, Optional

_log = logging.getLogger("Krevon.music_styles")

MOODS = ("energetic", "mellow", "dark", "upbeat", "melancholy", "aggressive", "romantic",
         "atmospheric", "acoustic", "electronic", "danceable", "raw", "polished", "epic",
         "intimate", "playful")
PER_NIGHT = 200
MIN_SONGS = 3
_ARTIST = "COALESCE(artist_override, album_artist, artist, derived_tag)"
_CACHE: Dict[str, Any] = {}

SYSTEM = ("You know recorded music well. You answer with one JSON object and nothing else. "
          "If you do not know an artist, answer with empty lists; never guess.")


def _file(db_path: str) -> str:
    return os.path.join(os.path.dirname(os.path.abspath(db_path)), "music_styles.json")


def load(db_path: str) -> Dict[str, Dict[str, Any]]:
    """{artist in lower case: {"name", "similar": [...], "moods": [...], "at"}}."""
    path = _file(db_path)
    try:
        st = os.stat(path)
    except OSError:
        return {}
    mtime = (st.st_mtime_ns, st.st_size)
    cached = _CACHE.get(path)
    if cached and cached[0] == mtime:
        return cached[1]
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    _CACHE[path] = (mtime, data)
    return data


def _save(db_path: str, data: Dict[str, Dict[str, Any]]) -> None:
    path = _file(db_path)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, path)
    # Not the copy in memory any more: two saves inside one tick of the
    # clock have the same time (Windows, 2026-12-11: artists already
    # described were asked about again).
    _CACHE.pop(path, None)


def _artists(db_path: str) -> List[Dict[str, Any]]:
    """The library's artists with enough songs: name, albums, genres."""
    from krevon.library_io import connect_db
    out: Dict[str, Dict[str, Any]] = {}
    with connect_db(db_path) as cx:
        rows = cx.execute(f"""SELECT {_ARTIST} AS a, COALESCE(album_override, album, ''), genres
                                FROM library_entries WHERE category = 'music'""").fetchall()
    for name, album, genres in rows:
        name = (name or "").strip()
        if not name:
            continue
        a = out.setdefault(name.lower(), {"name": name, "songs": 0, "albums": [], "genres": []})
        a["songs"] += 1
        if album and album not in a["albums"]:
            a["albums"].append(album)
        try:
            for g in json.loads(genres) if genres else []:
                if g and g not in a["genres"]:
                    a["genres"].append(str(g))
        except ValueError:
            pass
    return sorted((a for a in out.values() if a["songs"] >= MIN_SONGS), key=lambda a: a["name"].lower())


def prompt(artist: Dict[str, Any], others: List[str]) -> str:
    return (f"Artist: {artist['name']}\n"
            f"Their albums in this library: {'; '.join(artist['albums'][:8]) or 'unknown'}\n"
            f"Genres on their files: {', '.join(artist['genres'][:8]) or 'none'}\n\n"
            f"Other artists in this library:\n{'; '.join(others)}\n\n"
            "Answer with JSON: {\"similar\": [...], \"moods\": [...]}\n"
            "similar: up to 8 names copied exactly from the other artists above, the ones whose "
            "music sounds most like this artist's, the closest first; fewer, or none, if none fit.\n"
            f"moods: 3 to 5 of: {', '.join(MOODS)}.")


def read_answer(text: str, others: List[str]) -> Dict[str, List[str]]:
    """The model's answer, kept to names really in the library and moods
    really on the list (a model makes names up)."""
    from krevon.break_judge import _first_json
    try:
        got = _first_json(text)
    except ValueError:
        return {"similar": [], "moods": []}
    known = {o.lower(): o for o in others}
    similar: List[str] = []
    for n in got.get("similar") or []:
        hit = known.get(str(n).strip().lower())
        if hit and hit not in similar:
            similar.append(hit)
    moods = [m for m in (str(x).strip().lower() for x in (got.get("moods") or [])) if m in MOODS]
    return {"similar": similar[:8], "moods": list(dict.fromkeys(moods))[:5]}


def _ask_llm(text: str) -> str:
    from krevon import break_judge as bj
    endpoint, model = bj.llm_settings()
    payload = {"model": model, "stream": False, "keep_alive": bj.KEEP_ALIVE,
               "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": text}],
               "options": {"temperature": 0.0, "num_ctx": 8192, "num_predict": 300}}
    req = urllib.request.Request(endpoint.rstrip("/") + "/api/chat",
                                 data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as resp:
        return json.loads(resp.read().decode("utf-8"))["message"]["content"]


def describe(db_path: str, limit: int = PER_NIGHT,
             ask: Optional[Callable[[str], str]] = None) -> Dict[str, Any]:
    """Describe up to `limit` artists not described yet (or whose library
    neighbours changed a lot since). {"described", "left"}."""
    ask = ask or _ask_llm
    artists = _artists(db_path)
    names = [a["name"] for a in artists]
    data = dict(load(db_path))
    todo = [a for a in artists if a["name"].lower() not in data]
    done = 0
    for a in todo[:max(0, int(limit))]:
        others = [n for n in names if n != a["name"]][:400]
        try:
            got = read_answer(ask(prompt(a, others)), others)
        except Exception as e:  # noqa: BLE001
            _log.info("music_styles: the LLM didn't answer for %s (%s): stopping for tonight", a["name"], e)
            break
        data[a["name"].lower()] = {"name": a["name"], "similar": got["similar"], "moods": got["moods"],
                                   "at": int(time.time())}
        done += 1
        _save(db_path, data)
    return {"described": done, "left": max(0, len(todo) - done)}


def nightly() -> Dict[str, Any]:
    """03:30 (housekeeping): a few more artists, when there is an LLM and
    the GPU is free."""
    from krevon.server.api.role_guard import is_player
    if is_player():
        return {"skipped": "a TV: the server does this"}
    from krevon import break_judge as bj, gpu_turn
    from krevon.break_judge_agent import _endpoint_up, _gpu_shared
    from krevon.library_io import LibraryIO
    endpoint, _ = bj.llm_settings()
    if not _endpoint_up(endpoint):
        return {"skipped": "no local LLM"}
    if _gpu_shared() or not gpu_turn.take("music"):
        return {"skipped": "the GPU is busy"}
    try:
        return describe(LibraryIO().db_path)
    except sqlite3.Error as e:
        return {"error": str(e)}
    finally:
        gpu_turn.release("music")


def register_housekeeping_tasks() -> None:
    from krevon import housekeeping_io, housekeeping_registry
    housekeeping_registry.register("music_styles_nightly", nightly)
    housekeeping_io.upsert_task("music_styles_nightly", schedule_kind="daily_at",
                                schedule_value="03:30", enabled=True)
