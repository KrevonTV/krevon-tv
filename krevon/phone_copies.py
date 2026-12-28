"""Phone copies: a library file made smaller to download to a phone.

The phone app offers two downloads of an episode or a movie: the file as
it is, or a copy made for the phone. This makes the copy: one ffmpeg run
per file and height, an MP4 (H.264 with the server's encoder, AAC
stereo, the index at the front), the household's preferred audio
language, and the text subtitles (the file's own and the ones beside it)
as MP4 text tracks. Image subtitles (Blu-ray, DVD) are left out: they
would have to be burnt in.

Copies are made one at a time, in the order asked for, under
runtime/phone_copies; one already made is handed out again. A copy no
phone has fetched for 14 days is deleted (checked whenever one is asked
for). A phone asks for a few at a time (a whole season waits on the
phone, not here), can see how many are ahead of its copy, and can call
one off (removed from the queue, or its ffmpeg stopped).

The quality is the phone's, not the TVs' streams': a phone's screen
needs far fewer bits (720p at CRF 23 under 2.5 Mbps, against the
streams' CRF 20 under 6 Mbps), and a smaller file is made and fetched
sooner.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from krevon import web_hls
from krevon.video_encoder import video_codec_args

_log = logging.getLogger("Krevon.phone_copies")

ROOT = "runtime/phone_copies"
KEEP_UNUSED_SECONDS = 14 * 24 * 3600
# The heights a phone may ask for (web_hls's ladder, up to 1080p).
HEIGHTS = (1080, 720, 480, 360)
# Sidecar formats ffmpeg reads as subtitle input.
_SIDECAR_SUB_EXTS = (".srt", ".vtt", ".ass", ".ssa")


@dataclass
class Copy:
    entry_uuid: str
    height: int
    path: str
    state: str = "queued"          # queued, making, ready, failed
    progress: float = 0.0          # 0..1 while making
    error: Optional[str] = None
    asked_at: float = field(default_factory=time.time)
    ahead: int = 0                 # copies to be made before it (queued)
    _proc: Optional[subprocess.Popen] = field(default=None, repr=False, compare=False)
    _cancelled: bool = field(default=False, repr=False, compare=False)

    def as_dict(self) -> Dict[str, object]:
        out: Dict[str, object] = {
            "state": self.state,
            "height": self.height,
            "progress": round(self.progress, 3),
        }
        if self.state == "queued":
            out["ahead"] = self.ahead
        if self.state == "ready":
            try:
                out["size"] = os.path.getsize(self.path)
            except OSError:
                pass
        if self.error:
            out["error"] = self.error
        return out


# MP4 keeps a track's language as a three-letter code; a two-letter one
# (a sidecar named Show.fr.srt) or a name is dropped unless turned into one.
_THREE_LETTER = {
    "en": "eng", "english": "eng", "fr": "fra", "fre": "fra", "french": "fra",
    "es": "spa", "spanish": "spa", "de": "deu", "ger": "deu", "german": "deu",
    "it": "ita", "italian": "ita", "pt": "por", "portuguese": "por",
    "ja": "jpn", "japanese": "jpn", "ko": "kor", "korean": "kor",
    "zh": "zho", "chi": "zho", "chinese": "zho", "ru": "rus", "russian": "rus",
    "ar": "ara", "arabic": "ara", "nl": "nld", "dut": "nld", "dutch": "nld",
    "sv": "swe", "swedish": "swe", "da": "dan", "danish": "dan",
    "no": "nor", "norwegian": "nor", "fi": "fin", "finnish": "fin",
    "pl": "pol", "polish": "pol",
}


def mp4_language(lang: str) -> str:
    """The language as MP4 keeps it ("" when unknown)."""
    lang = (lang or "").strip().lower()
    if lang in _THREE_LETTER:
        return _THREE_LETTER[lang]
    return lang if len(lang) == 3 and lang.isalpha() else ""


def pick_height(asked: int, source_height: Optional[int]) -> int:
    """The copy's height: the nearest offered height at or below the
    one asked for, and never above the source (a copy is never made
    bigger; a source under 360p keeps its own height)."""
    candidates = [h for h in HEIGHTS if h <= asked] or [HEIGHTS[-1]]
    if source_height:
        fit = [h for h in candidates if h <= source_height]
        if fit:
            return fit[0]
        return max(2, source_height - source_height % 2)
    return candidates[0]


@dataclass(frozen=True)
class PhoneQuality:
    height: int
    crf: int
    maxrate_kbps: int
    audio_kbps: int
    preset: str = "veryfast"

    @property
    def kbps(self) -> int:
        """The most a second of the copy takes (video cap and audio)."""
        return self.maxrate_kbps + self.audio_kbps


PHONE_LADDER = (
    PhoneQuality(1080, 22, 5000, 160),
    PhoneQuality(720, 23, 2500, 128),
    PhoneQuality(480, 23, 1200, 96),
    PhoneQuality(360, 24, 700, 96),
)


def _quality_for(height: int) -> PhoneQuality:
    rungs = [q for q in PHONE_LADDER if q.height <= height]
    return rungs[0] if rungs else PHONE_LADDER[-1]


def build_command(source: str, out_tmp: str, height: int, *,
                  audio_index: Optional[int] = None,
                  embedded_text_subs: List[Tuple[int, str]] = (),
                  sidecars: List[Tuple[str, str]] = ()) -> List[str]:
    """ffmpeg's arguments for a copy. `embedded_text_subs` are (subtitle
    ordinal, language), `sidecars` are (path, language)."""
    q = _quality_for(height)
    cmd = [*web_hls._nice_prefix(), "ffmpeg", "-y", "-nostdin", "-loglevel", "error",
           "-i", source]
    for path, _lang in sidecars:
        cmd += ["-i", path]
    cmd += ["-map", "0:v:0",
            "-map", f"0:a:{audio_index}?" if audio_index is not None else "0:a:0?"]
    sub_langs: List[str] = []
    for ordinal, lang in embedded_text_subs:
        cmd += ["-map", f"0:s:{ordinal}"]
        sub_langs.append(lang)
    for n, (_path, lang) in enumerate(sidecars, start=1):
        cmd += ["-map", f"{n}:s:0"]
        sub_langs.append(lang)
    cmd += [*video_codec_args(crf=q.crf, preset=q.preset,
                              maxrate_kbps=q.maxrate_kbps, height=height),
            "-vf", f"scale=-2:{height}",
            "-c:a", "aac", "-b:a", f"{q.audio_kbps}k", "-ac", "2"]
    if sub_langs:
        cmd += ["-c:s", "mov_text"]
        for i, lang in enumerate(sub_langs):
            code = mp4_language(lang)
            if code:
                cmd += [f"-metadata:s:s:{i}", f"language={code}"]
    cmd += ["-movflags", "+faststart",
            "-progress", "pipe:1", "-nostats",
            "-f", "mp4", out_tmp]
    return cmd


class Registry:
    """The copies asked for, and the one worker that makes them."""

    def __init__(self, root: str = ROOT) -> None:
        self.root = root
        self._copies: Dict[Tuple[str, int], Copy] = {}
        self._queue: List[Tuple[Copy, str, Optional[str]]] = []
        self._lock = threading.Lock()
        self._wake = threading.Condition(self._lock)
        self._worker: Optional[threading.Thread] = None

    def _path(self, entry_uuid: str, height: int) -> str:
        safe = re.sub(r"[^A-Za-z0-9_-]", "_", entry_uuid)
        return os.path.join(self.root, f"{safe}_{height}p.mp4")

    def info(self) -> Dict[str, object]:
        """What a phone needs to offer copies: the heights (with the most
        a second takes, to tell the size before asking) and how busy
        the queue is."""
        with self._lock:
            making = any(c.state == "making" for c in self._copies.values())
            return {
                "heights": [{"height": q.height, "kbps": q.kbps} for q in PHONE_LADDER],
                "waiting": len(self._queue),
                "making": making,
            }

    def cancel(self, entry_uuid: str, height: int) -> bool:
        """Call off a copy a phone no longer wants: out of the queue, or
        its ffmpeg stopped. A made copy stays (another phone may take it)."""
        with self._lock:
            c = self._copies.get((entry_uuid, height))
            if c is None or c.state not in ("queued", "making"):
                return False
            c._cancelled = True
            self._queue = [q for q in self._queue if q[0] is not c]
            self._number_queue()
            del self._copies[(entry_uuid, height)]
            proc = c._proc
        if proc is not None and proc.poll() is None:
            proc.kill()
        _log.info("phone copy %s %dp called off", entry_uuid, height)
        return True

    def _number_queue(self) -> None:
        """Each queued copy's count of copies ahead of it (lock held)."""
        busy = 1 if any(c.state == "making" for c in self._copies.values()) else 0
        for n, (c, _src, _lang) in enumerate(self._queue):
            c.ahead = n + busy

    def status(self, entry_uuid: str, height: int) -> Optional[Copy]:
        with self._lock:
            c = self._copies.get((entry_uuid, height))
            if c is not None and c.state == "ready" and not os.path.isfile(c.path):
                # Its file was cleared away: made again when asked.
                del self._copies[(entry_uuid, height)]
                c = None
            if c is None and os.path.isfile(self._path(entry_uuid, height)):
                c = Copy(entry_uuid, height, self._path(entry_uuid, height),
                         state="ready", progress=1.0)
                self._copies[(entry_uuid, height)] = c
            return c

    @staticmethod
    def _made_from(source: str, lang: Optional[str]) -> Dict[str, object]:
        """What a copy is of: the file as it is now, and the sound chosen."""
        st = os.stat(source)
        return {"source": os.path.realpath(source), "size": st.st_size,
                "mtime": int(st.st_mtime), "lang": lang or ""}

    def _still_current(self, c: Copy, source: str, lang: Optional[str]) -> bool:
        """Is a made copy still of this file and this sound? The library
        keeps a title's id when its file is replaced, and the preferred
        sound can change: the old copy went on being handed out, each
        download keeping it longer (review 2026-12-09). A copy made before
        this was noted can't tell, and is kept."""
        try:
            with open(c.path + ".src.json", encoding="utf-8") as f:
                noted = json.load(f)
        except (OSError, ValueError):
            return True
        try:
            return noted == self._made_from(source, lang)
        except OSError:
            return True

    def _forget_copy(self, c: Copy) -> None:
        with self._lock:
            if self._copies.get((c.entry_uuid, c.height)) is c:
                del self._copies[(c.entry_uuid, c.height)]
        for p in (c.path, c.path + ".src.json"):
            try:
                os.remove(p)
            except OSError:
                pass

    def request(self, entry_uuid: str, height: int, source: str,
                preferred_audio_lang: Optional[str] = None) -> Copy:
        """The copy, made already or queued to be made."""
        self.sweep()
        existing = self.status(entry_uuid, height)
        if existing is not None and existing.state == "ready" \
                and not self._still_current(existing, source, preferred_audio_lang):
            _log.info("phone copy %s %dp is of an older file or sound; made again",
                      entry_uuid, height)
            self._forget_copy(existing)
            existing = None
        if existing is not None and existing.state != "failed":
            return existing
        os.makedirs(self.root, exist_ok=True)
        c = Copy(entry_uuid, height, self._path(entry_uuid, height))
        with self._lock:
            self._copies[(entry_uuid, height)] = c
            self._queue.append((c, source, preferred_audio_lang))
            self._number_queue()
            self._wake.notify()
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(target=self._run, name="phone-copies",
                                                daemon=True)
                self._worker.start()
        return c

    def fetched(self, copy: Copy) -> None:
        """A phone took the copy: it is kept another 14 days."""
        try:
            os.utime(copy.path, None)
        except OSError:
            pass

    def sweep(self, now: Optional[float] = None) -> int:
        """Delete copies no phone has fetched for 14 days."""
        now = now or time.time()
        removed = 0
        try:
            names = os.listdir(self.root)
        except OSError:
            return 0
        for name in names:
            path = os.path.join(self.root, name)
            try:
                if not name.endswith(".mp4") or now - os.path.getmtime(path) < KEEP_UNUSED_SECONDS:
                    continue
                with self._lock:
                    busy = any(c.path == path and c.state in ("queued", "making")
                               for c in self._copies.values())
                    if busy:
                        continue
                    os.remove(path)
                    try:
                        os.remove(path + ".src.json")
                    except OSError:
                        pass
                    for key, c in list(self._copies.items()):
                        if c.path == path:
                            del self._copies[key]
                removed += 1
            except OSError:
                continue
        return removed

    # the worker

    def _run(self) -> None:
        while True:
            with self._lock:
                while not self._queue:
                    if not self._wake.wait(timeout=60):
                        self._worker = None
                        return
                c, source, lang = self._queue.pop(0)
                c.state = "making"
                c.ahead = 0
                self._number_queue()
            self._make(c, source, lang)

    def _make(self, c: Copy, source: str, lang: Optional[str]) -> None:
        c.state = "making"
        if c._cancelled:
            return
        tmp = c.path + ".tmp"
        began = time.time()
        try:
            duration = web_hls.probe_duration_seconds(source)
            audio_index = web_hls.probe_audio_index_for_lang(source, lang) if lang else None
            embedded = [(t.stream_index, t.lang) for t in web_hls._discover_embedded_tracks(source)
                        if t.stream_index is not None]
            sidecars = [(t.sidecar_path, t.lang) for t in web_hls._discover_sidecar_tracks(source)
                        if t.sidecar_path and t.sidecar_path.lower().endswith(_SIDECAR_SUB_EXTS)]
            # Each text track as plain WebVTT first ("&gt;&gt;" as ">>"),
            # then into the copy: an MP4 text track shows what it is given.
            texts = _plain_subtitles(source, embedded, sidecars, c.path + ".subs")
            embedded, sidecars = [], texts
            cmd = build_command(source, tmp, c.height, audio_index=audio_index,
                                embedded_text_subs=embedded, sidecars=sidecars)
            ok, err = self._encode(c, cmd, duration)
            if not ok and (embedded or sidecars) and not c._cancelled:
                # A subtitle ffmpeg couldn't turn into a text track: the
                # copy without subtitles rather than none at all.
                _log.warning("phone copy %s: subtitles left out (%s)", c.entry_uuid, err)
                cmd = build_command(source, tmp, c.height, audio_index=audio_index)
                ok, err = self._encode(c, cmd, duration)
            if c._cancelled:
                raise _CalledOff()
            if not ok:
                raise RuntimeError(err)
            shutil.rmtree(c.path + ".subs", ignore_errors=True)
            os.replace(tmp, c.path)
            try:
                with open(c.path + ".src.json", "w", encoding="utf-8") as f:
                    json.dump(self._made_from(source, lang), f)
            except OSError as e:
                _log.info("phone copy %s: what it is of not noted: %s", c.entry_uuid, e)
            c.progress = 1.0
            c.state = "ready"
            took = time.time() - began
            _log.info("phone copy %s %dp ready (%d MB, %.0f s for %.0f s of video, %.0fx)",
                      c.entry_uuid, c.height, os.path.getsize(c.path) // (1024 * 1024),
                      took, duration, duration / took if took > 0 else 0)
        except _CalledOff:
            c.state = "failed"
            c.error = "called off"
            try:
                os.remove(tmp)
            except OSError:
                pass
        except Exception as e:  # noqa: BLE001
            c.state = "failed"
            c.error = str(e)[:300]
            _log.warning("phone copy %s %dp failed: %s", c.entry_uuid, c.height, c.error)
            try:
                os.remove(tmp)
            except OSError:
                pass
        finally:
            shutil.rmtree(c.path + ".subs", ignore_errors=True)

    @staticmethod
    def _encode(c: Copy, cmd: List[str], duration: float) -> Tuple[bool, str]:
        c.progress = 0.0
        # ffmpeg's messages go to a file, not a pipe read only at the end: a
        # damaged source that logs more than a pipe holds (~64 KB) blocked
        # ffmpeg on it while this read only its progress, and the one copy
        # worker waited for good (review 2026-12-09).
        with tempfile.TemporaryFile() as errf:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=errf, text=True)
            c._proc = proc
            if c._cancelled:              # called off as it started
                proc.kill()
            assert proc.stdout is not None
            for line in proc.stdout:
                if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                    try:
                        done = int(line.split("=", 1)[1]) / 1_000_000
                    except ValueError:
                        continue
                    if duration > 0:
                        c.progress = max(0.0, min(0.99, done / duration))
            proc.wait()
            c._proc = None
            # Only the end of it: a damaged file can make ffmpeg write a
            # great deal (review 2026-12-09: all of it was read first).
            err = _tail(errf, 8000).strip().splitlines()
        return proc.returncode == 0, " | ".join(err[-3:])


def _tail(f, nbytes: int) -> str:
    """The last `nbytes` of an open binary file, as text."""
    f.seek(0, os.SEEK_END)
    size = f.tell()
    f.seek(max(0, size - nbytes))
    return f.read(nbytes).decode("utf-8", "replace")


def _plain_subtitles(source: str, embedded: List[Tuple[int, str]],
                     sidecars: List[Tuple[str, str]], workdir: str) -> List[Tuple[str, str]]:
    """The file's text subtitles and the ones beside it, each as a plain
    WebVTT file in `workdir` (path, language). A track ffmpeg can't read
    is left out."""
    from krevon.subtitle_text import clean_vtt_file
    os.makedirs(workdir, exist_ok=True)
    out: List[Tuple[str, str]] = []
    inputs = [(["-i", source, "-map", f"0:s:{n}"], lang) for n, lang in embedded]
    inputs += [(["-i", path], lang) for path, lang in sidecars]
    for i, (args, lang) in enumerate(inputs):
        vtt = os.path.join(workdir, f"{i}.vtt")
        # A bound: the one copy worker waited for ever on a stuck ffmpeg
        # (review 2026-12-09). Half an hour reads a long film off a slow
        # disk; a track that takes longer is left out.
        try:
            proc = subprocess.run(["ffmpeg", "-y", "-nostdin", "-loglevel", "error", *args,
                                   "-c:s", "webvtt", "-f", "webvtt", vtt],
                                  capture_output=True, text=True, timeout=1800)
        except subprocess.TimeoutExpired:
            _log.warning("phone copy: a subtitle track left out (it took over 30 minutes)")
            continue
        if proc.returncode != 0 or not os.path.isfile(vtt) or os.path.getsize(vtt) == 0:
            _log.warning("phone copy: a subtitle track left out (%s)",
                         " | ".join((proc.stderr or "").strip().splitlines()[-2:]))
            continue
        clean_vtt_file(vtt)
        out.append((vtt, lang))
    return out


class _CalledOff(Exception):
    """The phone that asked for the copy no longer wants it."""


_registry: Optional[Registry] = None
_registry_lock = threading.Lock()


def get_registry() -> Registry:
    global _registry
    with _registry_lock:
        if _registry is None:
            _registry = Registry()
        return _registry
