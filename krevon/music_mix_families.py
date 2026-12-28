"""The Krevon genre mixes' families (2026-12-10).

A mix per genre name split the library thin: "Punk" (104 songs), "Punk Rock"
(34), "Folk Punk" (30), "Pop Punk" (23), "Skate Punk" (13) were five genres,
and only the eight biggest names got a mix, so there was no punk mix at all.
A mix is now a family of genres: Punk takes every genre with "punk" or
"hardcore" in it but Post-Punk (that goes with Goth). A song is in each
family one of its genres belongs to. A genre no family takes gets a mix of
its own when it is big enough.

Each mix says what is in it: the family's three biggest genres in this
library ("Punk, Punk Rock, Folk Punk").
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

# (slug, name, genres it takes, genres it doesn't). Matched against the
# genre's name in lower case; \b keeps "emo" out of "demo".
FAMILIES: Tuple[Tuple[str, str, str, Optional[str]], ...] = (
    ("punk", "Punk", r"(?<!post-)\bpunk|\bhardcore\b", None),
    ("post-punk-goth", "Post-Punk & Goth", r"post-punk|\bgoth|\bdarkwave|\bdeathrock|\bcoldwave", None),
    ("new-wave-synth", "New Wave & Synth-Pop", r"\bnew wave|\bsynth", None),
    ("emo", "Emo", r"\bemo\b|\bscreamo\b", None),
    ("metal", "Metal", r"\bmetal|\bgrindcore|\bdjent", None),
    ("alternative", "Alternative", r"\balternative|\bgrunge|\bshoegaze", None),
    ("indie", "Indie", r"\bindie\b", None),
    ("rock", "Rock", r"\brock\b|rock and roll|rock & roll|rockabilly",
     r"\balternative|\bindie\b|\bfolk|punk|\bemo\b|\bgoth"),
    ("folk", "Folk & Singer-Songwriter", r"\bfolk|singer-songwriter|\bamericana|\bbluegrass|\bacoustic", None),
    ("country", "Country", r"\bcountry|\bhonky|\boutlaw", None),
    ("blues", "Blues", r"\bblues", None),
    ("jazz", "Jazz", r"\bjazz|\bswing\b|\bbebop|\bbossa", None),
    ("soul-rnb", "Soul & R&B", r"\bsoul\b|r&b|\bfunk\b|\bmotown|\bdisco|\bgospel", None),
    ("hip-hop", "Hip Hop", r"\bhip hop|\bhip-hop|\brap\b|\bnerdcore|\btrap\b|\bgrime\b", None),
    ("electronic", "Electronic", r"\belectro|\btechno|\bhouse\b|\btrance|\bidm\b|\bedm\b|\bdance\b|"
                                 r"drum and bass|\bdubstep|\bbreakbeat|\bdowntempo|\btrip hop|\bchillwave|\bdance-",
     None),
    ("ambient", "Ambient & Calm", r"\bambient|\bdrone\b|\bnew age|\bmeditat|\bminimalis", None),
    ("pop", "Pop", r"\bpop\b", r"synth|punk|\bindie\b|k-pop|j-pop"),
    ("reggae-ska", "Reggae & Ska", r"\breggae|\bska\b|\bdancehall|\bdub\b|\brocksteady", None),
    ("latin", "Latin", r"\blatin|\bsalsa|\bcumbia|\breggaeton|\bbossa|\btango", None),
    ("classical", "Classical", r"\bclassical|\bbaroque|\borchestra|\bopera|\bsymphon|\bchamber music|\bromantic era",
     None),
    ("soundtrack", "Soundtracks", r"\bsoundtrack|\bscore\b|\bvideo game|\bshow tunes|\bmusical\b", None),
    ("comedy", "Comedy", r"\bcomedy|\bparody|\bnovelty", None),
    ("christmas", "Christmas", r"\bchristmas|\bholiday", None),
)

_COMPILED = [(slug, name, re.compile(take), re.compile(skip) if skip else None)
             for slug, name, take, skip in FAMILIES]


def families_of(genre: str) -> List[str]:
    """The families a genre name belongs to (slugs)."""
    g = (genre or "").strip().lower()
    return [slug for slug, _, take, skip in _COMPILED
            if take.search(g) and not (skip and skip.search(g))]


def _slug(text: str) -> str:
    return "".join(ch if ch.isalnum() else "-" for ch in text.lower()).strip("-")


def build(rows: Iterable[Tuple[int, Any]], min_songs: int, max_mixes: int) -> Dict[str, Dict[str, Any]]:
    """(entry id, genres JSON) rows → {mix id: {name, detail, ids}}, the
    biggest first: the families with at least `min_songs` songs, then
    genres no family takes with as many, `max_mixes` at most."""
    names = {slug: name for slug, name, _, _ in FAMILIES}
    members: Dict[str, List[int]] = {}
    within: Dict[str, Dict[str, int]] = {}      # family -> genre spelling -> songs
    loose: Dict[str, List[int]] = {}
    loose_name: Dict[str, str] = {}
    for entry_id, raw in rows:
        try:
            genres = [str(g).strip() for g in json.loads(raw or "[]") if str(g).strip()]
        except (TypeError, ValueError):
            continue
        seen = set()
        for g in genres:
            fams = families_of(g)
            if not fams:
                key = g.lower()
                loose_name.setdefault(key, g)
                if entry_id not in loose.setdefault(key, []):
                    loose[key].append(entry_id)
            for f in fams:
                within.setdefault(f, {})
                within[f][g] = within[f].get(g, 0) + 1
                if f not in seen:
                    seen.add(f)
                    members.setdefault(f, []).append(entry_id)
    out: List[Tuple[int, str, Dict[str, Any]]] = []
    for f, ids in members.items():
        if len(ids) >= min_songs:
            top = sorted(within[f].items(), key=lambda kv: (-kv[1], kv[0]))[:3]
            out.append((len(ids), "genre-" + f,
                        {"name": names[f], "detail": ", ".join(n for n, _ in top), "ids": ids}))
    for key, ids in loose.items():
        if len(ids) >= min_songs:
            out.append((len(ids), "genre-" + _slug(key),
                        {"name": loose_name[key], "detail": "A mix of your " + loose_name[key].lower(),
                         "ids": ids}))
    out.sort(key=lambda t: (-t[0], t[1]))
    return {mid: info for _, mid, info in out[:max_mixes]}
