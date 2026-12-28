"""House settings the portal shows that live in main_config.json
(2026-12-09: "nothing except very advanced stuff should be hidden behind
editing files and environment variables").

One list, SETTINGS: what each is, where it sits in main_config (a key, or
a block's key), its kind and limits, and where the portal shows it: the
Features page (`page="features"`) or the Advanced page. GET/PUT
/system/settings (krevon/server/api/features.py) read and write them.

A setting not listed here and not on another page is one nobody should
need: it stays in the file.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

# (key, path in main_config, kind, default, group, label, one line, help,
#  options) — kind "bool" or "int"; int options: (min, max, off_value or
#  None, off_label); "applies": "now" or "next start".
SETTINGS: List[Dict[str, Any]] = [
    # ---- on the Features page
    dict(key="bonjour_enabled", path=("bonjour_enabled",), kind="bool", default=True,
         page="features", group="network", applies="next start",
         label="Found on the home network",
         line="TVs and apps find this server without an address."),
    dict(key="incoming.enabled", path=("incoming", "enabled"), kind="bool", default=True,
         page="features", group="library", applies="now",
         label="Uploads",
         line="New episodes copied into the uploads folder are filed into the library."),

    # ---- Advanced: security
    dict(key="require_paired_players", path=("require_paired_players",), kind="bool", default=True,
         group="security", applies="now",
         label="TVs must be paired",
         line="A TV gets the library only after you approve it on Clients.",
         help="Leave on. Off exists for moving a running household onto pairing: turn it off, "
              "pair every TV, turn it back on. Off, any TV on your network can take the "
              "library and its key."),
    dict(key="request_guard_report_only", path=("request_guard_report_only",), kind="bool", default=False,
         group="security", applies="now",
         label="Only report blocked requests",
         line="Log what the request guard would refuse instead of refusing it.",
         help="For finding out why a page or app is refused after a change of address or "
              "proxy: the server lets those requests through and writes each one to the log. "
              "Turn it back off when done."),

    # ---- Advanced: library
    dict(key="tmdb_enabled", path=("tmdb_enabled",), kind="bool", default=True,
         group="library", applies="now",
         label="Look things up on TMDB",
         line="Posters, titles and descriptions from TMDB (needs its key).",
         help="Off: nothing is asked of TMDB, even with a key on API Keys. What was "
              "fetched before stays."),
    dict(key="library_live_tmdb_enabled", path=("library_live_tmdb_enabled",), kind="bool", default=True,
         group="library", applies="now",
         label="TMDB during library scans",
         line="New files are looked up as the scan finds them.",
         help="Off: a scan uses only what is already stored, and new files wait for the "
              "nightly TMDB pass."),
    dict(key="normalize_titles", path=("normalize_titles",), kind="bool", default=True,
         group="library", applies="next scan",
         label="Tidy show titles",
         line="Titles read from file names get proper capitals and spacing.",
         help="Off: titles stay exactly as the file names have them."),
    dict(key="chapter_detection.enabled", path=("chapter_detection", "enabled"), kind="bool", default=True,
         group="library", applies="now",
         label="Find commercial breaks in new files",
         line="Chapter detection runs after each library scan.",
         help="Off: new files get no break points until you press Detect Chapters on the "
              "Library page. When it runs (any time or overnight) is under Features › "
              "Background work."),

    # ---- Advanced: background jobs
    dict(key="screens.enabled", path=("screens", "enabled"), kind="bool", default=True,
         group="jobs", applies="now",
         label="Episode screens",
         line="Still pictures from episodes for the Guide and the apps."),
    dict(key="coming_up_bumper.enabled", path=("coming_up_bumper", "enabled"), kind="bool", default=True,
         group="jobs", applies="now",
         label="Coming Up cards",
         line="The cards that show what's on next, for stations that use them."),
    dict(key="genre_backfill.enabled", path=("genre_backfill", "enabled"), kind="bool", default=True,
         group="jobs", applies="now",
         label="Genre fill-in",
         line="Gives shows and movies without a genre one."),
    dict(key="music_video_enrich.enabled", path=("music_video_enrich", "enabled"), kind="bool", default=True,
         group="jobs", applies="now",
         label="Music video details",
         line="Artist, year and director for music videos."),
    dict(key="subtitle_translate.enabled", path=("subtitle_translate", "enabled"), kind="bool", default=True,
         group="jobs", applies="now",
         label="Subtitle translation",
         line="English subtitles for episodes in other languages (needs the language model)."),
    dict(key="library_health.enabled", path=("library_health", "enabled"), kind="bool", default=True,
         group="jobs", applies="now",
         label="Library health check",
         line="Finds files that won't play, overnight."),
    dict(key="tmdb_refresh.enabled", path=("tmdb_refresh", "enabled"), kind="bool", default=True,
         group="jobs", applies="now",
         label="TMDB refresh",
         line="Fills in new episode titles and posters every night."),
    dict(key="media_segments.enabled", path=("media_segments", "enabled"), kind="bool", default=True,
         group="jobs", applies="now",
         label="Intro and credits detection",
         line="Off stops it completely (Features chooses when it runs)."),
    dict(key="content_verify.enabled", path=("content_verify", "enabled"), kind="bool", default=True,
         group="jobs", applies="now",
         label="Episode check",
         line="Off stops it completely (Features chooses when it runs)."),

    # ---- Advanced: housekeeping
    dict(key="backup_auto_hour", path=("backup_auto_hour",), kind="int", default=3,
         group="housekeeping", applies="next start", options=(0, 23, -1, "Off"),
         label="Nightly backup at",
         line="The hour the database is backed up each night.",
         help="The backups are on the Backups page. Off stops the nightly backup; you can "
              "still make one by hand there."),
    dict(key="liquid_retention_days", path=("liquid_retention_days",), kind="int", default=45,
         group="housekeeping", applies="now", options=(1, 3650, 0, "Keep everything"),
         label="Keep aired schedule for",
         line="Days of past schedule kept, for history and reports.",
         help="Older aired schedule is cleared nightly to keep the database small. "
              "Keep everything turns that off."),
]

GROUPS = [("security", "Security"), ("library", "Library"),
          ("jobs", "Background jobs"), ("housekeeping", "Backups and history")]

_BY_KEY = {s["key"]: s for s in SETTINGS}


def _get(conf: Dict[str, Any], path: Tuple[str, ...], default: Any) -> Any:
    cur: Any = conf
    for part in path:
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def value(conf: Dict[str, Any], key: str) -> Any:
    s = _BY_KEY[key]
    v = _get(conf or {}, s["path"], s["default"])
    if s["kind"] == "bool":
        return v is not False if s["default"] else v is True
    try:
        return int(v)
    except (TypeError, ValueError):
        return s["default"]


def describe(conf: Dict[str, Any], page: Optional[str] = None) -> List[Dict[str, Any]]:
    """The settings for one page ("features", or None: Advanced), with
    their values now."""
    out = []
    for s in SETTINGS:
        if s.get("page") != page:
            continue
        row = {k: s.get(k) for k in ("key", "kind", "default", "group", "label", "line", "help", "applies")}
        if s.get("options"):
            lo, hi, off, off_label = s["options"]
            row.update(min=lo, max=hi, off=off, off_label=off_label)
        row["value"] = value(conf, s["key"])
        out.append(row)
    return out


def check(key: str, raw: Any) -> Any:
    """The value to store for `key`, or ValueError."""
    s = _BY_KEY.get(key)
    if s is None:
        raise ValueError(f"{key!r} isn't a setting")
    if s["kind"] == "bool":
        if not isinstance(raw, bool):
            raise ValueError(f"{s['label']}: on or off")
        return raw
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError(f"{s['label']}: a whole number")
    lo, hi, off, _ = s["options"]
    if raw != off and not (lo <= raw <= hi):
        raise ValueError(f"{s['label']}: {lo} to {hi}")
    return raw


def apply(cfg: Dict[str, Any], changes: Dict[str, Any]) -> None:
    """Write checked `changes` into the main_config dict `cfg`."""
    for key, val in changes.items():
        path = _BY_KEY[key]["path"]
        cur = cfg
        for part in path[:-1]:
            if not isinstance(cur.get(part), dict):
                cur[part] = {}
            cur = cur[part]
        cur[path[-1]] = val
