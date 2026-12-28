"""Subtitle text written as web code, made plain.

Subtitles made from TV captions often keep characters as HTML entities:
">> HELLO." stored as "&gt;&gt; HELLO." in an SRT track. A WebVTT reader
turns those back (a browser, mpv's WebVTT decoder); an SRT reader shows
them as written. Whenever the server writes subtitles itself (the
WebVTT for a stream, the subtitle tracks of a phone copy) the text is
made plain first (twice-escaped text too), then escaped once the way
WebVTT expects ("&", and "<" and ">" outside its tags). Escaped once is
what every reader turns back: FFmpeg 7.1's WebVTT reader (the server's)
drops a bare ">>" with the text after it, so ">" is never left bare.
"""
from __future__ import annotations

import html
import os
import re

# WebVTT's own markup, kept as tags: <i> <b> <u> <c.x> <v Name> <lang en>
# <ruby> <rt> and timestamps <00:01.000>.
_VTT_TAG = re.compile(r"</?(?:i|b|u|c|v|lang|ruby|rt)(?:[.\s][^<>]*)?>|<\d[\d:.]*>")


def plain(text: str) -> str:
    """Entities turned back into characters (twice-escaped ones too)."""
    for _ in range(3):
        unescaped = html.unescape(text)
        if unescaped == text:
            break
        text = unescaped
    return text.replace(" ", " ")


def vtt_cue_text(text: str) -> str:
    """A cue's text, plain, then escaped once for WebVTT: "&", "<" and
    ">" everywhere but in WebVTT's own tags."""
    text = plain(text)
    out = []
    pos = 0
    for m in _VTT_TAG.finditer(text):
        out.append(_escape(text[pos:m.start()]))
        out.append(m.group(0))
        pos = m.end()
    out.append(_escape(text[pos:]))
    return "".join(out)


def _escape(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def clean_vtt(body: str) -> str:
    """A WebVTT file with every cue's text made plain (header, cue ids,
    timings and NOTE blocks untouched)."""
    lines = body.split("\n")
    out = []
    in_cue = False
    for line in lines:
        if "-->" in line:
            in_cue = True
            out.append(line)
            continue
        if not line.strip():
            in_cue = False
            out.append(line)
            continue
        out.append(vtt_cue_text(line) if in_cue else line)
    return "\n".join(out)


def clean_vtt_file(path: str) -> bool:
    """Rewrite a WebVTT file in place when any cue changes. True if it did."""
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        body = f.read()
    cleaned = clean_vtt(body)
    if cleaned == body:
        return False
    tmp = path + ".clean"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(cleaned)
    os.replace(tmp, path)
    return True
