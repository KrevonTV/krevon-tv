"""Music covers at the size a screen asks for (2026-12-10).

``/runtime/music_art/<file>?size=N`` answers a copy no larger than N pixels
on its longer side, made once and kept beside the originals in
``runtime/music_art/sized/<step>/``. Covers can be several thousand pixels
and close to a megabyte; a car's list row shows them at about 90 px and a
lock screen at about 600, over a phone's cellular connection.

Sizes snap up to a few steps so the copies kept stay few. A copy older than
its original is made again. An original already no larger than the step is
answered as it is.
"""
from __future__ import annotations

import os
from typing import Optional

STEPS = (96, 160, 240, 320, 480, 640, 800, 1200)
_SIZED_DIR = "sized"


def step_for(size: int) -> int:
    """The smallest step at least `size` (the largest step above them all)."""
    for s in STEPS:
        if size <= s:
            return s
    return STEPS[-1]


def sized_path(original: str, size: int) -> Optional[str]:
    """A copy of `original` at most `size` pixels on its longer side (snapped
    to a step), or None to answer the original (small enough already, or not
    an image Pillow reads)."""
    try:
        from PIL import Image
    except ImportError:
        return None
    step = step_for(max(1, int(size)))
    folder = os.path.join(os.path.dirname(original), _SIZED_DIR, str(step))
    stem = os.path.splitext(os.path.basename(original))[0]
    out = os.path.join(folder, stem + ".jpg")
    try:
        src_mtime = os.path.getmtime(original)
        if os.path.isfile(out) and os.path.getmtime(out) >= src_mtime:
            return out
        with Image.open(original) as im:
            if max(im.size) <= step:
                return None
            im = im.convert("RGB")
            im.thumbnail((step, step), Image.LANCZOS)
            os.makedirs(folder, exist_ok=True)
            tmp = out + ".part"
            im.save(tmp, "JPEG", quality=85, optimize=True, progressive=True)
            os.replace(tmp, out)      # never a half-written copy answered
        return out
    except Exception:  # noqa: BLE001 — a cover that won't open: the original
        return None
