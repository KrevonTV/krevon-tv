"""The YouTube downloader, set up and kept up to date from the Commercial Vault
(2026-12-09).

YouTube changes how its pages work every few weeks and yt-dlp follows with
releases of its own; YouTube also wants a JavaScript runtime (Deno) to work
out its video addresses. Neither ships with Krevon: a shipped yt-dlp was
always months behind YouTube, and Krevon does not hand out a YouTube
downloader. The first time an admin wants the YouTube import they press
"Set up YouTube import", which downloads both (setup()); a YouTube job is
refused until then (ready()). A developer's checkout with yt-dlp installed
in its Python uses that one until a copy is downloaded.

The server keeps its copies under runtime/tools/, which survives image
rebuilds and app updates on Docker, Mac and Windows alike:

  runtime/tools/yt-dlp/<version>/yt-dlp      yt-dlp's single-file release:
      a zip of the Python package, imported in the server's own Python, so
      one file serves every platform
  runtime/tools/deno/<version>/deno[.exe]    Deno's build for this machine

They come only from the projects' GitHub releases (github.com/yt-dlp/yt-dlp,
github.com/denoland/deno), and a file is used only when it matches the
release's own checksum file, and the checksum GitHub records for it when
GitHub has one (it does for every file uploaded since mid-2025). The
version in use and the one before it are kept (Go back); older ones are
removed.

Tell, don't install: once a week, and when a YouTube download fails the way
it does when YouTube has changed, the server asks GitHub for the latest
versions, and the Commercial Vault says an update is available. Nothing is
installed until an admin presses Update, unless "Keep the YouTube downloader
up to date automatically" is switched on. A server that has never used the
YouTube import asks GitHub nothing.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from typing import Any, Dict, List, Optional, Tuple

from krevon.agent_supervisor import supervised

_log = logging.getLogger("Krevon.youtube_tools")

STATE_PATH = os.path.join("runtime", "youtube_tools.json")
TOOLS_DIR = os.path.join("runtime", "tools")
CHECK_EVERY_SECONDS = 7 * 24 * 3600
# After a download failed the way it does when YouTube changed: ask again,
# but not more often than this.
RECHECK_AFTER_FAILURE_SECONDS = 6 * 3600
STARTUP_DELAY_SECONDS = 900
TICK_SECONDS = 3600
TIMEOUT_SECONDS = 60
MAX_RELEASE_JSON_BYTES = 2 * 1024 * 1024
MAX_SUMS_BYTES = 64 * 1024
_CHUNK = 1024 * 1024

YTDLP = "yt-dlp"
DENO = "deno"
TOOLS = (YTDLP, DENO)
NAMES = {YTDLP: "yt-dlp", DENO: "Deno"}
_RELEASES = {
    YTDLP: "https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest",
    DENO: "https://api.github.com/repos/denoland/deno/releases/latest",
}
_MAX_BYTES = {YTDLP: 40 * 1024 * 1024, DENO: 200 * 1024 * 1024}
_VERSION_RE = re.compile(r"^v?(\d{1,4}(?:\.\d{1,4}){1,3})$")
_HEX64 = re.compile(r"\b[0-9a-fA-F]{64}\b")

_state_lock = threading.RLock()
_check_lock = threading.Lock()
_install_lock = threading.Lock()
_installing: Dict[str, Optional[str]] = {"tool": None}
_load_lock = threading.Lock()
_loaded_from: Dict[str, Optional[str]] = {"path": None}
_builtin_deno: Dict[str, Any] = {}


class ToolError(Exception):
    """A check or an install that did not work; the message is shown as is."""


# ---------------------------------------------------------------------------
# Versions
# ---------------------------------------------------------------------------

def version_key(version: Optional[str]) -> Tuple[int, ...]:
    """(2026, 12, 6) for "2026.12.06" and "2026.12.6"; () for anything else."""
    m = _VERSION_RE.match(str(version or "").strip())
    if not m:
        return ()
    parts = tuple(int(p) for p in m.group(1).split("."))
    return parts + (0,) * (4 - len(parts))


def is_newer(candidate: Optional[str], than: Optional[str]) -> bool:
    a, b = version_key(candidate), version_key(than)
    return bool(a) and (not b or a > b)


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------

def read_state() -> Dict[str, Any]:
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            st = json.load(f)
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(**changes) -> Dict[str, Any]:
    with _state_lock:
        st = read_state()
        st.update(changes)
        os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
        tmp = STATE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(st, f, indent=1, sort_keys=True)
        os.replace(tmp, STATE_PATH)
        return st


def _installed(st: Dict[str, Any], tool: str) -> Dict[str, Optional[str]]:
    rec = (st.get("installed") or {}).get(tool) or {}
    return {"current": rec.get("current"), "previous": rec.get("previous")}


def _set_installed(tool: str, current: Optional[str], previous: Optional[str]) -> None:
    with _state_lock:
        inst = dict(read_state().get("installed") or {})
        inst[tool] = {"current": current, "previous": previous}
        _write_state(installed=inst)


def auto_update() -> bool:
    return bool(read_state().get("auto"))


def set_auto_update(on: bool) -> Dict[str, Any]:
    _write_state(auto=bool(on))
    _log.info("YouTube downloader: automatic updates %s", "on" if on else "off")
    if on:
        _write_state(used=True)
        check_in_background()
    return status()


# ---------------------------------------------------------------------------
# Where things are
# ---------------------------------------------------------------------------

def _dir(tool: str, version: str) -> str:
    return os.path.join(TOOLS_DIR, tool, version)


def _deno_exe() -> str:
    return "deno.exe" if sys.platform == "win32" else "deno"


def _file(tool: str, version: str) -> str:
    return os.path.join(_dir(tool, version), YTDLP if tool == YTDLP else _deno_exe())


def _have(tool: str, version: Optional[str]) -> bool:
    return bool(version) and os.path.isfile(_file(tool, version))


def deno_asset_name() -> Optional[str]:
    """The zip Deno publishes for this machine, or None if it has none."""
    system = platform.system()
    machine = platform.machine().lower()
    arch = {"x86_64": "x86_64", "amd64": "x86_64",
            "arm64": "aarch64", "aarch64": "aarch64"}.get(machine)
    if not arch:
        return None
    triple = {"Linux": "unknown-linux-gnu", "Darwin": "apple-darwin",
              "Windows": "pc-windows-msvc"}.get(system)
    if not triple:
        return None
    return f"deno-{arch}-{triple}.zip"


def builtin_ytdlp_version() -> Optional[str]:
    try:
        from importlib import metadata
        return metadata.version("yt-dlp")
    except Exception:  # noqa: BLE001 — not installed
        return None


def _deno_version_of(path: str) -> Optional[str]:
    try:
        out = subprocess.run([path, "--version"], capture_output=True, text=True,
                             timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.match(r"deno (\d+\.\d+\.\d+)", (out.stdout or "").strip())
    return m.group(1) if (out.returncode == 0 and m) else None


def builtin_deno() -> Tuple[Optional[str], Optional[str]]:
    """(path, version) of a Deno installed on the machine itself, if any."""
    if "path" not in _builtin_deno:
        path = shutil.which("deno")
        _builtin_deno["path"] = path
        _builtin_deno["version"] = _deno_version_of(path) if path else None
    return _builtin_deno["path"], _builtin_deno["version"]


def in_use(tool: str, st: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """{"version", "source": downloaded | built in | on this machine | none,
    "path"} for the copy YouTube downloads use now."""
    st = read_state() if st is None else st
    cur = _installed(st, tool)["current"]
    if _have(tool, cur):
        return {"version": cur, "source": "downloaded", "path": _file(tool, cur)}
    if tool == YTDLP:
        v = builtin_ytdlp_version()
        return {"version": v, "source": "built in" if v else "none", "path": None}
    path, v = builtin_deno()
    if path and v:
        return {"version": v, "source": "on this machine", "path": path}
    return {"version": None, "source": "none", "path": None}


def deno_path() -> Optional[str]:
    return in_use(DENO)["path"]


# ---------------------------------------------------------------------------
# Using it
# ---------------------------------------------------------------------------

def load_yt_dlp():
    """The yt_dlp module YouTube downloads should use: the downloaded copy
    when there is one, else the one installed with the server. Switching
    drops the old modules first, so the next download runs the new copy;
    a download already under way keeps the modules it started with."""
    with _load_lock:
        want = in_use(YTDLP)["path"]
        if want:
            want = os.path.abspath(want)
        if "yt_dlp" in sys.modules and _loaded_from["path"] == want:
            return sys.modules["yt_dlp"]
        for name in [n for n in sys.modules
                     if n == "yt_dlp" or n.startswith("yt_dlp.")
                     or n == "yt_dlp_ejs" or n.startswith("yt_dlp_ejs.")]:
            del sys.modules[name]
        old = _loaded_from["path"]
        if old and old in sys.path:
            sys.path.remove(old)
        if want:
            sys.path.insert(0, want)
        importlib.invalidate_caches()
        try:
            mod = importlib.import_module("yt_dlp")
        except Exception as e:  # noqa: BLE001 — a damaged download: fall back
            if not want:
                if isinstance(e, ModuleNotFoundError):
                    raise ToolError(NOT_SET_UP) from None
                raise
            _log.info("YouTube downloader: yt-dlp %s would not load (%s); "
                      "using the one installed with the server", want, e)
            sys.path.remove(want)
            for name in [n for n in sys.modules if n == "yt_dlp" or n.startswith("yt_dlp.")]:
                del sys.modules[name]
            importlib.invalidate_caches()
            mod = importlib.import_module("yt_dlp")
            want = None
        _loaded_from["path"] = want
        return mod


def ytdlp_options() -> Dict[str, Any]:
    """Options every YouTube download adds: the Deno to work out YouTube's
    page scripts with, when there is one."""
    path = deno_path()
    return {"js_runtimes": {"deno": {"path": path}}} if path else {}


# yt-dlp's errors that mean YouTube changed and a newer yt-dlp is the fix.
_OUTDATED = re.compile(
    r"signature extraction failed|nsig extraction|n challenge|"
    r"challenge solving failed|unable to extract|failed to extract any player response|"
    r"requested format is not available|only images are available|"
    r"some formats may be missing|javascript runtime|please report this issue|"
    r"http error 403", re.I)
# ... and the ones a newer yt-dlp does not fix.
_NOT_OUTDATED = re.compile(
    r"private video|video unavailable|has been removed|members-only|"
    r"confirm your age|not available in your country|premieres in|live event will begin",
    re.I)


def looks_outdated(message: str) -> bool:
    return bool(_OUTDATED.search(message or "")) and not _NOT_OUTDATED.search(message or "")


def note_used() -> None:
    if not read_state().get("used"):
        try:
            _write_state(used=True)
        except OSError:
            pass


def note_failure(message: str) -> None:
    """A YouTube download failed the way it does when YouTube changed: say
    so in the Vault, and find out (soon, not every time) whether a newer
    yt-dlp exists; with automatic updates on, that installs it."""
    try:
        _write_state(used=True, last_failure={"at": time.time(), "message": message[:400]})
    except OSError:
        pass
    last = read_state().get("last_check")
    if not isinstance(last, (int, float)) or time.time() - last > RECHECK_AFTER_FAILURE_SECONDS:
        check_in_background()


# ---------------------------------------------------------------------------
# Asking GitHub
# ---------------------------------------------------------------------------

def _user_agent() -> str:
    try:
        from krevon import __version__
    except Exception:  # noqa: BLE001
        __version__ = "?"
    return f"Krevon/{__version__} (YouTube downloader updates; +https://krevon.tv)"


def _open(url: str, accept: Optional[str] = None):
    import urllib.request
    if not url.startswith("https://"):
        raise ToolError(f"refusing a non-https address ({url})")
    headers = {"User-Agent": _user_agent()}
    if accept:
        headers["Accept"] = accept
    req = urllib.request.Request(url, headers=headers)
    return urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS)  # noqa: S310 — https only


def _reason(e: Exception) -> str:
    import urllib.error
    if isinstance(e, urllib.error.HTTPError):
        return f"HTTP {e.code}"
    if isinstance(e, urllib.error.URLError):
        return str(e.reason)
    return str(e) or type(e).__name__


def _read(url: str, limit: int, accept: Optional[str] = None) -> bytes:
    import http.client
    import urllib.error
    try:
        with _open(url, accept) as resp:
            data = resp.read(limit + 1)
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as e:
        raise ToolError(f"GitHub did not answer ({_reason(e)})") from None
    if len(data) > limit:
        raise ToolError(f"{url.rsplit('/', 1)[-1]} is larger than expected")
    return data


def _asset(release: Dict[str, Any], name: str) -> Optional[Dict[str, Any]]:
    for a in release.get("assets") or []:
        if isinstance(a, dict) and a.get("name") == name:
            return a
    return None


def fetch_latest(tool: str) -> Dict[str, Any]:
    """The latest release of `tool` for this machine: version, the file's
    address, size and expected checksum (from the release's checksum file,
    which must agree with GitHub's own checksum of the file when GitHub
    records one)."""
    try:
        release = json.loads(_read(_RELEASES[tool], MAX_RELEASE_JSON_BYTES,
                                   "application/vnd.github+json").decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ToolError(f"GitHub's answer about {NAMES[tool]} is not JSON") from None
    if not isinstance(release, dict):
        raise ToolError(f"GitHub's answer about {NAMES[tool]} is not a release")
    tag = str(release.get("tag_name") or "")
    if not version_key(tag):
        raise ToolError(f"{NAMES[tool]}'s latest release has no version number ({tag!r})")
    version = tag[1:] if tag.startswith("v") else tag
    if tool == YTDLP:
        name, sums_name = YTDLP, "SHA2-256SUMS"
    else:
        name = deno_asset_name()
        if not name:
            raise ToolError(f"Deno has no build for this machine ({platform.system()} "
                            f"{platform.machine()})")
        sums_name = name + ".sha256sum"
    asset, sums = _asset(release, name), _asset(release, sums_name)
    if not asset or not sums:
        raise ToolError(f"{NAMES[tool]} {version} has no {name} with a checksum file")
    text = _read(str(sums.get("browser_download_url") or ""), MAX_SUMS_BYTES).decode(
        "utf-8", "replace")
    expected = None
    for line in text.splitlines():
        # yt-dlp: "<hash>  <name>" per file. Deno: one file, its hash alone
        # or in PowerShell's "Hash : <HASH>" form.
        parts = line.split()
        h = _HEX64.search(line)
        if not h:
            continue
        if tool == YTDLP and (len(parts) < 2 or parts[-1].lstrip("*") != name):
            continue
        expected = h.group(0).lower()
        break
    if not expected:
        raise ToolError(f"{sums_name} does not list {name}")
    digest = str(asset.get("digest") or "")
    if digest.startswith("sha256:") and digest[7:].lower() != expected:
        raise ToolError(f"{name}'s checksum file and GitHub disagree about the file")
    size = int(asset.get("size") or 0)
    if size <= 0 or size > _MAX_BYTES[tool]:
        raise ToolError(f"{name} is not the size expected ({size} bytes)")
    return {"version": version, "name": name, "url": str(asset.get("browser_download_url") or ""),
            "size": size, "sha256": expected, "published": str(release.get("published_at") or "")}


def _due(st: Dict[str, Any], now: float) -> bool:
    last = st.get("last_check")
    return not isinstance(last, (int, float)) or now - last >= CHECK_EVERY_SECONDS


def why_not() -> Optional[str]:
    from krevon import mac_update_relay as _m
    if not _m._is_master():
        return "not a server"
    if _m._setup_pending():
        return "setup is not finished"
    return None


def _ever_used() -> bool:
    st = read_state()
    if st.get("used") or any(_installed(st, t)["current"] for t in TOOLS):
        return True
    try:
        from krevon.commercial_io import CommercialIO
        used = any(j.get("source_type") == "youtube"
                   for j in CommercialIO().list_jobs(limit=500))
    except Exception:  # noqa: BLE001 — can't tell: don't call out
        return False
    if used:
        note_used()
    return used


def updates() -> Dict[str, Dict[str, Any]]:
    """tool -> the newer release on offer (or the first install of Deno)."""
    st = read_state()
    out = {}
    for tool in TOOLS:
        latest = (st.get("latest") or {}).get(tool)
        if not isinstance(latest, dict):
            continue
        cur = in_use(tool, st)
        if is_newer(latest.get("version"), cur["version"]):
            out[tool] = latest
    return out


def run_once(*, force: bool = False, now: Optional[float] = None) -> Dict[str, Any]:
    """Ask GitHub what is latest (weekly, or now when forced); with automatic
    updates on, install what is newer."""
    if not _check_lock.acquire(blocking=False):
        return {"result": "busy", "message": "a check is already running"}
    offers: Dict[str, Dict[str, Any]] = {}
    result, message = "failed", "the check did not finish"
    try:
        reason = why_not()
        if reason:
            return {"result": "skipped", "message": reason}
        if not enabled():
            return {"result": "skipped", "message": "the YouTube import is turned off"}
        if not force and not _ever_used():
            return {"result": "skipped", "message": "the YouTube import has not been used"}
        now = time.time() if now is None else now
        st = read_state()
        if not force and not _due(st, now):
            return {"result": "not due", "message": "checked within the last week"}
        latest = dict(st.get("latest") or {})
        problems = []
        for tool in TOOLS:
            try:
                latest[tool] = fetch_latest(tool)
            except ToolError as e:
                problems.append(str(e))
            except Exception as e:  # noqa: BLE001 — never a warning in normal operation
                problems.append(f"{NAMES[tool]}: {type(e).__name__}: {e}")
        _write_state(latest=latest, last_check=now)
        offers = updates()
        told = dict(read_state().get("told") or {})
        for tool, rel in offers.items():
            if told.get(tool) != rel["version"]:
                told[tool] = rel["version"]
                _log.info("YouTube downloader: %s %s is available (in use: %s)",
                          NAMES[tool], rel["version"], in_use(tool)["version"] or "none")
        if problems:
            result, message = "failed", "; ".join(problems)
            _log.info("YouTube downloader check: %s — trying again later", message)
        elif offers:
            result = "available"
            message = ", ".join(f"{NAMES[t]} {r['version']}" for t, r in offers.items()) + \
                " available"
        else:
            result, message = "up to date", "up to date"
        _write_state(told=told, last_result=result, last_message=message)
    finally:
        _check_lock.release()
    if offers and auto_update():
        for tool in offers:
            try:
                install(tool)
            except ToolError as e:
                _log.info("YouTube downloader: automatic update of %s did not work: %s",
                          NAMES[tool], e)
    return {"result": result, "message": message}


def check_in_background() -> bool:
    if _check_lock.locked():
        return False
    threading.Thread(target=run_once, kwargs={"force": True},
                     name="youtube-tools-check", daemon=True).start()
    return True


# ---------------------------------------------------------------------------
# Installing, going back
# ---------------------------------------------------------------------------

def _download(rel: Dict[str, Any], into: str) -> str:
    import http.client
    import urllib.error
    path = os.path.join(into, rel["name"])
    h = hashlib.sha256()
    got = 0
    try:
        with _open(rel["url"]) as resp, open(path, "wb") as out:
            while True:
                chunk = resp.read(_CHUNK)
                if not chunk:
                    break
                got += len(chunk)
                if got > rel["size"]:
                    raise ToolError(f"{rel['name']} is larger than GitHub said")
                h.update(chunk)
                out.write(chunk)
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as e:
        raise ToolError(f"the download of {rel['name']} did not finish ({_reason(e)})") from None
    if got != rel["size"]:
        raise ToolError(f"the download of {rel['name']} did not finish")
    if h.hexdigest() != rel["sha256"]:
        raise ToolError(f"{rel['name']} does not match its checksum; not used")
    return path


def _place_ytdlp(downloaded: str, version: str, dest: str) -> None:
    try:
        with zipfile.ZipFile(downloaded) as z:
            names = set(z.namelist())
            if "yt_dlp/__init__.py" not in names or "yt_dlp/version.py" not in names:
                raise ToolError("the yt-dlp file is not yt-dlp")
            text = z.read("yt_dlp/version.py").decode("utf-8", "replace")
    except zipfile.BadZipFile:
        raise ToolError("the yt-dlp file is damaged") from None
    m = re.search(r"__version__\s*=\s*['\"]([^'\"]+)['\"]", text)
    if not m or version_key(m.group(1)) != version_key(version):
        raise ToolError(f"the yt-dlp file says it is {m.group(1) if m else 'no version'}, "
                        f"not {version}")
    shutil.move(downloaded, os.path.join(dest, YTDLP))


def _place_deno(downloaded: str, version: str, dest: str) -> None:
    exe = _deno_exe()
    try:
        with zipfile.ZipFile(downloaded) as z:
            if exe not in z.namelist():
                raise ToolError(f"the Deno download has no {exe}")
            with z.open(exe) as src, open(os.path.join(dest, exe), "wb") as out:
                shutil.copyfileobj(src, out, _CHUNK)
    except zipfile.BadZipFile:
        raise ToolError("the Deno download is damaged") from None
    path = os.path.join(dest, exe)
    os.chmod(path, 0o755)
    got = _deno_version_of(path)
    if got != version:
        raise ToolError(f"Deno {version} does not run on this machine"
                        if not got else f"the Deno download says it is {got}, not {version}")


def _prune(tool: str, keep: List[Optional[str]]) -> None:
    base = os.path.join(TOOLS_DIR, tool)
    try:
        names = os.listdir(base)
    except OSError:
        return
    for name in names:
        if name in keep:
            continue
        shutil.rmtree(os.path.join(base, name), ignore_errors=True)


def install(tool: str) -> Dict[str, Any]:
    """Download, check and switch to the latest `tool` the last check found.
    The one in use before becomes the one Go back returns to."""
    if tool not in TOOLS:
        raise ToolError(f"unknown tool {tool!r}")
    if not _install_lock.acquire(blocking=False):
        raise ToolError(f"{NAMES.get(_installing['tool'] or '', 'an update')} is being installed")
    _installing["tool"] = tool
    try:
        rel = (read_state().get("latest") or {}).get(tool)
        if not isinstance(rel, dict) or not rel.get("sha256"):
            rel = fetch_latest(tool)
            latest = dict(read_state().get("latest") or {})
            latest[tool] = rel
            _write_state(latest=latest)
        version = rel["version"]
        if not version_key(version):
            raise ToolError(f"{NAMES[tool]} has no usable version")
        st = read_state()
        cur = _installed(st, tool)["current"]
        if cur == version and _have(tool, version):
            return status()
        before = cur if _have(tool, cur) else None
        if _have(tool, version):
            # Kept from before a Go back: switch to it again, no download.
            _set_installed(tool, version, before)
            _log.info("YouTube downloader: %s %s in use again (kept on disk)", NAMES[tool], version)
            return status()
        dest = _dir(tool, version)
        os.makedirs(os.path.join(TOOLS_DIR, tool), exist_ok=True)
        work = tempfile.mkdtemp(prefix=".new-", dir=os.path.join(TOOLS_DIR, tool))
        try:
            downloaded = _download(rel, work)
            shutil.rmtree(dest, ignore_errors=True)
            os.makedirs(dest)
            try:
                (_place_ytdlp if tool == YTDLP else _place_deno)(downloaded, version, dest)
            except BaseException:
                shutil.rmtree(dest, ignore_errors=True)
                raise
        finally:
            shutil.rmtree(work, ignore_errors=True)
        _set_installed(tool, version, before)
        _prune(tool, [version, before])
        _log.info("YouTube downloader: %s %s installed (was %s)", NAMES[tool], version,
                  before or _without(tool))
        return status()
    finally:
        _installing["tool"] = None
        _install_lock.release()


NOT_SET_UP = ("The YouTube import is not set up yet: press Set up YouTube import "
              "(Commercial Vault, Source new, with YouTube chosen)")


def ready() -> bool:
    """A yt-dlp to download with: the YouTube import can be used."""
    return in_use(YTDLP)["version"] is not None


NOT_ON = "The YouTube import is turned off: turn it on under Server › Features"


def enabled(conf: Optional[Dict[str, Any]] = None) -> bool:
    """The Features switch "youtube_import" (off unless turned on,
    2026-12-09): off, the Vault doesn't offer it, nothing is set up or
    checked, and a YouTube job is refused."""
    if conf is None:
        try:
            from krevon.station_manager import StationManager
            conf = StationManager().server_conf or {}
        except Exception:  # noqa: BLE001
            conf = {}
    feats = conf.get("features") or {}
    return isinstance(feats, dict) and feats.get("youtube_import") is True


def switch_on_if_used() -> bool:
    """Once, at the server's start: a server that had used the YouTube
    import before it became a switch keeps it (the switch is turned on).
    A config that already says either way is left alone."""
    from krevon.station_io import StationIO
    sio = StationIO()
    cfg = sio.load_main_config() or {}
    feats = cfg.get("features") if isinstance(cfg.get("features"), dict) else {}
    if "youtube_import" in feats or not _ever_used():
        return False

    def _apply(c: Dict[str, Any]) -> None:
        f = c.get("features") if isinstance(c.get("features"), dict) else {}
        if "youtube_import" not in f:
            f["youtube_import"] = True
            c["features"] = f
    sio.update_main_config(_apply)
    _log.info("the YouTube import had been used here: its Features switch is on")
    return True


def _install_quietly(tool: str) -> bool:
    try:
        install(tool)
        if tool == YTDLP:
            _write_state(last_failure=None)
        return True
    except ToolError as e:
        _write_state(last_install_error={"tool": tool, "message": str(e), "at": time.time()})
        _log.info("YouTube downloader: %s update did not work: %s", NAMES[tool], e)
    except Exception as e:  # noqa: BLE001
        _write_state(last_install_error={"tool": tool, "at": time.time(),
                                         "message": f"{type(e).__name__}: {e}"})
        _log.info("YouTube downloader: %s update failed (%s: %s)",
                  NAMES[tool], type(e).__name__, e)
    return False


def setup() -> bool:
    """Set up the YouTube import: yt-dlp, then Deno (where Deno has a build
    for this machine and none is here). True when yt-dlp is ready; Deno is
    a help, not a must, so a Deno that did not install is said and left."""
    note_used()
    run_once(force=True)     # what is latest, for both (and "Checked just now")
    if not ready() or YTDLP in updates():
        _install_quietly(YTDLP)
    if deno_asset_name() and in_use(DENO)["source"] == "none":
        _install_quietly(DENO)
    return ready()


# A background install or setup under way, and what the portal calls it
# ("setup" covers both tools, so neither row offers a button meanwhile).
_setup_running = {"on": False, "as": None}


def _start(target, name: str, busy_as: str) -> None:
    if _install_lock.locked() or _setup_running["on"]:
        raise ToolError(f"{NAMES.get(_installing['tool'] or '', 'the YouTube downloader')} "
                        "is being installed")
    _write_state(last_install_error=None)
    _setup_running.update(on=True, **{"as": busy_as})

    def _run():
        try:
            target()
        finally:
            _setup_running.update(on=False, **{"as": None})

    threading.Thread(target=_run, name=name, daemon=True).start()


def install_in_background(tool: str) -> None:
    _start(lambda: _install_quietly(tool), f"youtube-tools-{tool}", tool)


def setup_in_background() -> None:
    _start(setup, "youtube-tools-setup", "setup")


def _without(tool: str) -> str:
    """What is used when no downloaded copy is, for the log."""
    if tool == YTDLP:
        return "the one installed with the server" if builtin_ytdlp_version() else "none"
    return "the one on this machine" if builtin_deno()[0] else "none"


def go_back(tool: str) -> Dict[str, Any]:
    """Use the version before the one in use: the previous download, or
    when there is none the one installed with the server (for Deno, the one
    on the machine, or none). The newer one stays on disk, so Update returns
    to it without a download; the next install removes it if unused."""
    if tool not in TOOLS:
        raise ToolError(f"unknown tool {tool!r}")
    with _install_lock:
        st = read_state()
        rec = _installed(st, tool)
        cur, prev = rec["current"], rec["previous"]
        if not _have(tool, cur):
            raise ToolError(f"there is no earlier {NAMES[tool]} to go back to")
        if prev and not _have(tool, prev):
            prev = None
        if not prev and tool == YTDLP and not builtin_ytdlp_version():
            raise ToolError("there is no earlier yt-dlp to go back to")
        # Going back from the only Deno leaves none: YouTube downloads then
        # run without it, as they did before it was installed.
        _set_installed(tool, prev, None)
        _log.info("YouTube downloader: %s back to %s (from %s)", NAMES[tool],
                  prev or _without(tool), cur)
    return status()


# ---------------------------------------------------------------------------
# For the portal
# ---------------------------------------------------------------------------

def status() -> Dict[str, Any]:
    st = read_state()
    offers = updates()
    tools = []
    for tool in TOOLS:
        cur = in_use(tool, st)
        rec = _installed(st, tool)
        latest = (st.get("latest") or {}).get(tool) or {}
        back = None
        if cur["source"] == "downloaded":
            prev = rec["previous"] if _have(tool, rec["previous"]) else None
            if prev:
                back = prev
            elif tool == YTDLP:
                back = builtin_ytdlp_version() and f"{builtin_ytdlp_version()} (installed with the server)"
            else:
                bp, bv = builtin_deno()
                back = f"{bv} (on this machine)" if bp else "none"
        tools.append({
            "id": tool,
            "name": NAMES[tool],
            "version": cur["version"],
            "source": cur["source"],
            "latest": latest.get("version"),
            "published": latest.get("published"),
            "size": latest.get("size"),
            "update": tool in offers,
            "back_to": back,
        })
    sizes = [(t.get("size") or 0) for t in tools if not t["version"] or t["update"]]
    return {
        "ready": tools[0]["version"] is not None,
        "setup_size": sum(sizes) or None,
        "auto": bool(st.get("auto")),
        "checking": _check_lock.locked(),
        "installing": _setup_running["as"] if _setup_running["on"] else _installing["tool"],
        "last_check": st.get("last_check"),
        "last_result": st.get("last_result"),
        "last_message": st.get("last_message"),
        "last_failure": st.get("last_failure"),
        "last_install_error": st.get("last_install_error"),
        "deno_supported": deno_asset_name() is not None,
        "idle_reason": why_not(),
        "tools": tools,
    }


# ---------------------------------------------------------------------------
# The weekly agent
# ---------------------------------------------------------------------------

class _Singleton:
    instance: Optional["YouTubeToolsAgent"] = None
    lock = threading.Lock()


class YouTubeToolsAgent:

    def __init__(self):
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=supervised(self._run, "youtube_tools", self),
            name="youtube-tools", daemon=True)

    def start(self) -> None:
        if not self._thread.is_alive():
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        from krevon import mac_update_relay as _m
        if not _m._is_master():
            return
        if self._stop.wait(STARTUP_DELAY_SECONDS):
            return
        while not self._stop.is_set():
            run_once()
            if self._stop.wait(TICK_SECONDS):
                return


def start_singleton() -> YouTubeToolsAgent:
    with _Singleton.lock:
        if _Singleton.instance is None:
            _Singleton.instance = YouTubeToolsAgent()
        _Singleton.instance.start()
        return _Singleton.instance
