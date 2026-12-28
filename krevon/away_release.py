"""The Away-from-home program for a Linux TV, from the release.

A TV that leaves the house reaches its server through a small program
(krevon-away). A Mac, Windows or Apple TV player carries it. A Linux TV
is installed from source and has none: it fetched the program from its
server once paired, which is no help to a TV that is being set up away
from home with an invite and has never met its server.

So the release carries the program for Linux (the same builds the
server's image holds for its TVs), listed in the release's manifest with
their checksums, and the Linux installer fetches the one for this
machine. It is kept only if the manifest's signature is Krevon's
(install/release-signing-key.pem) and the file is the one the manifest
names. Anything else, and nothing is installed: the TV then gets the
program from its server after pairing, as before.

    python -m krevon.away_release        (run by install.sh)
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from typing import Any, Callable, Dict, Optional

SOURCE_CONF = os.path.join("install", "release-source.conf")
TIMEOUT_S = 60


def release_url() -> str:
    """Krevon's download site, from install/release-source.conf
    (KREVON_RELEASE_SOURCE overrides it for one run). "" when emptied."""
    env = (os.environ.get("KREVON_RELEASE_SOURCE") or "").strip()
    if env:
        return env.rstrip("/")
    try:
        with open(SOURCE_CONF, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line.startswith("RELEASE_URL="):
                    return line.split("=", 1)[1].strip().strip('"').rstrip("/")
    except OSError:
        pass
    return ""


def _get(url: str) -> bytes:
    import urllib.request
    from krevon import USER_AGENT
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:  # noqa: S310 (https, the release site)
        return r.read()


def fetch(base: Optional[str] = None, version: Optional[str] = None,
          get: Callable[[str], bytes] = _get, kind: Optional[str] = None,
          dest: Optional[str] = None) -> Dict[str, Any]:
    """Fetch this machine's program from the release of this version.
    Returns {"ok": bool, "said": words for the installer's line}. Never
    raises: an install goes on without it."""
    from krevon import __version__, away_net, away_player, release_signature
    kind = kind or away_net.kind()
    version = version or __version__
    dest = dest or os.path.join(away_player.BIN_DIR, away_net.BINARY)
    if not kind.startswith("linux-"):
        return {"ok": True, "said": "This player carries the program for Away from home."}
    if os.path.isfile(dest):
        return {"ok": True, "said": "The program for Away from home is already here."}
    base = (base if base is not None else release_url()).rstrip("/")
    if not base.startswith("https://"):
        return {"ok": False, "said": "No download site is set, so the program for Away from home "
                                     "will come from your server once this TV is paired."}
    later = " It will come from your server once this TV is paired."
    try:
        folder = f"{base}/{version}"
        manifest = get(f"{folder}/manifest.json")
        signature = get(f"{folder}/manifest.json.sig")
    except Exception:  # noqa: BLE001
        return {"ok": False, "said": "The release couldn't be reached for the Away from home program." + later}
    # The manifest has to be Krevon's before anything it names is trusted.
    try:
        with open(release_signature.default_public_key_path(), encoding="utf-8") as f:
            key = release_signature.public_key_from_pem(f.read())
        signed = release_signature.verify(manifest, signature, key)
    except Exception:  # noqa: BLE001
        signed = False
    if not signed:
        return {"ok": False, "said": "The release's list couldn't be checked, so the Away from home "
                                     "program was not fetched." + later}
    try:
        listed = json.loads(manifest.decode("utf-8"))
    except Exception:  # noqa: BLE001
        listed = {}
    stem = "away_" + kind.replace("-", "_")
    name, want = str(listed.get(stem + "_file") or ""), str(listed.get(stem + "_sha256") or "")
    if not name or len(want) != 64 or "/" in name or ".." in name:
        return {"ok": False, "said": "This release has no Away from home program for this kind of "
                                     "computer." + later}
    try:
        data = get(f"{folder}/{name}")
    except Exception:  # noqa: BLE001
        return {"ok": False, "said": "The Away from home program couldn't be downloaded." + later}
    if hashlib.sha256(data).hexdigest() != want:
        return {"ok": False, "said": "The Away from home program didn't arrive whole, so it was not kept." + later}
    try:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        tmp = dest + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o755)
        os.replace(tmp, dest)
    except OSError as e:
        return {"ok": False, "said": f"The Away from home program couldn't be saved ({type(e).__name__})." + later}
    return {"ok": True, "said": "The program for Away from home is in place: this TV can be set up "
                                "with an invite, away from home."}


def main() -> int:
    got = fetch()
    print(got["said"])
    return 0          # never fails an install


if __name__ == "__main__":
    sys.exit(main())
