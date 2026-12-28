"""Which OpenGL version the player asks Qt for (Linux, 2026-12-11).

The player asks for OpenGL 3.3 without naming a profile: the compatibility
profile, which libmpv's render API and QtWebEngine both draw in. A driver
that stops below 3.3 does not always answer with the best compatibility
context it has. A Raspberry Pi 5's (Mesa V3D, OpenGL 3.1) answers with a
3.1 *core* context, in which Qt Quick draws nothing: the player started,
ran, and showed a black screen, the first-run screen included. Asked for no
version, the same driver gives its 3.1 compatibility context and everything
draws.

So on Linux the player first finds out what the driver gives when asked
for 3.3, in a short-lived process of its own (Qt's default format has to be
set before the QGuiApplication exists, and a context cannot be made
without one). Less than 3.3: no version is asked for. 3.3 or more, or no
answer at all: 3.3 is asked for, as before, so a machine that worked is
left exactly as it was.

KREVON_GL_REQUEST=3.3 or =default settles it by hand, without the check.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys

WANTED = (3, 3)

# What the last check found, for small_gpu(): (major, minor), or None when
# there was no check or no answer.
_given = None

# Run with this interpreter in a process of its own. Prints "major.minor"
# of the context the driver gave for the format the player asks for, or
# "none" when it gave no context.
_PROBE = """
import sys
from PySide6.QtGui import QGuiApplication, QOpenGLContext, QSurfaceFormat
fmt = QSurfaceFormat()
fmt.setRenderableType(QSurfaceFormat.OpenGL)
fmt.setMajorVersion(%d)
fmt.setMinorVersion(%d)
app = QGuiApplication(["krevon-gl-check"])
ctx = QOpenGLContext()
ctx.setFormat(fmt)
if not ctx.create():
    print("krevon-gl none")
else:
    got = ctx.format()
    print("krevon-gl %%d.%%d" %% (got.majorVersion(), got.minorVersion()))
""" % WANTED

_ANSWER = re.compile(r"^krevon-gl (\d+)\.(\d+)\s*$", re.M)


def parse(text):
    """(major, minor) from the check's output, or None when it has none."""
    found = _ANSWER.search(text or "")
    return (int(found.group(1)), int(found.group(2))) if found else None


def given_for_wanted(timeout=8.0, run=subprocess.run):
    """The OpenGL version the driver gives when asked for 3.3, or None when
    that could not be found out (no display, a slow start, no context)."""
    try:
        done = run([sys.executable, "-c", _PROBE], capture_output=True,
                   text=True, timeout=timeout)
    except Exception:  # noqa: BLE001: no answer is an answer here
        return None
    return parse(getattr(done, "stdout", ""))


def choose(platform=None, environ=None, given=given_for_wanted):
    """(ask for 3.3?, why) for this machine.

    Anywhere but Linux, and whenever the check has no answer: yes, as it
    always was."""
    platform = sys.platform if platform is None else platform
    environ = os.environ if environ is None else environ
    by_hand = (environ.get("KREVON_GL_REQUEST") or "").strip().lower()
    if by_hand in ("3.3", "33"):
        return True, "KREVON_GL_REQUEST asks for OpenGL 3.3"
    if by_hand == "default":
        return False, "KREVON_GL_REQUEST asks for the driver's default OpenGL"
    if not platform.startswith("linux"):
        return True, ""
    global _given
    got = _given = given()
    if got is None or got >= WANTED:
        return True, ""
    return False, ("this graphics driver gives OpenGL %d.%d when asked for "
                   "%d.%d: asking for its default instead" % (got + WANTED))


def small_gpu():
    """Whether the check found a driver that stops below OpenGL 3.3: the
    small graphics chips of ARM boards (a Raspberry Pi's among them). The
    player scales the picture the light way on those: mpv's default scaling
    (lanczos) dropped a quarter of the frames of a 1080p video shown on a
    2560x1440 screen by a Raspberry Pi 5, and none with bilinear."""
    return _given is not None and _given < WANTED
