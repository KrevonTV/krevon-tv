"""Transcode background worker.

Single thread, serial queue. On startup, resets any stale 'running'
job rows (master restart safety), then loops:

  1. claim next queued job (atomic state flip → running)
  2. probe source duration (for progress %)
  3. invoke ffmpeg with `-progress pipe:1`, parse out_time_us
  4. update job row's progress_pct as ffmpeg emits lines
  5. on exit: mark done (if ok + output file exists) or failed
  6. sleep briefly, loop

Started from FastAPI's @app.on_event('startup'). Daemon thread so it
dies cleanly with the process. No-op on player roles (worker only
runs on master / standalone).

Output path is ``<src basename>.converted.<target_ext>`` in the
source dir. Phase 0 never overwrites — that's Phase 1's swap-in
workflow.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import threading
import time
from typing import Optional

from krevon.station_manager import StationManager
from krevon.transcode_io import TranscodeIO

_log = logging.getLogger("Krevon.transcode_worker")

# Polling cadence when the queue is empty. Short enough that admin UI
# "Enqueue" → job-starts feels instant; long enough that the worker
# thread isn't a hot spinner.
_IDLE_POLL_SECONDS = 2.0

# Progress update throttle — write to DB at most once per N seconds.
# ffmpeg `-progress pipe:1` emits every ~0.5s; we don't need that
# resolution in the DB and it'd thrash the row.
_PROGRESS_THROTTLE_S = 2.0

# Stall watchdog: a healthy ffmpeg emits `-progress pipe:1` lines every
# ~0.5s. If it produces NO output for this long it's hung (bad file,
# dead source mount, pipe deadlock) — kill it so the single serial
# worker can't wedge the whole queue forever. Generous enough to ride
# out slow NFS opens / large-file probes; we deliberately do NOT cap
# total runtime so a legitimately slow CPU encode isn't killed.
_FFMPEG_STALL_TIMEOUT_S = 180.0


_worker_thread: Optional[threading.Thread] = None
_shutdown = threading.Event()


def start_worker() -> bool:
    """Idempotent. Spawns the background thread if not already running.
    Returns True if a new thread was started, False if one was already
    alive. Master/standalone only."""
    global _worker_thread

    try:
        role = StationManager().server_conf.get("role")
    except Exception:
        role = None
    if role not in ("master", "standalone", None):
        _log.info("transcode worker: skipping on role=%s", role)
        return False

    if _worker_thread and _worker_thread.is_alive():
        return False

    try:
        TranscodeIO().reset_stale_running()
        TranscodeIO().requeue_airing_failures()
        TranscodeIO().recheck_waiting()
        TranscodeIO().remove_copies_of_failed_swaps()
    except Exception as e:  # noqa: BLE001
        _log.warning("reset_stale_running failed: %s", e)

    _shutdown.clear()
    _worker_thread = threading.Thread(
        target=_run_loop,
        name="transcode-worker",
        daemon=True,
    )
    _worker_thread.start()
    _log.info("transcode worker started")
    return True


def stop_worker() -> None:
    """Signal the loop to exit. Doesn't kill the in-flight ffmpeg —
    that finishes naturally."""
    _shutdown.set()


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------


def _run_loop() -> None:
    io = TranscodeIO()
    last_sweep = 0.0
    while not _shutdown.is_set():
        # Converted clips' originals kept a day: to the quarantine when
        # due (looked at every ten minutes).
        if time.monotonic() - last_sweep >= 600:
            last_sweep = time.monotonic()
            try:
                from krevon import transcode_kept
                transcode_kept.sweep()
            except Exception as e:  # noqa: BLE001
                _log.debug("kept originals sweep failed: %s", e)
            try:
                _sweep_ready(io)
            except Exception as e:  # noqa: BLE001
                _log.debug("ready copies sweep failed: %s", e)
        try:
            job = io.claim_next_queued()
        except Exception as e:  # noqa: BLE001
            _log.exception("claim_next_queued failed: %s", e)
            time.sleep(_IDLE_POLL_SECONDS)
            continue

        if job is None:
            time.sleep(_IDLE_POLL_SECONDS)
            continue

        try:
            _process_job(io, job)
        except Exception as e:  # noqa: BLE001
            _log.exception("transcode job %s crashed: %s", job["id"], e)
            try:
                io.mark_failed(job["id"], f"worker crashed: {e!r}")
            except Exception:
                pass


def _process_job(io: TranscodeIO, job: dict) -> None:
    """Run one job end-to-end. Updates state via the IO layer."""
    job_id = int(job["id"])
    src = job["src_path"]
    fmt = job["target_format"]

    if not os.path.isfile(src):
        io.mark_failed(job_id, f"source file does not exist: {src}")
        return
    settle_automatic(io, job)

    # A file on the air can't be swapped: wait for its block to end
    # rather than copy it now and fail at the swap. A short clip (a bump,
    # a commercial) is in nearly every block, so it would wait for ever:
    # it is swapped at once and its original kept a day (transcode_kept).
    from krevon import transcode_kept
    duration = _probe_duration_seconds(src)
    short = transcode_kept.is_short(duration)
    if short and int(job.get("swap_after_done") or 0):
        # A new file of the same name (MKV to MKV, the subtitle clean-up)
        # takes the original's place: it can't be kept there a day, so a
        # TV reading it now would get the new file's bytes mid-stream.
        # It waits for the air like any other (review 2026-12-09).
        from krevon.transcode_swap import _compute_final_realpath
        if _compute_final_realpath(src, _output_path_for(src, fmt)) == src:
            short = False
    if int(job.get("swap_after_done") or 0) and not short and _wait_if_on_the_air(io, job_id, src):
        return

    out_path = _output_path_for(src, fmt)
    if int(job.get("swap_after_done") or 0) and _ready_copy(job_id, src, out_path):
        # Copied earlier; only the swap waited for the air (review
        # 2026-12-09: the copy was thrown away and made again each time,
        # hours for a re-encode, and a busy file could loop for ever).
        _log.info("transcode job %s: copy already made, swapping %s", job_id, out_path)
        return _run_and_swap(io, job, job_id, src, out_path, [], duration, short,
                             copied=True)
    if int(job.get("swap_after_done") or 0):
        from krevon.transcode_swap import _compute_final_realpath
        final = _compute_final_realpath(src, out_path)
        if final != src and os.path.exists(final):
            io.mark_failed(job_id, f"{os.path.basename(final)} is already there, so this file "
                                   "is probably a duplicate of it; nothing was converted")
            return
    if os.path.exists(out_path):
        # Don't silently overwrite — fail and let operator decide.
        io.mark_failed(job_id, f"output already exists: {out_path}")
        return

    if duration is not None:
        io.update_progress(job_id, 0.0, duration_s=duration)

    subtitles = job.get("video_codec") == SUBTITLES
    if subtitles:
        # The subtitle clean-up (krevon/subtitle_cleanup.py): each SRT
        # track with text kept as web code, written plain, then the file
        # copied with those tracks in their place.
        from krevon import subtitle_cleanup
        work = out_path + ".subs"
        try:
            replaced = subtitle_cleanup.prepare_tracks(src, work)
        except Exception as e:  # noqa: BLE001
            shutil.rmtree(work, ignore_errors=True)
            io.mark_failed(job_id, f"couldn't read the subtitles: {e!r}")
            return
        if not replaced:
            shutil.rmtree(work, ignore_errors=True)
            subtitle_cleanup.get_check().forget(src)
            io.mark_done(job_id, src)
            _log.info("transcode job %s: no subtitle text to clean in %s", job_id, src)
            return
        cmd = subtitle_cleanup.build_command(src, out_path, replaced,
                                             int(job.get("nice_level") or 19))
        try:
            return _run_and_swap(io, job, job_id, src, out_path, cmd, duration, short)
        finally:
            shutil.rmtree(work, ignore_errors=True)
            subtitle_cleanup.get_check().forget(src)

    cmd = _build_ffmpeg_cmd(src, out_path, job)
    return _run_and_swap(io, job, job_id, src, out_path, cmd, duration, short)


def _run_and_swap(io: TranscodeIO, job: dict, job_id: int, src: str, out_path: str,
                  cmd: list, duration: Optional[float], short: bool,
                  copied: bool = False) -> None:
    """Run the job's ffmpeg, then swap the result in when asked. `copied`:
    the copy was made by an earlier run (_ready_copy); only swap."""
    if copied:
        return _swap_step(io, job, job_id, src, out_path, short)
    _log.info("transcode job %s: %s -> %s", job_id, src, out_path)

    try:
        rc, err, cancelled = _run_ffmpeg_with_progress(
            cmd,
            duration,
            lambda pct: io.update_progress(job_id, pct),
            cancel_check=lambda: io.get_state(job_id) == "cancelled",
        )
    except Exception as e:  # noqa: BLE001
        # Try to clean up a partial output so a retry can re-create
        _cleanup_partial(out_path)
        io.mark_failed(job_id, f"ffmpeg exec failed: {e!r}")
        return

    if cancelled:
        # Operator hit cancel mid-encode — partial output is garbage.
        # Leave the row's state='cancelled' as the cancel() call set it.
        _cleanup_partial(out_path)
        _log.info("transcode job %s cancelled mid-run; partial output removed", job_id)
        return

    if rc != 0:
        _cleanup_partial(out_path)
        io.mark_failed(job_id, err or f"ffmpeg exit {rc}")
        return

    if not (os.path.isfile(out_path) and os.path.getsize(out_path) > 0):
        io.mark_failed(job_id, "output file missing or empty after ffmpeg exit 0")
        return
    return _swap_step(io, job, job_id, src, out_path, short)


def _swap_step(io: TranscodeIO, job: dict, job_id: int, src: str, out_path: str,
               short: bool) -> None:
    """The copy is made: swap it in when the job asks, else it's done."""

    # Encode finished successfully. If the job asked for the in-place
    # library swap, do it now. Failures here mark the job 'failed' even
    # though the encode is done — operator can inspect the error and
    # decide whether to re-run swap or accept the .converted sibling.
    if int(job.get("swap_after_done") or 0):
        try:
            from krevon.transcode_swap import swap_in_transcoded
            swap_summary = swap_in_transcoded(
                source_realpath=src,
                converted_realpath=out_path,
                # A copy keeps every timestamp: the file's chapters, break
                # points and segments still hold, so they follow it.
                timing_kept=(job.get("video_codec") in (COPY, SUBTITLES)),
                keep_original=short,
                # The subtitle clean-up's original goes to media/.Trash.
                original_to_trash=(job.get("video_codec") == SUBTITLES),
            )
            _log.info("swap-in completed for job %s: %s", job_id, swap_summary)
            try:
                from krevon.library_io import apply_episode_still_moves
                from krevon.station_manager import StationManager
                apply_episode_still_moves(StationManager().server_conf["db_path"])
            except Exception as e:  # noqa: BLE001 — server start or the next look moves it
                _log.info("episode still for job %s not moved yet: %s", job_id, e)
            if job.get("video_codec") not in (COPY, SUBTITLES):
                # A re-encode's chapters were dropped by the swap, to be
                # found again on the new file: find them now (the next
                # library pass's catch-up takes it if this is cut off).
                try:
                    from krevon import chapter_worker
                    chapter_worker.derive_soon(swap_summary.get("new_realpath") or src)
                except Exception as e:  # noqa: BLE001
                    _log.info("chapters for job %s left to the catch-up: %s", job_id, e)
            # Track the FINAL (post-swap) path as the canonical output.
            io.mark_done(job_id, swap_summary.get("new_realpath") or out_path)
        except Exception as e:  # noqa: BLE001
            from krevon.transcode_swap import SwapCurrentlyAiring, SwapTargetConflict
            if isinstance(e, SwapTargetConflict):
                _cleanup_partial(out_path)          # nothing left behind
                io.mark_failed(job_id, f"a file of the new name is already there; the copy "
                                       f"was removed ({e})")
                return
            if isinstance(e, SwapCurrentlyAiring):
                # A block with this file began during the copy: keep the
                # copy and come back after it for the swap only.
                _note_ready(job_id, src, out_path)
                if not _wait_if_on_the_air(io, job_id, src):
                    import datetime as _dt
                    io.defer(job_id, _dt.datetime.now().isoformat(sep=" ", timespec="seconds"),
                             "the file was on the air; trying again")
                return
            _log.exception("swap-in failed for job %s: %s", job_id, e)
            io.mark_failed(job_id, f"encode ok; swap-in failed: {e!r}")
        return

    io.mark_done(job_id, out_path)
    _log.info("transcode job %s done -> %s", job_id, out_path)


def _wait_if_on_the_air(io: TranscodeIO, job_id: int, src: str) -> bool:
    """Defer the job to the end of the block airing its file. True if it
    was deferred."""
    try:
        from krevon.transcode_swap import on_the_air_until
        airing = on_the_air_until(src)
    except Exception as e:  # noqa: BLE001 — the swap's own check still guards
        _log.debug("on-the-air check failed for %s: %s", src, e)
        return False
    if not airing:
        return False
    station, until = airing
    io.defer(job_id, until, f"waiting: on the air on {station} until {until[11:16]}")
    _log.info("transcode job %s waits until %s (%s is on the air on %s)",
              job_id, until, os.path.basename(src), station)
    return True


def _output_path_for(src: str, target_format: str) -> str:
    base = os.path.splitext(src)[0]
    return f"{base}.converted.{target_format}"


# "Copy" in the Convert tab: the same streams in a new container, no
# re-encode (2026-12-07). Lossless and quick (disk speed), so a whole
# library can be rewrapped. MP4 to MKV is the use: an MP4 keeps its index
# in one block (often at the end, up to ~20 MB for an hour of video) that a
# player must fetch whole before the first frame, slow on a phone or a
# remote link; an MKV's index is a few kilobytes.
COPY = "copy"
# The page's first choice: a copy when the picture is already H.264 or
# H.265, a re-encode with this server's encoder when it isn't
# (settle_automatic).
AUTO = "auto"
# The subtitle clean-up (krevon/subtitle_cleanup.SUBTITLES).
SUBTITLES = "subtitles"

# Subtitle codecs that are pictures (no text to turn into MP4's mov_text).
_IMAGE_SUBS = {"hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub"}


def _probe_streams(path: str) -> Optional[list]:
    """ffprobe's streams: [{index, codec_type, codec_name, attached_pic}].
    None when ffprobe is missing or fails."""
    if not shutil.which("ffprobe"):
        return None
    try:
        import json as _json
        out = subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries",
             "stream=index,codec_type,codec_name:stream_disposition=attached_pic",
             "-of", "json", path],
            stderr=subprocess.DEVNULL, timeout=30,
        )
        streams = _json.loads(out.decode("utf-8")).get("streams") or []
        return [{
            "index": int(st["index"]),
            "codec_type": st.get("codec_type") or "",
            "codec_name": st.get("codec_name") or "",
            "attached_pic": bool((st.get("disposition") or {}).get("attached_pic")),
        } for st in streams]
    except (subprocess.SubprocessError, ValueError, OSError, KeyError):
        return None


def _stream_plan(streams: list, fmt: str) -> tuple:
    """Which streams go into the new file and what each subtitle track
    becomes: (the -map arguments, one codec per mapped subtitle track).
    The video (not a cover picture), every audio track, the subtitles.
    MP4's text subtitles (mov_text) become SRT in an MKV, which can't
    hold them; text subtitles become mov_text in an MP4, where picture
    subtitles have no place. Data tracks (timecodes, chapter text) are
    left behind."""
    maps: list = []
    sub_codecs: list = []
    for st in streams:
        kind, idx = st["codec_type"], st["index"]
        if kind == "video" and not st["attached_pic"]:
            maps += ["-map", f"0:{idx}"]
        elif kind == "audio":
            maps += ["-map", f"0:{idx}"]
        elif kind == "subtitle":
            name = st["codec_name"]
            if fmt == "mkv":
                sub_codecs.append("srt" if name == "mov_text" else "copy")
            else:
                if name in _IMAGE_SUBS:
                    continue
                sub_codecs.append("copy" if name == "mov_text" else "mov_text")
            maps += ["-map", f"0:{idx}"]
    return maps, sub_codecs


def _subtitle_args(sub_codecs: list) -> list:
    """-c:s copy, and its own codec for each track that can't be copied."""
    args = ["-c:s", "copy"]
    for n, codec in enumerate(sub_codecs):
        if codec != "copy":
            args += [f"-c:s:{n}", codec]
    return args


def copy_stream_args(streams: Optional[list], fmt: str) -> list:
    """The -map/-c arguments that copy every stream the target can hold
    (_stream_plan)."""
    if streams is None:
        return ["-map", "0:V", "-map", "0:a?", "-map", "0:s?", "-c", "copy"]
    maps, sub_codecs = _stream_plan(streams, fmt)
    args = maps + ["-c", "copy"]
    for n, codec in enumerate(sub_codecs):
        if codec != "copy":
            args += [f"-c:s:{n}", codec]
    return args


# Video that is kept as it is by the Automatic choice: what every
# player and the web player's copy path take without a re-encode.
_KEPT_VIDEO = {"h264", "hevc"}
# Sound an MP4 holds and players read from it. An MKV holds any.
_MP4_SOUND = {"aac", "ac3", "eac3", "mp3", "alac"}


def kept_as_it_is(streams: Optional[list], fmt: str) -> bool:
    """Automatic: is this file only given a new container? Yes when its
    picture is already H.264 or H.265 (and, for an MP4, its sound is a
    kind an MP4 holds). A re-encode of such a file makes it larger and
    worse: 2026-12-26, a library's MP4s sent to MKV through the GPU
    encoder came out near three times their size."""
    if not streams:
        return False
    video = [st for st in streams
             if st["codec_type"] == "video" and not st["attached_pic"]]
    if not video or any(st["codec_name"] not in _KEPT_VIDEO for st in video):
        return False
    if fmt == "mp4":
        return all(st["codec_name"] in _MP4_SOUND for st in streams
                   if st["codec_type"] == "audio")
    return True


def settle_automatic(io: TranscodeIO, job: dict) -> None:
    """An Automatic job is told what it is when it starts: a copy, or a
    re-encode with this server's encoder. The job says so from then on,
    in the list and to the swap."""
    if job.get("video_codec") != AUTO:
        return
    from krevon import video_encoder
    if kept_as_it_is(_probe_streams(job["src_path"]), job["target_format"]):
        job["video_codec"], job["audio_codec"] = COPY, COPY
    else:
        job["video_codec"] = video_encoder.configured_encoder()
        job["audio_codec"] = "aac"
    io.set_codecs(int(job["id"]), job["video_codec"], job["audio_codec"])


def _build_copy_cmd(src: str, out_path: str, job: dict) -> list:
    from krevon.low_priority import nice_prefix
    nice_level = int(job.get("nice_level") if job.get("nice_level") is not None else 19)
    fmt = job["target_format"]
    cmd = list(nice_prefix(nice_level)) + [
        "ffmpeg", "-nostdin", "-hide_banner", "-y",
        "-i", src,
        *copy_stream_args(_probe_streams(src), fmt),
    ]
    if fmt == "mp4":
        cmd += ["-movflags", "+faststart"]
    cmd += ["-progress", "pipe:1", "-loglevel", "error", out_path]
    return cmd


def _probe_duration_seconds(path: str) -> Optional[float]:
    """ffprobe → format.duration in seconds. None on failure."""
    if not shutil.which("ffprobe"):
        return None
    try:
        out = subprocess.check_output(
            [
                "ffprobe", "-v", "error", "-show_entries", "format=duration",
                "-of", "default=nw=1:nk=1", path,
            ],
            stderr=subprocess.DEVNULL,
            timeout=30,
        ).decode("utf-8").strip()
        return float(out) if out else None
    except (subprocess.SubprocessError, ValueError, OSError):
        return None


def _build_ffmpeg_cmd(src: str, out_path: str, job: dict) -> list:
    """Build the ffmpeg argv. Mostly defaults; the per-job overrides
    are video_codec / audio_codec / crf / preset / threads / nice_level.

    CPU throttling
    --------------
    Two levers, applied together (the admin UI's "Low/Medium/High"
    presets translate to combinations of these):
      * ``nice_level`` (0..19): wraps ffmpeg in ``nice -n N`` so the
        kernel hands CPU to anything else that wants it first. nice
        19 lets the encode peak when the box is idle but yields
        instantly when Plex / shares / sync activity needs cycles.
      * ``threads`` (0 = unlimited): ffmpeg's ``-threads N`` flag
        caps the worker pool. Setting threads=4 on an 8-thread NAS
        leaves half the box free for other duties even when idle.

    Subtitle handling (_stream_plan): every subtitle track stays a
    track of its own, one a viewer turns on and off.
      * MKV: copied as they are (PGS, SRT, ASS); an MP4's text track
        (mov_text) becomes SRT.
      * MP4: text tracks become MP4's text track; picture subtitles
        (PGS and the like) are left out, an MP4 has no place for them.
    """
    if job.get("video_codec") == COPY:
        return _build_copy_cmd(src, out_path, job)
    fmt = job["target_format"]
    vcodec = job["video_codec"] or "libx264"
    acodec = job["audio_codec"] or "aac"
    crf = int(job["crf"] or 20)
    preset = job["preset"] or "medium"
    threads = int(job.get("threads") or 0)
    nice_level = int(job.get("nice_level") if job.get("nice_level") is not None else 19)

    # Prefix with `nice -n N` when nice is available + level > 0. On
    # platforms without nice (Windows dev hosts), fall through and
    # rely on ffmpeg's default scheduling.
    from krevon.low_priority import nice_prefix
    prefix: list = nice_prefix(nice_level)

    # Video encoder args. NVENC (h264_nvenc / hevc_nvenc) speaks a different
    # dialect than x264/x265: -cq instead of -crf, and p1..p7 instead of the
    # named speed presets. Translate so the operator can pick GPU encoding
    # from the Convert UI. If an NVENC codec is requested on a host without a
    # working GPU (CPU-only master / NAS failback), fall back to libx264 so
    # the job still runs instead of erroring out.
    from krevon import video_encoder as _venc
    if _venc.is_hardware(vcodec) and not _venc._hw_encoder_functional(vcodec):
        _log.warning("transcode: %s requested but GPU not usable on this host; "
                     "falling back to %s", vcodec, _venc.CPU_ENCODER)
        vcodec = _venc.CPU_ENCODER
    if _venc.is_nvenc(vcodec):
        # Not beside a transcription that is computing (krevon/gpu_gate.py):
        # a conversion that starts then is made on the CPU.
        from krevon import gpu_gate
        if not gpu_gate.encode_on_gpu("a conversion"):
            vcodec = _venc.CPU_ENCODER
    if _venc.is_nvenc(vcodec):
        vargs = ["-c:v", vcodec, "-rc", "vbr", "-cq", str(crf), "-b:v", "0",
                 "-preset", _venc.x264_preset_to_nvenc(preset), "-pix_fmt", "yuv420p"]
    elif _venc.is_hardware(vcodec):
        # VideoToolbox, AMF, Media Foundation: their own dialects.
        vargs = _venc.video_codec_args(encoder=vcodec, crf=crf, preset=preset,
                                       profile=None, level=None)
    else:
        vargs = ["-c:v", vcodec, "-crf", str(crf), "-preset", preset]

    # The streams the target can hold, each subtitle track as a kind it
    # can hold. "-map 0 -c:s copy" sent an MP4's text subtitles into an
    # MKV as they were, which an MKV refuses ("Subtitle codec 94213 is
    # not supported": every MP4 with subtitles failed, 2026-12-26), and
    # sent a cover picture to the video encoder, which refuses it too.
    streams = _probe_streams(src)
    if streams is None:
        maps = ["-map", "0"]
        subs = ["-c:s", "copy" if fmt == "mkv" else "mov_text"]
    else:
        maps, sub_codecs = _stream_plan(streams, fmt)
        subs = _subtitle_args(sub_codecs)
    cmd = list(prefix) + [
        "ffmpeg", "-nostdin", "-hide_banner", "-y",
        "-i", src,
        *maps,
        *vargs,
        "-c:a", acodec, "-b:a", "192k",
    ]
    if threads > 0:
        cmd += ["-threads", str(threads)]
    cmd += subs
    if fmt == "mp4":
        cmd += ["-movflags", "+faststart"]
    cmd += [
        # Progress to stdout in machine-readable form
        "-progress", "pipe:1",
        # Suppress everything except errors on stderr so our parser
        # has a clean stream + error capture stays useful
        "-loglevel", "error",
        out_path,
    ]
    return cmd


def _run_ffmpeg_with_progress(
    cmd: list,
    duration_s: Optional[float],
    on_progress,
    cancel_check=None,
):
    """Run ffmpeg, parse `-progress pipe:1` lines for `out_time_us`,
    call ``on_progress(pct)`` as the value crosses 0.5%-resolution
    boundaries. Periodically calls ``cancel_check()`` — if it returns
    True, SIGTERMs ffmpeg (escalates to SIGKILL after a grace window).

    Returns ``(returncode, stderr_text, cancelled)``.
    """
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=1,
        text=True,
    )

    last_pct = 0.0
    last_write = 0.0
    last_cancel_check = 0.0
    cancelled = False
    stalled = False

    # Stall watchdog: kill ffmpeg if it stops producing output for
    # _FFMPEG_STALL_TIMEOUT_S. The `for line in proc.stdout` iterator
    # below blocks indefinitely on a hung ffmpeg (and cancel_check only
    # runs when a line arrives), so without this a single hung encode
    # wedges the serial worker — and the whole queue — forever.
    _activity = [time.monotonic()]
    _watch_stop = threading.Event()

    def _watchdog():
        nonlocal stalled
        while not _watch_stop.wait(5.0):
            if (time.monotonic() - _activity[0]) > _FFMPEG_STALL_TIMEOUT_S:
                stalled = True
                _log.warning(
                    "ffmpeg produced no output for %.0fs — killing as stalled",
                    _FFMPEG_STALL_TIMEOUT_S,
                )
                try:
                    proc.kill()
                except Exception:
                    pass
                return

    _wd = threading.Thread(target=_watchdog, name="ffmpeg-stall-watchdog",
                           daemon=True)
    _wd.start()

    # Drain stderr CONCURRENTLY. It was only read after exit, so a
    # warning-heavy/failing encode filled the ~64KB pipe, ffmpeg blocked
    # on the write, progress stopped, and the stall watchdog killed a
    # perfectly recoverable encode with a misleading 'stalled' error.
    _err_chunks: list = []

    def _drain_stderr():
        try:
            assert proc.stderr is not None
            for eline in proc.stderr:
                if len(_err_chunks) < 400:   # cap memory; head is what matters
                    _err_chunks.append(eline)
        except Exception:
            pass

    _err_t = threading.Thread(target=_drain_stderr,
                              name="ffmpeg-stderr-drain", daemon=True)
    _err_t.start()

    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            if _shutdown.is_set():
                # process-level shutdown — let ffmpeg finish; Phase 1
                # adds SIGTERM-on-cancel
                break
            now = time.monotonic()
            _activity[0] = now
            # Poll cancel status at most every ~2s. ffmpeg emits many
            # progress lines per second; we don't want to hammer SQLite.
            if cancel_check is not None and (now - last_cancel_check) >= 2.0:
                last_cancel_check = now
                try:
                    if cancel_check():
                        cancelled = True
                        _log.info("ffmpeg cancel detected — sending SIGTERM")
                        try:
                            proc.terminate()
                        except Exception:
                            pass
                        break
                except Exception:
                    pass
            line = line.strip()
            if not line.startswith("out_time_us=") or not duration_s:
                continue
            try:
                us = int(line.split("=", 1)[1])
            except (ValueError, IndexError):
                continue
            t = us / 1_000_000.0
            pct = max(0.0, min(99.5, (t / duration_s) * 100.0))
            if pct - last_pct >= 0.5 and (now - last_write) >= _PROGRESS_THROTTLE_S:
                try:
                    on_progress(round(pct, 1))
                except Exception:
                    pass
                last_pct = pct
                last_write = now
    finally:
        # Loop exited (EOF / break / stall-kill) — stop the watchdog.
        _watch_stop.set()
        try:
            proc.stdout.close()  # type: ignore[union-attr]
        except Exception:
            pass

    if cancelled:
        # Give ffmpeg a few seconds to flush + exit on SIGTERM; SIGKILL
        # if it ignores us. (libx264 normally exits within ~1s.)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            _log.warning("ffmpeg did not exit on SIGTERM; sending SIGKILL")
            try:
                proc.kill()
            except Exception:
                pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
    else:
        # Bounded — if ffmpeg closed stdout but won't exit (and the
        # watchdog hasn't already killed it), don't block the worker
        # forever.
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            _log.warning("ffmpeg stdout closed but process didn't exit — killing")
            try:
                proc.kill()
            except Exception:
                pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass

    # stderr was drained concurrently (see _drain_stderr above); give the
    # reader a moment to flush the tail, then collect.
    try:
        _err_t.join(timeout=5)
    except Exception:
        pass
    err = "".join(_err_chunks)
    try:
        proc.stderr.close()  # type: ignore[union-attr]
    except Exception:
        pass
    if stalled:
        stall_msg = (f"ffmpeg stalled — no output for "
                     f"{_FFMPEG_STALL_TIMEOUT_S:.0f}s; killed by watchdog")
        err = f"{stall_msg}: {err}".strip() if err else stall_msg
    return proc.returncode, err.strip(), cancelled


READY_PATH = os.path.join("runtime", "transcode_ready.json")


def _stat_key(path: str):
    st = os.stat(path)
    return [st.st_size, int(st.st_mtime)]


def _read_ready() -> dict:
    try:
        with open(READY_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_ready(data: dict) -> None:
    os.makedirs(os.path.dirname(READY_PATH), exist_ok=True)
    tmp = READY_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, READY_PATH)


def _note_ready(job_id: int, src: str, out_path: str) -> None:
    """A finished copy whose swap waits for the air (runtime/
    transcode_ready.json): the job's next run only swaps."""
    try:
        data = _read_ready()
        data[str(job_id)] = {"src": src, "out": out_path, "src_stat": _stat_key(src),
                             "out_stat": _stat_key(out_path)}
        _write_ready(data)
    except OSError as e:
        _log.info("could not note job %s's copy as ready (%s); it is made again", job_id, e)
        _cleanup_partial(out_path)


def _ready_copy(job_id: int, src: str, out_path: str) -> bool:
    """The copy noted for this job is still there and still of this
    source as it is now (neither changed since)."""
    rec = _read_ready().get(str(job_id))
    if not rec or rec.get("src") != src or rec.get("out") != out_path:
        return False
    try:
        return (_stat_key(src) == rec.get("src_stat")
                and _stat_key(out_path) == rec.get("out_stat"))
    except OSError:
        return False


def _sweep_ready(io: TranscodeIO) -> None:
    """Forget ready copies whose job is no longer waiting (done, failed,
    cancelled, removed); a copy never swapped is removed with it (it is
    the job's own output, never media)."""
    data = _read_ready()
    if not data:
        return
    keep = {}
    for jid, rec in data.items():
        try:
            state = io.get_state(int(jid))
        except (TypeError, ValueError):
            state = None
        if state in ("queued", "running"):
            keep[jid] = rec
            continue
        out = rec.get("out") or ""
        if state != "done" and out and os.path.isfile(out):
            try:
                if _stat_key(out) == rec.get("out_stat"):
                    _cleanup_partial(out)
            except OSError:
                pass
    if keep != data:
        _write_ready(keep)


def _cleanup_partial(out_path: str) -> None:
    try:
        if os.path.exists(out_path):
            os.remove(out_path)
    except OSError as e:
        _log.warning("could not remove partial output %s: %s", out_path, e)
