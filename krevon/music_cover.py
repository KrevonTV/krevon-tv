"""Album covers are square (2026-12-09).

Music taken from videos often carries a 1280x720 picture: the square
cover in the middle with bands each side. Shown as it is, the cover sat
small and banded in the portal, on the TVs, on the phone and in the car.
A cover clearly wider (or taller) than square is shown as its middle
square instead, at import (the scanner's store()) and, once, for the
covers already in the library (square_existing(), at the server's start).

The whole picture is kept beside it (<sha>.ext; the square is
<sha>-sq.ext, a new name so phones and TVs that kept the old picture
fetch the new one). Per album folder, the portal's Cover... chooses: the
middle square (the default), the whole picture, or an uploaded cover
(runtime/music_cover_choices.json, honoured by the scanner on rescans).
"""
from __future__ import annotations

import glob
import hashlib
import io
import json
import logging
import os
import threading
import time
from typing import Dict, List, Optional

_log = logging.getLogger("Krevon.music_cover")

ART_DIR = os.path.join("runtime", "music_art")
URL_PREFIX = "/runtime/music_art/"
_CHOICES = os.path.join("runtime", "music_cover_choices.json")
_DONE = os.path.join(ART_DIR, ".squared-v1")
_lock = threading.Lock()

# Clearly not square: 4:3 and wider (or taller). Covers a little off
# square (a scan's margin) are left as they are.
OFF_SQUARE = 1.3
MODES = ("square", "whole", "upload")


def off_square(width: int, height: int) -> bool:
    return min(width, height) > 0 and max(width, height) / min(width, height) >= OFF_SQUARE


def square(data: bytes, ext: str) -> Optional[bytes]:
    """The middle square of a cover clearly not square; None when it is
    square already or can't be read."""
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data))
        w, h = im.size
        if not off_square(w, h):
            return None
        side = min(w, h)
        left, top = (w - side) // 2, (h - side) // 2
        out = im.crop((left, top, left + side, top + side))
        buf = io.BytesIO()
        if ext.lower() == ".png":
            out.save(buf, "PNG", optimize=True)
        else:
            out.convert("RGB").save(buf, "JPEG", quality=92)
        return buf.getvalue()
    except Exception as e:  # noqa: BLE001
        _log.debug("cover not squared: %s", e)
        return None


def _sha(realpath: str) -> str:
    return hashlib.sha1(os.path.realpath(realpath).encode("utf-8")).hexdigest()


def folder_of(realpath: str) -> str:
    """An album's key: the folder its songs are in."""
    return os.path.dirname(os.path.realpath(realpath))


# --- the portal's choices --------------------------------------------------


def _load() -> Dict[str, Dict]:
    try:
        with open(_CHOICES, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data: Dict[str, Dict]) -> None:
    os.makedirs(os.path.dirname(_CHOICES), exist_ok=True)
    tmp = _CHOICES + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, sort_keys=True)
    os.replace(tmp, _CHOICES)


def _key(folder: str, album: Optional[str]) -> str:
    """A choice is the album's in its folder: two albums in one folder
    shared one, and one album's upload could be removed while the other
    still showed it (review 2026-12-09). A choice made before is the
    folder's alone, and still read for an album without its own."""
    album = (album or "").strip()
    return f"{folder}\x1f{album}" if album else folder


def choice_for(realpath: str, album: Optional[str] = None) -> Optional[Dict]:
    data = _load()
    folder = folder_of(realpath)
    return data.get(_key(folder, album)) or data.get(folder)


def set_choice(folders: List[str], mode: str, file: Optional[str] = None,
               album: Optional[str] = None) -> None:
    """The album's cover, for each of its folders. "square" (the default)
    is stored as no choice at all."""
    if mode not in MODES:
        raise ValueError(mode)
    keys = [_key(f, album) for f in folders]
    with _lock:
        data = _load()
        old_uploads = {c.get("file") for k, c in data.items() if k in keys and c.get("mode") == "upload"}
        for key in keys:
            if mode == "square":
                data.pop(key, None)
            else:
                data[key] = {"mode": mode, **({"file": file} if file else {})}
        _save(data)
        # An upload replaced or given up: its file goes (Krevon's own
        # copy, not the user's media).
        still = {c.get("file") for c in data.values() if c.get("mode") == "upload"}
        for url in old_uploads - still:
            if url and url.startswith(URL_PREFIX):
                try:
                    os.remove(os.path.join(ART_DIR, os.path.basename(url)))
                except OSError:
                    pass


# --- the files -------------------------------------------------------------


def _write(name: str, data: bytes) -> None:
    os.makedirs(ART_DIR, exist_ok=True)
    path = os.path.join(ART_DIR, name)
    if not os.path.exists(path) or os.path.getsize(path) != len(data):
        with open(path, "wb") as f:
            f.write(data)


def store(file_path: str, art_bytes: bytes, art_ext: str, album: Optional[str] = None) -> str:
    """Keep a song's cover (from the file, or a cover.jpg beside it) and
    return the address its library row shows: the album's choice, else
    the middle square of a cover clearly not square, else the cover."""
    choice = choice_for(file_path, album) or {}
    if choice.get("mode") == "upload" and choice.get("file"):
        if os.path.isfile(os.path.join(ART_DIR, os.path.basename(choice["file"]))):
            return choice["file"]
    h = _sha(file_path)
    _write(f"{h}{art_ext}", art_bytes)                       # the whole picture, always
    if choice.get("mode") == "whole":
        return f"{URL_PREFIX}{h}{art_ext}"
    sq = square(art_bytes, art_ext)
    if sq is None:
        return f"{URL_PREFIX}{h}{art_ext}"
    _write(f"{h}-sq{art_ext}", sq)
    return f"{URL_PREFIX}{h}-sq{art_ext}"


def versions(realpath: str) -> Dict[str, Optional[str]]:
    """A song's cover as a whole picture and as its middle square (None
    when it is square already), for the portal's choice."""
    h = _sha(realpath)
    whole = next((p for p in sorted(glob.glob(os.path.join(ART_DIR, h + ".*")))), None)
    if whole is None:
        return {"whole": None, "square": None}
    ext = os.path.splitext(whole)[1]
    sq_name = f"{h}-sq{ext}"
    sq_path = os.path.join(ART_DIR, sq_name)
    if not os.path.exists(sq_path):
        with open(whole, "rb") as f:
            sq = square(f.read(), ext)
        if sq is None:
            return {"whole": URL_PREFIX + os.path.basename(whole), "square": None}
        _write(sq_name, sq)
    return {"whole": URL_PREFIX + os.path.basename(whole), "square": URL_PREFIX + sq_name}


def address(realpath: str, mode: str, upload: Optional[str] = None) -> Optional[str]:
    """What a song's row shows under this choice."""
    if mode == "upload":
        return upload
    v = versions(realpath)
    if mode == "whole":
        return v["whole"]
    return v["square"] or v["whole"]


def save_upload(folder: str, data: bytes) -> str:
    """An uploaded cover, checked to be a picture, kept as is."""
    from PIL import Image
    im = Image.open(io.BytesIO(data))
    im.verify()
    fmt = (im.format or "").upper()
    ext = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}.get(fmt)
    if ext is None:
        raise ValueError("JPG, PNG or WebP only")
    name = f"upload_{hashlib.sha1(folder.encode('utf-8')).hexdigest()[:16]}_{int(time.time())}{ext}"
    _write(name, data)
    return URL_PREFIX + name


# --- the covers already in the library --------------------------------------


def square_existing(io_=None) -> int:
    """Once: the library's covers clearly not square, shown as their
    middle square (the whole picture kept). Albums given a choice are
    left alone. The number changed."""
    if os.path.exists(_DONE):
        return 0
    if io_ is None:
        from krevon.library_io import LibraryIO
        io_ = LibraryIO()
    from krevon.db_util import connect_db
    from PIL import Image
    with connect_db(io_.db_path) as conn:
        rows = conn.execute(
            "SELECT realpath, image_url FROM library_entries WHERE category = 'music' "
            "AND image_url LIKE ?", (URL_PREFIX + "%",)).fetchall()
    choices = _load()
    changed = 0
    for realpath, url in rows:
        name = os.path.basename(url or "")
        stem, ext = os.path.splitext(name)
        if not name or stem.endswith("-sq") or stem.startswith("upload_"):
            continue
        if folder_of(realpath) in choices:
            continue
        path = os.path.join(ART_DIR, name)
        try:
            with Image.open(path) as im:
                if not off_square(*im.size):
                    continue
            with open(path, "rb") as f:
                sq = square(f.read(), ext)
        except Exception:  # noqa: BLE001
            continue
        if sq is None:
            continue
        _write(f"{stem}-sq{ext}", sq)
        io_.update_row_image_url(realpath, f"{URL_PREFIX}{stem}-sq{ext}")
        changed += 1
    os.makedirs(ART_DIR, exist_ok=True)
    with open(_DONE, "w") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S"))
    if changed:
        _log.info("album covers: %d wide covers now show their middle square", changed)
    return changed


def square_existing_in_background() -> None:
    def _go():
        try:
            square_existing()
        except Exception as e:  # noqa: BLE001
            _log.warning("album covers not squared (they show as before): %s", e)
    threading.Thread(target=_go, name="music-cover-square", daemon=True).start()
