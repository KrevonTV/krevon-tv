"""Which songs each person plays (schema 13, 2026-12-11).

Recently played kept what a person started (an artist, an album, a mix),
not the songs they heard, so nothing could go by taste. A screen now says
when a song has been played (half of it, or 30 s), and that is kept here,
per person (the table music_plays): Krevon radio leaves out what they heard
in the last hours and leans to what they play, and "Your most played" is
made from it. Plays older than 400 days go (trim, with the mixes at 03:00).

A person can take songs back out (history, forget; 2026-12-14): an artist
tried once and not liked would otherwise lean their radio and their lists
towards more of the same.
"""
from __future__ import annotations

from typing import Dict, Iterable, List, Tuple

from krevon.library_io import connect_db

KEEP_DAYS = 400


def record(db_path: str, user_id: str, entry_id: int) -> None:
    """A song was played by this person (the household when no one is)."""
    if int(entry_id) <= 0:
        return
    with connect_db(db_path) as cx:
        # The same song again within a minute is one play (a screen that
        # says it twice, a song started over).
        row = cx.execute("""SELECT 1 FROM music_plays WHERE user_id = ? AND entry_id = ?
                              AND played_at >= datetime('now', '-60 seconds') LIMIT 1""",
                         (user_id or "", int(entry_id))).fetchone()
        if row is None:
            cx.execute("INSERT INTO music_plays (user_id, entry_id) VALUES (?, ?)",
                       (user_id or "", int(entry_id)))
            cx.commit()


def heard(db_path: str, user_id: str, hours: float = 3) -> List[int]:
    """The songs this person heard in the last hours, oldest first."""
    with connect_db(db_path) as cx:
        rows = cx.execute("""SELECT entry_id FROM music_plays WHERE user_id = ?
                               AND played_at >= datetime('now', ?) ORDER BY played_at""",
                          (user_id or "", f"-{int(hours * 3600)} seconds")).fetchall()
    return list(dict.fromkeys(int(r[0]) for r in rows))


def counts(db_path: str, user_id: str, days: int = 90) -> Dict[int, int]:
    """song id -> how often this person played it in the last days."""
    with connect_db(db_path) as cx:
        rows = cx.execute("""SELECT entry_id, COUNT(*) FROM music_plays WHERE user_id = ?
                               AND played_at >= datetime('now', ?) GROUP BY entry_id""",
                          (user_id or "", f"-{int(days)} days")).fetchall()
    return {int(r[0]): int(r[1]) for r in rows}


def total(db_path: str, user_id: str) -> int:
    """How many plays are kept for this person (it changing means their
    lists may have)."""
    with connect_db(db_path) as cx:
        return int(cx.execute("SELECT COUNT(*) FROM music_plays WHERE user_id = ?",
                              (user_id or "",)).fetchone()[0])


def history(db_path: str, user_id: str, limit: int = 100) -> List[Tuple[int, str, int]]:
    """What this person heard, the last heard first: (song id, when it was
    last played, how often it is kept), a song once."""
    with connect_db(db_path) as cx:
        rows = cx.execute("""SELECT entry_id, MAX(played_at), COUNT(*) FROM music_plays WHERE user_id = ?
                             GROUP BY entry_id ORDER BY MAX(played_at) DESC, entry_id LIMIT ?""",
                          (user_id or "", max(1, int(limit)))).fetchall()
    return [(int(r[0]), str(r[1] or ""), int(r[2])) for r in rows]


def songs(db_path: str, user_id: str) -> int:
    """How many different songs are kept for this person."""
    with connect_db(db_path) as cx:
        return int(cx.execute("SELECT COUNT(DISTINCT entry_id) FROM music_plays WHERE user_id = ?",
                              (user_id or "",)).fetchone()[0])


def forget(db_path: str, user_id: str, entry_ids: Iterable[int]) -> int:
    """This person's plays of these songs go; how many plays went. Nobody
    else's are touched."""
    ids = sorted({int(i) for i in entry_ids if int(i) > 0})
    gone = 0
    with connect_db(db_path) as cx:
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            gone += cx.execute(f"DELETE FROM music_plays WHERE user_id = ? AND entry_id IN "
                               f"({','.join('?' * len(chunk))})", [user_id or ""] + chunk).rowcount or 0
        cx.commit()
    return int(gone)


def trim(db_path: str) -> int:
    """Plays older than KEEP_DAYS go; how many went."""
    with connect_db(db_path) as cx:
        n = cx.execute("DELETE FROM music_plays WHERE played_at < datetime('now', ?)",
                       (f"-{KEEP_DAYS} days",)).rowcount
        cx.commit()
    return int(n or 0)
