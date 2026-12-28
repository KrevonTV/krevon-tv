"""A transcription and a hardware video encode never start on the GPU
together (2026-12-13).

Whisper (krevon/transcripts.py) and an NVENC encode at the same instant
fault the card: the kernel logs an Xid 31, the transcription batch dies
(rc=-6) and is run again. Transcription already yields to encodes: it
looks for one before each file and between the pieces of a file. But an
encode that STARTS in the middle of a piece is on the GPU before that look
comes round: a phone's stream opened two seconds into a batch and killed
it; the server's log has nine such deaths in a week.

So the two sides say what they are doing, in two small files both
processes can see (the batch is a process of its own):

    transcribing     there while a file is being transcribed (the batch's
                     pid in it; one left by a batch that died doesn't count)
    encoder_wanted   touched whenever an encode is about to start; "an
                     encode wants the GPU" for WANT_S after its last touch

An encode asks `encode_on_gpu()` first. It always touches encoder_wanted,
and while a transcription is computing it is told no: that one encode runs
on the CPU instead. Transcription sees encoder_wanted at its next look,
steps aside (the file is done again later), and waits while encodes keep
wanting the GPU, so a stream being watched has it for as long as it
plays. The encodes after that go to the GPU as before.

Transcription marks `transcribing` first and looks for encoders a moment
later; an encode touches encoder_wanted first and then looks at
`transcribing`. Whichever comes second sees the other, so the two never
both go ahead.
"""
from __future__ import annotations

import logging
import os
import time
from typing import Optional

_log = logging.getLogger("Krevon.gpu_gate")

DIR = os.path.join("runtime", "gpu_gate")
TRANSCRIBING = os.path.join(DIR, "transcribing")
WANTED = os.path.join(DIR, "encoder_wanted")
# A stream reads about a minute and a half ahead and then asks for a piece
# every few seconds: two minutes without one means nobody is watching.
WANT_S = 120.0
# A file's longest stretch between two looks is far below this; a marker
# older is one a killed batch left behind on a machine that has since
# given its pid to something else.
STALE_S = 1800.0
_said_at = 0.0


def _touch(path: str, text: str = "") -> None:
    try:
        os.makedirs(DIR, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    except OSError:
        pass


def _age(path: str) -> Optional[float]:
    try:
        return time.time() - os.stat(path).st_mtime
    except OSError:
        return None


# -- the encoders' side -------------------------------------------------------

def want_encoder() -> None:
    """An encode is about to start (or a stream wants its next piece)."""
    _touch(WANTED)


def encoder_wanted() -> bool:
    """An encode asked for the GPU within the last WANT_S."""
    age = _age(WANTED)
    return age is not None and age < WANT_S


def encode_on_gpu(who: str = "") -> bool:
    """An encode is about to start: may it use the GPU? It says so either
    way (transcription then steps aside within a few seconds). False while
    a transcription is computing: this one encode runs on the CPU."""
    global _said_at
    want_encoder()
    if not transcribing():
        return True
    now = time.monotonic()
    if now - _said_at > 60:
        _said_at = now
        _log.info("gpu_gate: an encode%s runs on the CPU: a transcription has the GPU "
                  "(it has been asked to step aside)", f" for {who}" if who else "")
    return False


# -- transcription's side -----------------------------------------------------

def set_transcribing(on: bool) -> None:
    """A file is being transcribed on the GPU from now (or no longer)."""
    if on:
        _touch(TRANSCRIBING, str(os.getpid()))
        return
    try:
        os.remove(TRANSCRIBING)
    except OSError:
        pass


def still_transcribing() -> None:
    """Called at each look inside a file: the marker stays fresh."""
    try:
        os.utime(TRANSCRIBING, None)
    except OSError:
        pass


def transcribing() -> bool:
    """A transcription is computing on the GPU right now: its marker is
    there, fresh, and the process that wrote it is alive."""
    age = _age(TRANSCRIBING)
    if age is None or age > STALE_S:
        return False
    try:
        with open(TRANSCRIBING, "r", encoding="utf-8") as f:
            pid = int((f.read() or "0").strip() or 0)
    except (OSError, ValueError):
        return False
    return pid > 0 and (pid == os.getpid() or _alive(pid))


def _alive(pid: int) -> bool:
    """Is there a process with this id? Asked without touching it: on
    Windows `os.kill(pid, 0)` is no question, it ends the process."""
    if os.name == "nt":
        import ctypes
        kernel = ctypes.windll.kernel32                      # type: ignore[attr-defined]
        handle = kernel.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True          # it is there, another user's
    return True
