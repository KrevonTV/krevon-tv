"""A track key held down on the Music channel runs through the song
(2026-12-12).

On the Music channel the remote's rewind and fast-forward keys change the
song. A remote sends one call the moment a key is pressed
(/player/playback/seek/±15) and, when the key stays down for half a second,
goes on with a smaller one every 0.2 s (±10; the bridges' hold_path). Both
changed the song, so a held key ran through five songs a second.

Held, the key now runs through the song it was pressed on. The press has
already changed the song by then (a remote doesn't say a key is held until
it has been), so the first held call goes back to the song the key was
pressed on, at the place it was at, and the calls after it move ten seconds
each, twenty once the key has been down two seconds, to the song's start or
three seconds before its end. Pressed and let go, the key changes the song
at once, as before.

The engine is reached through three functions given to `TrackKeys` (get a
property, set one, send a command) and a fourth that calls back when the
song gone back to is open, so the rules can be tried without a player.
"""
from __future__ import annotations

import time
from typing import Any, Callable, Dict, Optional

# A held call this soon after a press belongs to that press (the bridges
# wait 0.5 s before the first, a keyboard as long as the system's key
# repeat does).
HOLD_AFTER_PRESS = 1.5
# Held calls this far apart are one hold (they come every 0.2 s).
HOLD_GAP = 0.8
STEP = 10.0
# The key has been down two seconds after this many held calls.
FAST_AFTER = 10
FAST_STEP = 20.0
# No further than this before the song's end (it plays out from there).
END_MARGIN = 3.0


class TrackKeys:
    def __init__(self, get: Callable[[str], Any], set_: Callable[[str, Any], Any],
                 command: Callable[[list], Dict[str, Any]],
                 when_open: Callable[[int, Callable[[], None]], None],
                 clock: Callable[[], float] = time.monotonic):
        self._get, self._set, self._command = get, set_, command
        self._when_open, self._clock = when_open, clock
        # (direction, when, the playlist place and the song's time before it)
        self._press: Optional[tuple] = None
        self._hold: Optional[Dict[str, Any]] = None

    def pressed(self, direction: int) -> Dict[str, Any]:
        """The key went down: the next song (or the one before), at once."""
        place = self._get("playlist-pos")
        self._press = (direction, self._clock(), place, float(self._get("time-pos") or 0))
        self._hold = None
        resp = self._command(["playlist-next" if direction > 0 else "playlist-prev", "weak"])
        return {"ok": resp.get("error") == "success",
                "skipped": "next" if direction > 0 else "prev", "context": "music"}

    def held(self, direction: int) -> Dict[str, Any]:
        """The key is still down: on through the song it was pressed on."""
        now = self._clock()
        hold = self._hold
        if hold and hold["dir"] == direction and now - hold["last"] <= HOLD_GAP:
            hold["ticks"] += 1
            hold["last"] = now
            step = STEP if hold["ticks"] <= FAST_AFTER else FAST_STEP
            if hold["pending"] is not None:
                # The song gone back to is still opening: where it will
                # start moves on meanwhile.
                hold["pending"] = max(0.0, hold["pending"] + direction * step)
                return {"ok": True, "scrub": hold["pending"], "context": "music"}
            return self._move(direction * step)
        press, self._press = self._press, None
        hold = self._hold = {"dir": direction, "last": now, "ticks": 1, "pending": None}
        if press and press[0] == direction and now - press[1] <= HOLD_AFTER_PRESS \
                and isinstance(press[2], int) and self._get("playlist-pos") != press[2]:
            # The press changed the song: back to the one it was pressed
            # on, where it was and a step on.
            hold["pending"] = max(0.0, press[3] + direction * STEP)
            self._set("playlist-pos", press[2])
            self._when_open(press[2], self.opened)
            return {"ok": True, "scrub": hold["pending"], "context": "music"}
        return self._move(direction * STEP)

    def opened(self) -> None:
        """The song gone back to is open: to the place the hold has reached."""
        hold = self._hold
        if not hold or hold["pending"] is None:
            return
        to, hold["pending"] = hold["pending"], None
        self._to(to)

    def _move(self, delta: float) -> Dict[str, Any]:
        return self._to(float(self._get("time-pos") or 0) + delta)

    def _to(self, to: float) -> Dict[str, Any]:
        length = float(self._get("duration") or 0)
        to = max(0.0, to)
        if length > END_MARGIN:
            to = min(to, length - END_MARGIN)
        resp = self._command(["seek", to, "absolute"])
        return {"ok": resp.get("error") == "success", "scrub": to, "context": "music"}
