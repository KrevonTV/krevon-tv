"""A person's photo (2026-12-13).

The account button in the portal shows who is signed in: their initial in
their own colour, or their photo once they have given one. The same
photo is what a TV's "Who's watching?" can show beside a name.

One small square JPEG per person, in runtime/profile_photos/<their id>.jpg,
made from whatever picture was uploaded: turned the right way up, cropped
to its middle, 256 pixels a side. Nothing of the original is kept (no
location or camera details ride along). A person sets their own; an admin
can set or remove anyone's. Served at /auth/photo/<id>, which answers
anyone: a photo's address is the person's id, a long random name, and a
TV asks for it before anybody is signed in on it.
"""
from __future__ import annotations

import io
import logging
import os
import re
from typing import Optional

_log = logging.getLogger("Krevon.profile_photos")

DIR = os.path.join("runtime", "profile_photos")
SIDE = 256
MAX_BYTES = 12 * 1024 * 1024      # a phone's photo, with room


class Problem(Exception):
    """Why a picture was not taken, in words for the person."""


def _safe(user_id: str) -> str:
    uid = str(user_id or "")
    if not re.fullmatch(r"[0-9a-fA-F]{8,64}", uid):
        raise Problem("No such person.")
    return uid.lower()


def _file(user_id: str) -> str:
    return os.path.join(DIR, _safe(user_id) + ".jpg")


def path(user_id: str) -> Optional[str]:
    """The photo's file, or None when the person has none."""
    try:
        f = _file(user_id)
    except Problem:
        return None
    return f if os.path.isfile(f) else None


def url(user_id: str) -> str:
    """Where a page finds the photo ("" when there is none). The number
    on the end changes when the photo does, so a new one shows at once."""
    f = path(user_id)
    if not f:
        return _on_the_server(user_id)
    try:
        stamp = int(os.path.getmtime(f))
    except OSError:
        stamp = 0
    return f"/auth/photo/{_safe(user_id)}?v={stamp}"


def _on_the_server(user_id: str) -> str:
    """On a TV box: the photo's full address on the household's server.
    The box keeps a copy of the accounts, and each row says where the
    server has that person's photo; the box holds none itself. "" on a
    server (no photo is no photo) and when the copy says nothing."""
    try:
        from krevon.station_manager import StationManager
        conf = StationManager().server_conf or {}
        if (conf.get("role") or "").lower() != "player":
            return ""
        base = (conf.get("master_url") or "").strip().rstrip("/")
        if not base:
            return ""
        from krevon import auth
        uid = _safe(user_id)
        for row in (auth._load_users_raw().get("users") or []):
            if str(row.get("id") or "").lower() == uid:
                where = str(row.get("photo") or "")
                # Only the server's own photo address is ever passed on.
                return base + where if where.startswith("/auth/photo/") else ""
    except Exception:  # noqa: BLE001
        pass
    return ""


def save(user_id: str, data: bytes) -> str:
    """Make the person's photo from an uploaded picture. Returns its
    address. Raises Problem when it isn't a picture or is too big."""
    f = _file(user_id)
    if not data:
        raise Problem("That file is empty.")
    if len(data) > MAX_BYTES:
        raise Problem("That picture is too big. Choose one under 12 MB.")
    try:
        from PIL import Image, ImageOps
        img = Image.open(io.BytesIO(data))
        img.load()
        img = ImageOps.exif_transpose(img)        # the right way up
        img = img.convert("RGB")
        w, h = img.size
        if w < 16 or h < 16:
            raise Problem("That picture is too small.")
        side = min(w, h)
        left, top = (w - side) // 2, (h - side) // 2
        img = img.crop((left, top, left + side, top + side)).resize((SIDE, SIDE), Image.LANCZOS)
    except Problem:
        raise
    except Exception as e:  # noqa: BLE001 (not a picture this server can read)
        raise Problem("That file isn't a picture this server can read. Try a JPEG or PNG.") from e
    os.makedirs(DIR, exist_ok=True)
    tmp = f + ".tmp"
    img.save(tmp, "JPEG", quality=88, optimize=True)     # a new file: nothing of the original's details
    # On Windows a file can't be replaced while something has it open (a
    # browser fetching the old photo at this moment): wait it out briefly.
    import time
    for attempt in range(8):
        try:
            os.replace(tmp, f)
            break
        except PermissionError:
            if attempt == 7:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                raise Problem("The old photo is in use just now. Try again in a moment.")
            time.sleep(0.15)
    _log.info("a profile photo was set")
    return url(user_id)


def remove(user_id: str) -> bool:
    """Take the person's photo away. True when there was one."""
    f = path(user_id)
    if not f:
        return False
    import time
    for attempt in range(8):
        try:
            os.remove(f)
            return True
        except PermissionError:      # open elsewhere, on Windows: wait it out briefly
            time.sleep(0.15)
        except OSError:
            return False
    return False
