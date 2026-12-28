"""Transcode jobs — data access layer.

One row per requested conversion in ``transcode_jobs``. Lifecycle:

  queued    ← inserted on POST /admin/transcode/jobs
  running   ← worker pops a queued job, starts ffmpeg
  done      ← ffmpeg exited 0, output file verified by stat
  failed    ← ffmpeg exited non-zero (error captured in ``error``)
  cancelled ← operator cancelled via DELETE before/while running

The worker (`krevon/transcode_worker.py`) runs jobs serially — one
ffmpeg at a time — to avoid CPU thrash on the Synology. Progress is
written into ``progress_pct`` as ffmpeg emits `-progress pipe:1`
lines, so the admin UI can show a live bar by polling.

Output paths land in the source file's parent dir as
``<basename>.converted.<ext>`` (sibling). Phase 0 never overwrites
the source — that's Phase 1's "swap in & quarantine" workflow.
"""

from __future__ import annotations

import datetime
import logging
import os
import shutil
import sqlite3
import threading
from typing import Any, Dict, List, Optional


def _converted_output_path(src_path: str, target_format: str) -> str:
    """Mirror of transcode_worker._output_path_for (kept here to
    avoid a circular import). `<src-base>.converted.<fmt>`."""
    base = os.path.splitext(src_path or "")[0]
    return f"{base}.converted.{target_format or 'mkv'}"

from krevon.db_util import connect_db
from krevon.station_manager import StationManager

_log = logging.getLogger("Krevon.transcode_io")

DEFAULT_DB_PATH = "runtime/krevon_fluid.db"

# Module-level lock for the "pop next queued job" path. Worker is
# single-threaded so contention is sub-microsecond, but the lock
# protects the read+update window against the (unlikely) case of
# the worker thread restarting while a job state transition is mid-
# flight.
_pop_lock = threading.Lock()


VALID_FORMATS = ("mkv", "mp4")
VALID_STATES = ("queued", "running", "done", "failed", "cancelled")


class TranscodeIO:
    """Thin DAL over the ``transcode_jobs`` table. Schema is
    idempotently created in __init__."""

    def __init__(self, db_path: Optional[str] = None):
        if db_path is None:
            try:
                db_path = StationManager().server_conf.get("master_db_path") \
                          or DEFAULT_DB_PATH
            except Exception:
                db_path = DEFAULT_DB_PATH
            try:
                role = StationManager().server_conf.get("role")
            except Exception:
                role = None
            if role in ("master", "standalone"):
                db_path = DEFAULT_DB_PATH
        self.db_path = db_path
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        with connect_db(self.db_path) as cx:
            cx.execute("""
                CREATE TABLE IF NOT EXISTS transcode_jobs (
                    id                INTEGER PRIMARY KEY AUTOINCREMENT,
                    src_path          TEXT NOT NULL,
                    target_format     TEXT NOT NULL,
                    video_codec       TEXT NOT NULL DEFAULT 'libx264',
                    audio_codec       TEXT NOT NULL DEFAULT 'aac',
                    crf               INTEGER NOT NULL DEFAULT 20,
                    preset            TEXT NOT NULL DEFAULT 'medium',
                    threads           INTEGER NOT NULL DEFAULT 0,
                    nice_level        INTEGER NOT NULL DEFAULT 19,
                    swap_after_done   INTEGER NOT NULL DEFAULT 0,
                    output_path       TEXT,
                    state             TEXT NOT NULL DEFAULT 'queued',
                    progress_pct      REAL NOT NULL DEFAULT 0,
                    duration_s        REAL,
                    enqueued_at       TEXT NOT NULL,
                    started_at        TEXT,
                    finished_at       TEXT,
                    error             TEXT,
                    requested_by      TEXT
                )
            """)
            cx.execute("""
                CREATE INDEX IF NOT EXISTS idx_transcode_jobs_state
                    ON transcode_jobs(state, id)
            """)
            cx.execute("""
                CREATE INDEX IF NOT EXISTS idx_transcode_jobs_src
                    ON transcode_jobs(src_path)
            """)
            # Migration for installs that ran the original Phase 0 schema.
            cur = cx.execute("PRAGMA table_info(transcode_jobs)")
            cols = {row[1] for row in cur.fetchall()}
            for col, ddl in (
                ("threads",         "ALTER TABLE transcode_jobs ADD COLUMN threads INTEGER NOT NULL DEFAULT 0"),
                ("nice_level",      "ALTER TABLE transcode_jobs ADD COLUMN nice_level INTEGER NOT NULL DEFAULT 19"),
                ("swap_after_done", "ALTER TABLE transcode_jobs ADD COLUMN swap_after_done INTEGER NOT NULL DEFAULT 0"),
                # A job whose file is on the air waits until the block ends
                # (local time, as liquid_blocks keep it) — 2026-12-07.
                ("not_before",      "ALTER TABLE transcode_jobs ADD COLUMN not_before TEXT"),
            ):
                if col not in cols:
                    cx.execute(ddl)
            cx.commit()

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    def enqueue(
        self,
        src_path: str,
        target_format: str,
        *,
        video_codec: str = "libx264",
        audio_codec: str = "aac",
        crf: int = 20,
        preset: str = "medium",
        threads: int = 0,
        nice_level: int = 19,
        swap_after_done: bool = False,
        requested_by: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Insert a new queued job. Returns the inserted row dict.

        ``threads=0`` means "let ffmpeg pick" (uses all cores). Set to
        a positive int (e.g. 4) to cap concurrency. ``nice_level``
        defaults to 19 (lowest priority — yields immediately to other
        work on the box). ``swap_after_done=True`` triggers the
        in-place library swap when the encode completes.
        """
        if target_format not in VALID_FORMATS:
            raise ValueError(f"invalid target_format: {target_format!r}")
        now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")
        with connect_db(self.db_path) as cx:
            cur = cx.cursor()
            cur.execute(
                """INSERT INTO transcode_jobs
                   (src_path, target_format, video_codec, audio_codec, crf,
                    preset, threads, nice_level, swap_after_done, state,
                    enqueued_at, requested_by)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?)""",
                (src_path, target_format, video_codec, audio_codec, int(crf),
                 preset, int(threads), int(nice_level),
                 1 if swap_after_done else 0, now, requested_by),
            )
            new_id = cur.lastrowid
            cx.commit()
        return self.get(new_id)  # type: ignore[return-value]

    def claim_next_queued(self) -> Optional[Dict[str, Any]]:
        """Atomically pop the oldest queued job → running. Returns the
        row dict or None if none queued. Worker uses this on each loop."""
        with _pop_lock:
            with connect_db(self.db_path) as cx:
                cx.row_factory = sqlite3.Row
                cur = cx.cursor()
                cur.execute(
                    "SELECT * FROM transcode_jobs "
                    "WHERE state = 'queued' AND (not_before IS NULL OR not_before <= ?) "
                    "ORDER BY id ASC LIMIT 1",
                    (datetime.datetime.now().isoformat(sep=" ", timespec="seconds"),)
                )
                row = cur.fetchone()
                if not row:
                    return None
                job_id = row["id"]
                now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")
                cur.execute(
                    "UPDATE transcode_jobs SET state='running', started_at=? "
                    "WHERE id=? AND state='queued'",
                    (now, job_id),
                )
                if cur.rowcount == 0:
                    # Raced with a cancel — caller should call again.
                    return None
                cx.commit()
                # Re-read to reflect the state flip
                cur.execute("SELECT * FROM transcode_jobs WHERE id=?", (job_id,))
                fresh = cur.fetchone()
                return dict(fresh) if fresh else None

    def update_progress(
        self,
        job_id: int,
        progress_pct: float,
        *,
        duration_s: Optional[float] = None,
    ) -> None:
        with connect_db(self.db_path) as cx:
            cur = cx.cursor()
            if duration_s is not None:
                cur.execute(
                    "UPDATE transcode_jobs SET progress_pct=?, duration_s=? "
                    "WHERE id=?",
                    (float(progress_pct), float(duration_s), int(job_id)),
                )
            else:
                cur.execute(
                    "UPDATE transcode_jobs SET progress_pct=? WHERE id=?",
                    (float(progress_pct), int(job_id)),
                )
            cx.commit()

    def set_codecs(self, job_id: int, video_codec: str, audio_codec: str) -> None:
        """What an Automatic job turned out to be (a copy, or which
        encoder), written when it starts."""
        with connect_db(self.db_path) as cx:
            cx.execute("UPDATE transcode_jobs SET video_codec=?, audio_codec=? WHERE id=?",
                       (video_codec, audio_codec, int(job_id)))
            cx.commit()

    def mark_done(self, job_id: int, output_path: str) -> None:
        now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")
        with connect_db(self.db_path) as cx:
            cx.execute(
                "UPDATE transcode_jobs SET state='done', progress_pct=100, "
                "output_path=?, finished_at=?, error=NULL, not_before=NULL WHERE id=?",
                (output_path, now, int(job_id)),
            )
            cx.commit()

    def mark_failed(self, job_id: int, error: str) -> None:
        now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")
        with connect_db(self.db_path) as cx:
            cx.execute(
                "UPDATE transcode_jobs SET state='failed', error=?, "
                "finished_at=? WHERE id=?",
                (error[:4000], now, int(job_id)),
            )
            cx.commit()

    def cancel(self, job_id: int) -> bool:
        """Mark a queued or running job as cancelled. Returns True if
        the state actually changed. The worker checks state before each
        ffmpeg invocation and (Phase 0) ignores already-running cancels —
        The worker polls ``get_state`` inside the ffmpeg progress loop
        and SIGTERMs the subprocess when it sees 'cancelled'.
        """
        now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")
        with connect_db(self.db_path) as cx:
            cur = cx.cursor()
            cur.execute(
                "UPDATE transcode_jobs SET state='cancelled', finished_at=? "
                "WHERE id=? AND state IN ('queued','running')",
                (now, int(job_id)),
            )
            cx.commit()
            return cur.rowcount > 0

    def requeue(self, job_id: int) -> bool:
        """Reset a failed/cancelled job back to queued (operator retry).
        Clears error + output_path + progress."""
        with connect_db(self.db_path) as cx:
            cur = cx.cursor()
            cur.execute(
                "UPDATE transcode_jobs SET state='queued', progress_pct=0, "
                "error=NULL, output_path=NULL, started_at=NULL, finished_at=NULL "
                "WHERE id=? AND state IN ('failed','cancelled','done')",
                (int(job_id),),
            )
            cx.commit()
            return cur.rowcount > 0

    def defer(self, job_id: int, until: str, note: str) -> None:
        """Back to the queue, not before ``until`` (local time written as
        the schedule writes it, "2026-12-07 23:00:00"): the file is on the
        air. ``note`` says so in the job's line."""
        with connect_db(self.db_path) as cx:
            cx.execute(
                "UPDATE transcode_jobs SET state='queued', progress_pct=0, started_at=NULL, "
                "not_before=?, error=? WHERE id=?", (until, note, job_id))
            cx.commit()

    def recheck_waiting(self) -> int:
        """At worker start: every waiting job is due again; the worker
        checks the air before each copy, so one still on the air simply
        waits again (and a wait worked out by an older server is not kept)."""
        with connect_db(self.db_path) as cx:
            n = cx.execute("UPDATE transcode_jobs SET not_before=NULL "
                           "WHERE state='queued' AND not_before IS NOT NULL").rowcount
            cx.commit()
        return n or 0

    @staticmethod
    def _utc_ts(value) -> "float | None":
        """A job's stored UTC time ("2026-12-09T14:00:00") as a timestamp."""
        if not value:
            return None
        try:
            return datetime.datetime.fromisoformat(str(value)).replace(
                tzinfo=datetime.timezone.utc).timestamp()
        except ValueError:
            return None

    @classmethod
    def _made_by(cls, path: str, started=None, finished=None) -> bool:
        """Was the file at `path` written by a job that ran from `started`
        to `finished`? Only then is it the job's to delete: the
        conventional "<name>.converted.<ext>" can be another job's
        (review 2026-12-09). Unknown times: not proven, kept."""
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            return False
        a, b = cls._utc_ts(started), cls._utc_ts(finished)
        if a is None and b is None:
            return False
        if a is not None and mtime < a - 5:
            return False
        if b is not None and mtime > b + 60:
            return False
        return True

    def remove_copies_of_failed_swaps(self) -> int:
        """A copy (video "copy") whose swap failed left its finished
        ``.converted.<ext>`` beside the original; it is cheap to make
        again, so it is removed (a re-encode's is kept: it took hours).
        Returns how many files were removed."""
        # Once per job, and only the copy that job made: this runs at every
        # start, and a failed row matched for ever, removing whatever
        # "<name>.converted.<ext>" a later job wrote there (review
        # 2026-12-09). A copy newer than the job's end is not its own.
        n = 0
        with connect_db(self.db_path) as cx:
            rows = cx.execute(
                "SELECT id, src_path, target_format, finished_at FROM transcode_jobs "
                "WHERE state='failed' AND video_codec='copy' AND swap_after_done=1 "
                "AND error LIKE 'encode ok; swap-in failed:%' "
                "AND error NOT LIKE '%(copy removed)'").fetchall()
            for job_id, src, fmt, finished in rows:
                left = _converted_output_path(src, fmt)
                try:
                    if os.path.exists(left):
                        ended = None
                        if finished:
                            try:
                                ended = datetime.datetime.fromisoformat(str(finished)).replace(
                                    tzinfo=datetime.timezone.utc).timestamp()
                            except ValueError:
                                ended = None
                        if ended is None or os.path.getmtime(left) <= ended + 60:
                            os.remove(left)
                            n += 1
                except OSError as e:
                    _log.warning("could not remove %s: %s", left, e)
                    continue
                cx.execute("UPDATE transcode_jobs SET error = error || ' (copy removed)' WHERE id = ?",
                           (job_id,))
            cx.commit()
        if n:
            _log.info("removed %d copies left by failed swaps", n)
        return n

    def requeue_airing_failures(self) -> int:
        """Jobs that failed only because their file was on the air when the
        copy was swapped in (before such jobs waited, 2026-12-07): their
        finished copy is deleted and they go back to the queue. Returns
        how many."""
        with connect_db(self.db_path) as cx:
            rows = cx.execute(
                "SELECT id, src_path, target_format, started_at, finished_at FROM transcode_jobs "
                "WHERE state='failed' "
                "AND error LIKE 'encode ok; swap-in failed: SwapCurrentlyAiring%'").fetchall()
            for job_id, src, fmt, started, finished in rows:
                left = _converted_output_path(src, fmt)
                try:
                    # Only the copy this job made (a later job's own
                    # output at that name stays; review 2026-12-09).
                    if os.path.exists(left) and self._made_by(left, started, finished):
                        os.remove(left)
                except OSError as e:
                    _log.warning("could not remove %s: %s", left, e)
            cx.executemany(
                "UPDATE transcode_jobs SET state='queued', progress_pct=0, started_at=NULL, "
                "finished_at=NULL, error=NULL, not_before=NULL WHERE id=?", [(r[0],) for r in rows])
            cx.commit()
        if rows:
            _log.info("requeued %d conversions that had met a file on the air", len(rows))
        return len(rows)

    def _settle_held_original(self, j: dict) -> bool:
        """A same-name swap (MKV to MKV, the subtitle clean-up) moves the
        original aside as ".<name>.original" just before it commits. A
        stop right there left it hidden for good (review 2026-12-09).
        The file's name back in place means the new file took it: the
        swap is done, the original goes where it was going (True). The
        name empty means the stop came between the two moves: the
        original goes back and the job runs again (False)."""
        src = j.get("src_path") or ""
        d, base = os.path.split(src)
        try:
            held = sorted(os.path.join(d, f) for f in os.listdir(d)
                          if f == f".{base}.original"
                          or (f.startswith(f".{base}.original") and f[len(base) + 10:].isdigit()))
        except OSError:
            return False
        if not held:
            return False
        if not os.path.exists(src):
            try:
                os.rename(held[-1], src)
                _log.info("interrupted swap: put the original back at %s", src)
            except OSError as e:
                _log.warning("interrupted swap: could not put %s back: %s", held[-1], e)
            return False
        import shutil
        try:
            from krevon.transcode_swap import settle_same_name
            settle_same_name(src, timing_kept=j.get("video_codec") in ("copy", "subtitles"),
                             db_path=self.db_path)
        except Exception as e:  # noqa: BLE001 — the next scan refreshes the details
            _log.info("interrupted swap: library row for %s not refreshed: %s", src, e)
        for h in held:
            try:
                if j.get("video_codec") == "subtitles":
                    from krevon.library_retire import trash_path
                    dest = trash_path(src)
                else:
                    from krevon.transcode_swap import _quarantine_path, _detect_media_root
                    dest = _quarantine_path(src, _detect_media_root(src))
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                shutil.move(h, dest)
                _log.info("interrupted swap: original %s set aside to %s", h, dest)
            except (OSError, shutil.Error) as e:
                _log.warning("interrupted swap: could not set aside %s: %s", h, e)
        return True

    def reset_stale_running(self) -> int:
        """Called at worker startup: if any job is in 'running' state
        from a previous process (master restart / deploy
        mid-transcode), flip it back to queued so the worker picks it
        up cleanly. Returns the count of resets.

        CRITICAL: a SIGKILLed ffmpeg leaves a half-written
        `.converted.<fmt>` behind, and the worker's pre-flight guard
        refuses to overwrite an existing output — so without deleting
        that partial here, every deploy-interrupted job would requeue
        and then immediately fail 'output already exists' forever.
        Delete the partial before requeuing."""
        with connect_db(self.db_path) as cx:
            cx.row_factory = sqlite3.Row
            cur = cx.cursor()
            stale = [dict(r) for r in cur.execute(
                "SELECT id, src_path, target_format, swap_after_done, started_at, video_codec "
                "FROM transcode_jobs WHERE state='running'").fetchall()]
            finished = []
            for j in stale:
                if j.get("swap_after_done") and (self._settle_held_original(j)
                                                 or self._settle_interrupted_swap(cx, j)):
                    finished.append(j["id"])
                partial = _converted_output_path(j["src_path"],
                                                 j["target_format"])
                # Only what this job wrote while it ran (written after it
                # started): a file of that name from before is another
                # job's, or someone's, and stays (review 2026-12-09).
                try:
                    if os.path.exists(partial):
                        if self._made_by(partial, j.get("started_at")):
                            os.remove(partial)
                            _log.info("removed interrupted partial %s "
                                      "(job %s)", partial, j["id"])
                        else:
                            _log.info("job %s: %s is older than the job; kept",
                                      j["id"], partial)
                except OSError as e:
                    _log.warning("could not remove partial %s: %s",
                                 partial, e)
                # The subtitle clean-up's work folder beside it (the
                # tracks it wrote; only the job's own files).
                work = partial + ".subs"
                if (os.path.isdir(work) and not os.path.islink(work)
                        and self._made_by(work, j.get("started_at"))):
                    import shutil
                    shutil.rmtree(work, ignore_errors=True)
            for job_id in finished:
                cur.execute("UPDATE transcode_jobs SET state='done', progress_pct=100, error=NULL "
                            "WHERE id=?", (job_id,))
            cur.execute(
                "UPDATE transcode_jobs SET state='queued', progress_pct=0, "
                "started_at=NULL WHERE state='running'"
            )
            n = cur.rowcount
            cx.commit()
            if n:
                _log.info("reset %d stale 'running' job(s) at startup", n)
            return n

    def _settle_interrupted_swap(self, cx, job: dict) -> bool:
        """A restart can stop a swap between its steps. A swap is committed
        when the library plays the new file and no longer the old one: then
        the old one is set aside in quarantine as the swap would have, and
        the job is done (True). Anything else is not a committed swap
        (False, the job runs again): with both names in the library (the
        new name arrived on its own while this one converted) nothing is
        touched; a file under the new name the library never took goes to
        .Trash, not away (it may be one dropped there during the encode).
        Review 2026-12-09: "committed" used to be only "the new name is in
        the library", and the other case was a hard delete."""
        src, fmt = job["src_path"], job["target_format"]
        final = os.path.splitext(src)[0] + "." + fmt
        if final == src:
            return False
        try:
            takes_new = cx.execute("SELECT 1 FROM library_entries WHERE realpath = ? LIMIT 1",
                                   (final,)).fetchone() is not None
            takes_old = cx.execute("SELECT 1 FROM library_entries WHERE realpath = ? LIMIT 1",
                                   (src,)).fetchone() is not None
        except sqlite3.Error:
            return False
        if takes_new and not takes_old and os.path.exists(final):
            if os.path.exists(src):
                from krevon.transcode_swap import _detect_media_root, _quarantine_path
                dest = _quarantine_path(src, _detect_media_root(src))
                try:
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    shutil.move(src, dest)
                    _log.info("finished an interrupted swap: %s set aside in %s", src, dest)
                except OSError as e:
                    _log.warning("could not set aside %s: %s", src, e)
            return True
        if takes_new:
            _log.info("interrupted swap of %s: %s is in the library on its own; both left as they are",
                      src, final)
            return False
        if os.path.exists(final) and job.get("started_at"):
            try:
                began = datetime.datetime.fromisoformat(job["started_at"]).replace(
                    tzinfo=datetime.timezone.utc).timestamp()
                if os.path.getmtime(final) >= began - 1:
                    from krevon import library_retire
                    dest = library_retire.trash_path(final)
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    shutil.move(final, dest)
                    _log.info("set %s aside in %s: an interrupted swap may have made it, "
                              "and the library never took it", final, dest)
            except (OSError, ValueError) as e:
                _log.warning("could not check %s: %s", final, e)
        return False

    def requeue_discarding_output(self, job_id: int) -> bool:
        """Operator 'Retry (discard partial)': delete the existing
        `.converted.<fmt>` (a partial left by a deploy-interrupted
        encode — the worker won't overwrite it, so a plain Retry just
        re-fails) then requeue. Distinct from requeue() because the
        SAME 'output already exists' error also happens for a GENUINE
        prior conversion the operator might want to keep — auto-
        deleting on every retry would be destructive, so this is an
        explicit, separate action."""
        job = self.get(job_id)
        if not job:
            return False
        out = _converted_output_path(job.get("src_path"),
                                     job.get("target_format"))
        try:
            if os.path.exists(out):
                os.remove(out)
                _log.info("discarded output %s before retry (job %s)",
                          out, job_id)
        except OSError as e:
            _log.warning("could not discard output %s: %s", out, e)
        return self.requeue(job_id)

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    def get_state(self, job_id: int) -> Optional[str]:
        """Fast single-column read of a job's state. Used by the worker
        to poll for in-flight cancels without pulling the full row."""
        with connect_db(self.db_path) as cx:
            cur = cx.cursor()
            cur.execute(
                "SELECT state FROM transcode_jobs WHERE id=?", (int(job_id),)
            )
            row = cur.fetchone()
            return row[0] if row else None

    def get(self, job_id: int) -> Optional[Dict[str, Any]]:
        with connect_db(self.db_path) as cx:
            cx.row_factory = sqlite3.Row
            cur = cx.cursor()
            cur.execute("SELECT * FROM transcode_jobs WHERE id=?", (int(job_id),))
            row = cur.fetchone()
            return dict(row) if row else None

    def list_jobs(
        self,
        *,
        states: Optional[List[str]] = None,
        limit: int = 200,
    ) -> List[Dict[str, Any]]:
        """List jobs newest-first. If ``states`` is given, restrict to
        those state values."""
        with connect_db(self.db_path) as cx:
            cx.row_factory = sqlite3.Row
            cur = cx.cursor()
            if states:
                placeholders = ",".join("?" for _ in states)
                cur.execute(
                    f"SELECT * FROM transcode_jobs WHERE state IN ({placeholders}) "
                    f"ORDER BY id DESC LIMIT ?",
                    (*states, int(limit)),
                )
            else:
                cur.execute(
                    "SELECT * FROM transcode_jobs ORDER BY id DESC LIMIT ?",
                    (int(limit),),
                )
            return [dict(r) for r in cur.fetchall()]

    def state_summary(self) -> Dict[str, int]:
        """Per-state counts, for the dashboard header."""
        with connect_db(self.db_path) as cx:
            cur = cx.cursor()
            cur.execute(
                "SELECT state, COUNT(*) FROM transcode_jobs GROUP BY state"
            )
            out = {s: 0 for s in VALID_STATES}
            for state, n in cur.fetchall():
                out[state] = int(n)
            return out

    # Only terminal states may be cleared — never queued/running
    # (deleting an in-flight job's row would orphan its ffmpeg).
    _CLEARABLE = ("done", "failed", "cancelled")

    def clear_jobs(self, states: List[str]) -> int:
        """Delete history rows in the given terminal states. Ignores
        anything not in _CLEARABLE so an accidental 'running' can't
        nuke a live job. Returns rows deleted."""
        wanted = [s for s in states if s in self._CLEARABLE]
        if not wanted:
            return 0
        qmarks = ",".join("?" * len(wanted))
        with connect_db(self.db_path) as cx:
            cur = cx.cursor()
            cur.execute(
                f"DELETE FROM transcode_jobs WHERE state IN ({qmarks})",
                wanted)
            n = cur.rowcount
            cx.commit()
            if n:
                _log.info("cleared %d transcode job(s) in states %s",
                          n, wanted)
            return n

    def active_for_src(self, src_path: str) -> Optional[Dict[str, Any]]:
        """If a job for this src is queued or running, return it.
        Lets the API reject duplicate enqueues."""
        with connect_db(self.db_path) as cx:
            cx.row_factory = sqlite3.Row
            cur = cx.cursor()
            cur.execute(
                "SELECT * FROM transcode_jobs WHERE src_path=? "
                "AND state IN ('queued','running') ORDER BY id DESC LIMIT 1",
                (src_path,),
            )
            row = cur.fetchone()
            return dict(row) if row else None
