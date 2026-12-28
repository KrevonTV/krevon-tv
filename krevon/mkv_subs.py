"""A Matroska file's text subtitle track, read through the file's index.

Making the captions for a stream meant asking ffmpeg for the track, and
ffmpeg reads the whole file to find it: a subtitle is a few hundred bytes
every few seconds, scattered through a gigabyte of picture (an episode;
a movie is many times that). On a quiet server that is 4 seconds for an
episode; at the start of a stream, when the picture is being read from
the same disks, it was 20 (a phone on the road, 2026-12-13), and the
captions were not there until it finished.

A Matroska file carries an index (Cues), and the programs that write
these files list every subtitle in it: when it shows, which cluster it
is in and where in that cluster. So the track is read here by going
straight to each one: a few hundred small reads in place of the whole
file, the same captions, in a fraction of a second whatever the file's
size.

    read_track(path, ordinal)   the Nth subtitle track's captions, or
                                None when this file can't be read this
                                way (the caller asks ffmpeg, as before)
    write_vtt(cues, out_path)   those captions as a WebVTT file
    read_srt(path, ordinal)     an SRT track as SRT text, its words as
                                they are stored

Only what is certain is read this way: a Matroska file with a seek head
and an index, the track text (S_TEXT/UTF8, what an SRT becomes; or
styled, S_TEXT/ASS and SSA), every indexed subtitle found where the
index says. Anything else is None, never a guess: pictures (PGS, DVD),
a file with no index entries for the track.

A styled track's words are made into captions the way ffmpeg makes
them (its ASS to WebVTT: bold, italic and underline kept, from the
line's style and its own marks; placing, colour, fonts and effects
dropped), so a file gives the same captions either way.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import zlib
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, Iterator, List, Optional, Tuple

_log = logging.getLogger("Krevon.mkv_subs")

# (start, end) in milliseconds, text.
Cue = Tuple[int, int, str]

_EBML = 0x1A45DFA3
_SEGMENT = 0x18538067
_SEEK_HEAD = 0x114D9B74
_SEEK = 0x4DBB
_SEEK_ID = 0x53AB
_SEEK_POSITION = 0x53AC
_INFO = 0x1549A966
_TIMESTAMP_SCALE = 0x2AD7B1
_TRACKS = 0x1654AE6B
_TRACK_ENTRY = 0xAE
_TRACK_NUMBER = 0xD7
_TRACK_TYPE = 0x83
_CODEC_ID = 0x86
_CODEC_PRIVATE = 0x63A2
_CONTENT_ENCODINGS = 0x6D80
_CONTENT_ENCODING = 0x6240
_CONTENT_ENCODING_SCOPE = 0x5032
_CONTENT_ENCODING_TYPE = 0x5033
_CONTENT_COMPRESSION = 0x5034
_CONTENT_COMP_ALGO = 0x4254
_CONTENT_COMP_SETTINGS = 0x4255
_CUES = 0x1C53BB6B
_CUE_POINT = 0xBB
_CUE_TIME = 0xB3
_CUE_TRACK_POSITIONS = 0xB7
_CUE_TRACK = 0xF7
_CUE_CLUSTER_POSITION = 0xF1
_CUE_RELATIVE_POSITION = 0xF0
_CUE_DURATION = 0xB2
_CLUSTER = 0x1F43B675
_TIMESTAMP = 0xE7
_SIMPLE_BLOCK = 0xA3
_BLOCK_GROUP = 0xA0
_BLOCK = 0xA1
_BLOCK_DURATION = 0x9B

_SUBTITLE_TRACK = 0x11
_TEXT_CODEC = "S_TEXT/UTF8"
_STYLED_CODECS = ("S_TEXT/ASS", "S_TEXT/SSA", "S_ASS", "S_SSA")

# Nothing of a subtitle is this big; a size past it is a misread.
_MOST_INDEX = 64 * 1024 * 1024
_MOST_BLOCK = 256 * 1024
# A caption with no length of its own shows until the next, at most this.
_LONGEST_UNTIMED_MS = 5000
# The reads are small and scattered through the file: one after another,
# each waits on the disks (a thousand of them took longer than reading a
# small file whole). Asked for together they take a fraction of that.
_AT_ONCE = 24
# Read at a subtitle's place in one go: its header and, nearly always,
# all of it.
_BLOCK_READ = 2048


class _NotThisWay(Exception):
    """This file isn't read through its index (the reason is the text)."""


def _id(buf: bytes, at: int) -> Tuple[int, int]:
    """An element's ID at `at` (its marker bits kept) and its length."""
    first = buf[at]
    for n, mask in ((1, 0x80), (2, 0x40), (3, 0x20), (4, 0x10)):
        if first & mask:
            return int.from_bytes(buf[at:at + n], "big"), n
    raise _NotThisWay("not an element")


def _size(buf: bytes, at: int) -> Tuple[Optional[int], int]:
    """An element's size at `at` and that number's length; None for a
    size left unknown (a file still being written)."""
    first = buf[at]
    for n in range(1, 9):
        mask = 0x80 >> (n - 1)
        if first & mask:
            value = int.from_bytes(buf[at:at + n], "big") & ((1 << (7 * n)) - 1)
            return (None if value == (1 << (7 * n)) - 1 else value), n
    raise _NotThisWay("not a size")


def _children(buf: bytes) -> Iterator[Tuple[int, bytes]]:
    """The elements inside one already in hand: (ID, its bytes)."""
    at = 0
    while at < len(buf):
        eid, n = _id(buf, at)
        size, m = _size(buf, at + n)
        start = at + n + m
        if size is None or start + size > len(buf):
            raise _NotThisWay("an element runs past its parent")
        yield eid, buf[start:start + size]
        at = start + size


def _uint(b: bytes) -> int:
    return int.from_bytes(b, "big")


class _File:
    """The file, read at a place by any of the threads at once: each
    thread has its own handle on it (a place and a read are two steps;
    Windows has no one-step read at a place)."""

    def __init__(self, path: str):
        self.path = path
        self.size = os.path.getsize(path)
        self._mine = threading.local()
        self._handles: list = []
        self._lock = threading.Lock()

    def close(self) -> None:
        with self._lock:
            handles, self._handles = self._handles, []
        for fh in handles:
            try:
                fh.close()
            except OSError:
                pass

    def read(self, at: int, n: int) -> bytes:
        if at < 0 or at >= self.size:
            raise _NotThisWay("a place past the end of the file")
        fh = getattr(self._mine, "fh", None)
        if fh is None:
            fh = open(self.path, "rb", buffering=0)
            self._mine.fh = fh
            with self._lock:
                self._handles.append(fh)
        fh.seek(at)
        out = b""
        while len(out) < n:
            more = fh.read(n - len(out))
            if not more:
                break
            out += more
        return out

    def header(self, at: int) -> Tuple[int, Optional[int], int]:
        """The element at `at`: its ID, its size, where its inside begins."""
        buf = self.read(at, 12)
        eid, n = _id(buf, 0)
        size, m = _size(buf, n)
        return eid, size, at + n + m

    def element(self, at: int, want: int, most: int) -> bytes:
        """The whole inside of the element at `at`, which must be `want`."""
        eid, size, inside = self.header(at)
        if eid != want or size is None or size > most:
            raise _NotThisWay("not where the file said it was")
        buf = self.read(inside, size)
        if len(buf) != size:
            raise _NotThisWay("cut short")
        return buf


def _places(f: _File) -> Tuple[int, Dict[int, int]]:
    """Where the segment's inside begins, and where its seek head says
    the parts of the file are (ID -> place in the file)."""
    eid, size, inside = f.header(0)
    if eid != _EBML or size is None:
        raise _NotThisWay("not a Matroska file")
    eid, _size_unused, seg = f.header(inside + size)
    if eid != _SEGMENT:
        raise _NotThisWay("no segment")
    found: Dict[int, int] = {}
    at = seg
    # The seek head is among the first few elements (a Void may precede it).
    for _ in range(4):
        eid, size, inside = f.header(at)
        if size is None:
            break
        if eid == _SEEK_HEAD:
            if size > _MOST_INDEX:
                break
            for sid, seek in _children(f.read(inside, size)):
                if sid != _SEEK:
                    continue
                which = where = None
                for cid, body in _children(seek):
                    if cid == _SEEK_ID:
                        which = _uint(body)
                    elif cid == _SEEK_POSITION:
                        where = _uint(body)
                if which is not None and where is not None:
                    found.setdefault(which, seg + where)
            break
        if eid == _CLUSTER:
            break
        at = inside + size
    if _CUES not in found or _TRACKS not in found:
        raise _NotThisWay("no seek head naming the index and the tracks")
    return seg, found


def _track(f: _File, places: Dict[int, int], ordinal: int) -> Tuple[int, Optional[bytes], bool, str, bytes]:
    """The Nth subtitle track: its number, how its text is packed (bytes
    stripped from the front of each to put back; zlib), what kind of
    text it is, and what the file keeps for the whole track (a styled
    track's styles)."""
    n = -1
    for eid, entry in _children(f.element(places[_TRACKS], _TRACKS, _MOST_INDEX)):
        if eid != _TRACK_ENTRY:
            continue
        number = kind = None
        codec = ""
        encodings = None
        private = b""
        for cid, body in _children(entry):
            if cid == _TRACK_NUMBER:
                number = _uint(body)
            elif cid == _TRACK_TYPE:
                kind = _uint(body)
            elif cid == _CODEC_ID:
                codec = body.decode("ascii", "replace").rstrip("\x00")
            elif cid == _CODEC_PRIVATE:
                private = body
            elif cid == _CONTENT_ENCODINGS:
                encodings = body
        if kind != _SUBTITLE_TRACK:
            continue
        n += 1
        if n != ordinal:
            continue
        if number is None or (codec != _TEXT_CODEC and codec not in _STYLED_CODECS):
            raise _NotThisWay(f"the track is {codec or 'unnamed'}, not text")
        prefix, zipped = None, False
        if encodings is not None:
            packs = [body for cid, body in _children(encodings) if cid == _CONTENT_ENCODING]
            if len(packs) != 1:
                raise _NotThisWay("packed more than one way")
            scope, kind_, algo, settings = 1, 0, 0, b""
            for cid, body in _children(packs[0]):
                if cid == _CONTENT_ENCODING_SCOPE:
                    scope = _uint(body)
                elif cid == _CONTENT_ENCODING_TYPE:
                    kind_ = _uint(body)
                elif cid == _CONTENT_COMPRESSION:
                    for kid, kbody in _children(body):
                        if kid == _CONTENT_COMP_ALGO:
                            algo = _uint(kbody)
                        elif kid == _CONTENT_COMP_SETTINGS:
                            settings = kbody
            if kind_ != 0 or not scope & 1:
                raise _NotThisWay("encrypted, or packed in a way not read here")
            if algo == 0:
                zipped = True
            elif algo == 3:
                prefix = settings
            else:
                raise _NotThisWay("packed in a way not read here")
        return number, prefix, zipped, codec, private
    raise _NotThisWay("no such subtitle track")


def _scale(f: _File, places: Dict[int, int]) -> int:
    """Nanoseconds in one of the file's time units (a million unless said)."""
    if _INFO in places:
        for eid, body in _children(f.element(places[_INFO], _INFO, _MOST_INDEX)):
            if eid == _TIMESTAMP_SCALE:
                return _uint(body) or 1_000_000
    return 1_000_000


def _index(f: _File, places: Dict[int, int], number: int) -> List[Tuple[int, int, int, Optional[int]]]:
    """Every subtitle of the track the index lists: (its time, its
    cluster's place, its place in the cluster, its length or None)."""
    out = []
    for eid, point in _children(f.element(places[_CUES], _CUES, _MOST_INDEX)):
        if eid != _CUE_POINT:
            continue
        when = None
        spots = []
        for cid, body in _children(point):
            if cid == _CUE_TIME:
                when = _uint(body)
            elif cid == _CUE_TRACK_POSITIONS:
                spots.append(body)
        if when is None:
            continue
        for spot in spots:
            track = cluster = rel = length = None
            for cid, body in _children(spot):
                if cid == _CUE_TRACK:
                    track = _uint(body)
                elif cid == _CUE_CLUSTER_POSITION:
                    cluster = _uint(body)
                elif cid == _CUE_RELATIVE_POSITION:
                    rel = _uint(body)
                elif cid == _CUE_DURATION:
                    length = _uint(body)
            if track != number:
                continue
            if cluster is None or rel is None:
                raise _NotThisWay("the index doesn't say where in the cluster")
            out.append((when, cluster, rel, length))
    if not out:
        raise _NotThisWay("the index lists none of this track's subtitles")
    return out


def _cluster(f: _File, at: int) -> Tuple[int, int]:
    """The cluster at `at`: where its inside begins, and its time."""
    buf = f.read(at, 96)
    eid, n = _id(buf, 0)
    if eid != _CLUSTER:
        raise _NotThisWay("no cluster where the index points")
    _unused, m = _size(buf, n)
    inside = n + m
    # Its time is among its first elements.
    pos = inside
    for _ in range(6):
        if pos + 2 > len(buf):
            break
        cid, n = _id(buf, pos)
        size, m = _size(buf, pos + n)
        if size is None:
            break
        if cid == _TIMESTAMP:
            return at + inside, _uint(buf[pos + n + m:pos + n + m + size])
        if cid in (_SIMPLE_BLOCK, _BLOCK_GROUP):
            break
        pos += n + m + size
    raise _NotThisWay("a cluster without its time")


def _element_at(f: _File, at: int) -> Tuple[int, bytes]:
    """The subtitle's element at `at` (a block, or a group holding one):
    its ID and its inside."""
    buf = f.read(at, _BLOCK_READ)
    eid, n = _id(buf, 0)
    size, m = _size(buf, n)
    if size is None or size > _MOST_BLOCK or eid not in (_SIMPLE_BLOCK, _BLOCK_GROUP):
        raise _NotThisWay("no block where the index points")
    body = buf[n + m:n + m + size]
    if len(body) < size:                    # longer than one read: the rest
        body += f.read(at + len(buf), size - len(body))
    if len(body) != size:
        raise _NotThisWay("cut short")
    return eid, body


def _block(body: bytes, number: int) -> Tuple[int, bytes]:
    """A block's time within its cluster and what it holds."""
    track, n = _size(body, 0)
    if track != number or len(body) < n + 3:
        raise _NotThisWay("the index points at another track's block")
    if body[n + 2] & 0x06:
        raise _NotThisWay("laced")
    return int.from_bytes(body[n:n + 2], "big", signed=True), body[n + 3:]


_OVERRIDE = re.compile(r"\{\\[^}]*\}")
_FONT = re.compile(r"</?font[^>]*>", re.IGNORECASE)


def _text(raw: bytes) -> str:
    """A subtitle's words as a caption: lines kept, nothing a WebVTT
    file would take for the end of the caption (an empty line), and
    without the placing and font marks an SRT may carry (italics, bold
    and underline stay)."""
    text = raw.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
    text = _FONT.sub("", _OVERRIDE.sub("", text))
    lines = [ln.rstrip() for ln in text.split("\n")]
    return "\n".join(ln for ln in lines if ln.strip())


def _raw(raw: bytes) -> str:
    """A subtitle's words as they are stored: its lines, and no empty
    one (which would end it early in an SRT file too)."""
    text = raw.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(ln for ln in text.split("\n") if ln.strip())


def _styles(private: bytes) -> Dict[str, str]:
    """A styled track's styles, from what the file keeps for the track:
    name -> the marks a line of that style starts with ("b", "i", "u",
    in that order), as ffmpeg takes them (anything but 0 is on)."""
    out: Dict[str, str] = {}
    fields: List[str] = []
    in_styles = False
    for line in private.decode("utf-8", "replace").replace("\r", "").split("\n"):
        line = line.strip()
        if line.startswith("["):
            in_styles = line.lower() in ("[v4+ styles]", "[v4 styles]", "[v4 styles+]")
            continue
        if not in_styles:
            continue
        if line.lower().startswith("format:"):
            fields = [x.strip().lower() for x in line.split(":", 1)[1].split(",")]
        elif line.lower().startswith("style:") and fields:
            values = [x.strip() for x in line.split(":", 1)[1].split(",")]
            got = dict(zip(fields, values))

            def on(key: str) -> bool:
                try:
                    return int(got.get(key, "0") or "0") != 0
                except ValueError:
                    return False
            name = got.get("name", "")
            if name and name not in out:
                out[name] = "".join(c for c, key in (("b", "bold"), ("i", "italic"), ("u", "underline")) if on(key))
    return out


_STYLE_MARK = re.compile(r"\\([bisu])([01\\}])")


def _styled(raw: bytes, styles: Dict[str, str]) -> str:
    """A styled subtitle (the file's "ReadOrder,Layer,Style,Name,
    MarginL,MarginR,MarginV,Effect,Text") as a caption, the way ffmpeg
    makes one: the style's bold, italic and underline, then the text
    with its own; a new line at \\N; every other mark dropped."""
    parts = raw.decode("utf-8", "replace").split(",", 8)
    if len(parts) < 9:
        raise _NotThisWay("a styled subtitle with fields missing")
    style, buf = parts[2], parts[8].rstrip("\r\n")
    out: List[str] = []
    open_: List[str] = []

    def start(name: str) -> None:
        for c in styles.get(name or "Default", ""):
            out.append(f"<{c}>")
            open_.append(c)

    def close(c: str = "") -> None:
        """Down to and with `c` (everything, without one)."""
        if c:
            if c not in open_:
                return
            to = len(open_) - 1 - open_[::-1].index(c)
        else:
            to = 0
        while len(open_) > to:
            out.append(f"</{open_.pop()}>")

    start(style)
    i, n = 0, len(buf)
    while i < n:
        if buf[i] == "\\" and i + 1 < n and buf[i + 1] in "nN":
            out.append("\n")
            i += 2
        elif buf.startswith("{\\", i):
            i += 1
            while i < n and buf[i] == "\\":
                m = _STYLE_MARK.match(buf, i)
                if m:
                    c, how = m.group(1), m.group(2)
                    if c != "s":                       # struck through: WebVTT has none
                        if how == "1":
                            open_.append(c)
                            out.append(f"<{c}>")
                        else:
                            close(c)
                    i += 3 if how in "01" else 2
                    continue
                if buf.startswith("\\r", i):
                    j = i + 2
                    while j < n and buf[j] not in "\\}":
                        j += 1
                    close()
                    start(buf[i + 2:j])
                    i = j
                    continue
                j = i + 1
                while j < n and buf[j] not in "\\}":
                    j += 1
                i = j
            if i >= n or buf[i] != "}":
                break                                  # a mark never closed: the rest is not shown
            i += 1
        else:
            out.append(buf[i])
            i += 1
    close()
    text = "".join(out)
    return "\n".join(ln.rstrip() for ln in text.split("\n") if ln.strip())


def read_track(path: str, ordinal: int, as_stored: bool = False) -> Optional[List[Cue]]:
    """The captions of the file's Nth subtitle track (0 is the first, as
    ffmpeg's 0:s:N), in order of time; None when the file isn't one this
    reads (the caller then asks ffmpeg for the track, which reads the
    whole file). `as_stored`: an SRT track's words untouched (its marks
    kept); None for a track that isn't one."""
    try:
        f = _File(path)
    except OSError as e:
        _log.debug("%s not opened: %s", path, e)
        return None
    try:
        seg, places = _places(f)
        number, prefix, zipped, codec, private = _track(f, places, int(ordinal))
        styled = codec in _STYLED_CODECS
        if styled and as_stored:
            raise _NotThisWay("not an SRT track")
        styles = _styles(private) if styled else {}
        scale = _scale(f, places)
        listed = _index(f, places, number)
        found: List[Tuple[int, Optional[int], str]] = []
        with ThreadPoolExecutor(max_workers=_AT_ONCE) as pool:
            wheres = sorted({seg + cluster for _when, cluster, _rel, _length in listed})
            clusters = dict(zip(wheres, pool.map(lambda at: _cluster(f, at), wheres)))
            # In the order they lie in the file.
            listed.sort(key=lambda c: (c[1], c[2]))
            bodies = pool.map(lambda c: _element_at(f, clusters[seg + c[1]][0] + c[2]), listed)
            for (when, cluster, _rel, length), (eid, body) in zip(listed, bodies):
                base = clusters[seg + cluster][1]
                if eid == _BLOCK_GROUP:
                    block = None
                    for cid, part in _children(body):
                        if cid == _BLOCK:
                            block = part
                        elif cid == _BLOCK_DURATION:
                            length = _uint(part)
                    if block is None:
                        raise _NotThisWay("a block group with no block")
                    body = block
                offset, data = _block(body, number)
                if base + offset != when:
                    raise _NotThisWay("a block's time isn't the index's")
                if prefix:
                    data = prefix + data
                if zipped:
                    data = zlib.decompress(data)
                data = data.rstrip(b"\x00")          # some files end each one with a zero byte
                text = _styled(data, styles) if styled else _raw(data) if as_stored else _text(data)
                if not text:
                    continue
                found.append(((base + offset) * scale // 1_000_000,
                              None if length is None else length * scale // 1_000_000, text))
    except (_NotThisWay, IndexError, ValueError, OSError, zlib.error) as e:
        _log.info("subtitles of %s not read through its index (%s)", os.path.basename(path), e)
        return None
    finally:
        f.close()
    found.sort(key=lambda c: c[0])
    cues: List[Cue] = []
    for i, (start, length, text) in enumerate(found):
        if length is None:
            # No length of its own: until the next one, a few seconds at most.
            nxt = found[i + 1][0] if i + 1 < len(found) else start + _LONGEST_UNTIMED_MS
            length = max(1, min(_LONGEST_UNTIMED_MS, nxt - start))
        cues.append((start, start + length, text))
    return cues or None


def _stamp(ms: int) -> str:
    h, rest = divmod(max(0, int(ms)), 3_600_000)
    m, rest = divmod(rest, 60_000)
    s, ms = divmod(rest, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def write_vtt(cues: List[Cue], out_path: str) -> None:
    """The captions as a WebVTT file."""
    with open(out_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("WEBVTT\n\n")
        for start, end, text in cues:
            fh.write(f"{_stamp(start)} --> {_stamp(end)}\n{text}\n\n")


def read_srt(path: str, ordinal: int) -> Optional[str]:
    """The file's Nth subtitle track as SRT text, when it is an SRT
    track: its words as they are stored, numbered and timed. None when
    the file isn't read this way (or the track isn't SRT)."""
    cues = read_track(path, ordinal, as_stored=True)
    if not cues:
        return None

    def stamp(ms: int) -> str:
        return _stamp(ms).replace(".", ",")
    return "".join(f"{i}\n{stamp(a)} --> {stamp(b)}\n{text}\n\n" for i, (a, b, text) in enumerate(cues, 1))
