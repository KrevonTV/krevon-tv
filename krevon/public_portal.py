"""Portal from anywhere: what the public address serves (2026-12-13).

With "Portal from anywhere" on, the server answers on the public internet
at its Tailscale name (krevon/away_net.py; Tailscale Funnel), so its owner
can open the portal in any browser, with nothing installed. That address is
for managing the server: its pages, signing in, and what those pages ask.
It is Admin's door only: the Watch pages are not shown there at all
(2026-12-14; until then they opened with a note that nothing plays). A
person who looks after the server is taken to Admin; anyone else is told
where watching is.

It is NOT for the TVs and phones, which reach the server on the owner's
network and at home. So a request that came in the public way (the program
that passes it on marks it, X-Krevon-Public) is refused everything a device
uses: video and music, the database and the station files a TV syncs, the
key that unlocks the media library, pairing and joining, the app updates,
first-run set-up. Each of those has its own lock already (a paired device's
token, a sign-in); this takes them off the public address altogether, and
keeps video off a link Tailscale limits the speed of.

The mark only ever takes away: a request that carries it from anywhere else
is refused the same things and gains nothing.
"""
from __future__ import annotations

HEADER = "x-krevon-public"

# What a TV or a phone uses, and what plays or streams.
REFUSED_PREFIXES = (
    "/media/",                       # video, music, subtitles
    "/livetv/", "/system/livetv/",   # Live TV streams
    "/radio/",
    "/system/ppv/stream", "/ppv/stream",
    "/system/db",                    # the database a TV syncs
    "/system/confs", "/system/runtime-assets",
    "/system/credentials",           # the key to the media library
    "/auth/users-snapshot",          # the sign-ins a TV keeps a copy of
    # A device asking to pair, or for its place on the network (an
    # admin's side of both stays: approving, unpairing, invites).
    "/system/pairing/request", "/system/pairing/poll", "/system/pairing/sign-in",
    "/system/pairing/whoami", "/system/pairing/status",
    "/system/away/offer", "/system/away/join", "/system/away/leave",
    "/system/away/helper", "/system/away/invite/redeem",
    "/player/cmd/",                  # a TV asking for its commands
    "/updates/",                     # the apps' updates
    "/system/setup",                 # first-run set-up
)
# Anywhere in the address: the pieces of a stream made for a browser.
REFUSED_PARTS = ("/hls/",)

WORDS = ("This address is for managing your Krevon server. TVs, phones and anything that "
         "plays reach the server through the Krevon apps.")

# Neither side's (it wears the menu of the side it was opened from): shown.
PAGES_KEPT = ("/static/about.html",)


def page_not_shown(path: str, side: str) -> bool:
    """A page the public address doesn't show: one of Watch's
    (krevon/sides.py: `side` is the page's)."""
    return side == "watch" and path not in PAGES_KEPT


def watch_page() -> str:
    """What a person who only watches sees at the public address, in
    place of any Watch page: where watching is."""
    return (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\">"
        "<title>Krevon</title>"
        "<link rel=\"stylesheet\" href=\"/static/themes/default.css?v=portal7\">"
        "<style>body{min-height:100vh;margin:0;display:flex;align-items:center;"
        "justify-content:center;background:var(--krevon-bg,#0d0d0d);color:var(--krevon-fg,#eee);"
        "font-family:ui-sans-serif,system-ui,-apple-system,sans-serif}"
        ".card{background:var(--krevon-card-bg,#181818);border:1px solid var(--krevon-border,#2a2a2a);"
        "border-radius:12px;padding:32px 36px;max-width:26em;margin:1em;"
        "box-shadow:0 12px 48px rgba(0,0,0,0.45)}"
        ".card h1{margin:0 0 12px 0;font-size:24px;color:var(--krevon-accent,#6ea8fe)}"
        ".card p{line-height:1.5;margin:0 0 1em 0}"
        ".card button{font:inherit;color:var(--krevon-accent,#6ea8fe);background:none;border:0;"
        "padding:0;cursor:pointer;text-decoration:underline}</style></head>"
        "<body><div class=\"card\"><h1>Nothing to watch here</h1>"
        "<p>This address is for looking after the server from anywhere. To watch, use the "
        "Krevon app, or open the server on your home network.</p>"
        "<p style=\"margin:0\"><button type=\"button\" onclick=\"fetch('/auth/logout',"
        "{method:'POST',credentials:'same-origin'}).finally(function(){location.href="
        "'/static/login.html';})\">Sign out</button></p></div></body></html>"
    )


def is_public(headers) -> bool:
    """The request came in from the public internet (Portal from anywhere)."""
    try:
        return (headers.get(HEADER) or "").strip() == "1"
    except Exception:  # noqa: BLE001
        return False


def refused(path: str) -> bool:
    """Whether the public address refuses this path."""
    p = path or ""
    for pre in REFUSED_PREFIXES:
        # That address itself, or anything under it: "/system/pairing/request"
        # is a device's, "/system/pairing/requests" is the admin's list.
        if p == pre or p.startswith(pre if pre.endswith("/") else pre + "/"):
            return True
    if any(part in p for part in REFUSED_PARTS):
        return True
    # A library file sent whole to a browser (a song; a movie file):
    # nothing plays through the public address.
    return p.startswith("/library/entries/") and p.endswith("/stream")
