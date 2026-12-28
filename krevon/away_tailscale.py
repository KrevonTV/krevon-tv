"""Away from home: TVs and phones that join by themselves, and never expire
(2026-12-12).

A device its owner signs in to Tailscale is signed in for 180 days and then
drops off the network; one that joins with a key the network's own
credential handed out is the network's ("tagged") and stays. Getting there
by hand means a tag in the access rules and a credential made in Tailscale's
admin console, which is more than a household should be asked for.

So the owner does one thing, once, and it is the only visit to Tailscale
they are asked for: makes an access token there (Settings, Keys, "Generate
access token"; a day's life is plenty) and pastes it into the Away from home
card. With it the server:

  1. adds the tag `tag:krevon` to the network's access rules if it is not
     there (one line; the rest of the file is left exactly as it was, and
     Tailscale checks the result before it is saved);
  2. makes a credential of its own (an OAuth client named "Krevon", allowed
     to hand out join keys and to look after devices, for that tag only,
     and to change the network's access rules and HTTPS setting, so that
     what Krevon needs there later is done from the portal) and keeps it
     with the server's other secrets;
  3. joins the network itself with a key from that credential, as one of the
     network's own: no sign-in, and it never runs out. If the server had
     been signed in the other way, that device is signed out and removed
     first, so the server keeps its name;
  4. forgets the access token. It is never written down or logged.

After that the server can hand a TV or a phone a key that works once, for a
few minutes, when that device asks to be reachable away from home; the device
joins as `krevon-<its name>`, belongs to the network, and does not expire.
The server's own place on the network is made not to expire either, and a
device that is renamed or unpaired is renamed or removed there.

What the credential can do: add, rename and remove devices carrying that tag
on the owner's network, change that network's access rules and turn its
HTTPS certificates on; nothing in Krevon ever shows it. Krevon changes the
rules only by adding what it needs (its tag, Funnel for its devices), each
checked by Tailscale before it is saved. Forgetting it
here (the card) stops the hand-outs; removing it for good is done in
Tailscale (Settings, Trust credentials).
"""
from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

_log = logging.getLogger("Krevon.away_tailscale")

API = "https://api.tailscale.com/api/v2"
TAG = "tag:krevon"
# The TVs and phones carry a tag of their own (2026-12-13). They used to
# carry the server's, so whatever the network's rules give the server
# (the right to publish its portal with Funnel) every TV and phone had
# too. Tailscale gives such a right by tag, not to one device, so the
# devices are told apart by theirs. The server's tag owns this one, which
# lets the server's credential hand it out; a device carrying it can't
# give itself the server's.
DEVICE_TAG = "tag:krevon-device"
OUR_TAGS = (TAG, DEVICE_TAG)
CLIENT_ID_KEY = "tailscale_client_id"
CLIENT_SECRET_KEY = "tailscale_client_secret"
KEY_LIFE_S = 900                 # a join key works once, within these minutes
# What the server's own credential may do on its owner's network: hand out
# join keys and look after devices (for Krevon's tag only), and, since
# 2026-12-13, change the access rules and the HTTPS setting, so that what
# Krevon needs there (Portal from anywhere today) is done from the portal
# and nobody is sent back to Tailscale's website for it.
SCOPES = ["auth_keys", "devices:core", "policy_file", "networking_settings"]
_TIMEOUT = 20

_lock = threading.Lock()
_token: Tuple[str, float] = ("", 0.0)      # the credential's access token, and until when


class Problem(Exception):
    """Something to tell the owner, in words they can act on."""


class NeedsOwner(Problem):
    """The server's own credential may not do this (one made before it was
    given the right): its owner pastes an access token once more."""


# -- talking to Tailscale ---------------------------------------------------

def _http(method: str, url: str, **kw):
    import requests
    return requests.request(method, url, timeout=_TIMEOUT, **kw)


def _why(resp) -> str:
    try:
        said = resp.json()
        msg = said.get("message") if isinstance(said, dict) else None
    except Exception:  # noqa: BLE001
        msg = None
    return str(msg or f"Tailscale answered {resp.status_code}")[:300]


def _call(method: str, path: str, bearer: str, **kw):
    headers = dict(kw.pop("headers", {}) or {})
    headers["Authorization"] = f"Bearer {bearer}"
    try:
        return _http(method, API + path, headers=headers, **kw)
    except Exception as e:  # noqa: BLE001
        raise Problem(f"Tailscale couldn't be reached: {type(e).__name__}") from None


# -- the access rules: one tag added, nothing else touched -------------------

def _without_comments(text: str) -> str:
    """`text` with every comment blanked out (same length, same places):
    the rules file is JSON with comments, and Tailscale's own starting file
    has whole sections written as comments."""
    out = list(text)
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == '"':                                   # a string: skipped whole
            i += 1
            while i < n and text[i] != '"':
                i += 2 if text[i] == "\\" else 1
            i += 1
        elif text.startswith("//", i):
            j = text.find("\n", i)
            j = n if j < 0 else j
            out[i:j] = " " * (j - i)
            i = j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out[i:j] = [ch if ch == "\n" else " " for ch in text[i:j]]
            i = j
        else:
            i += 1
    return "".join(out)


def with_tag(text: str, tag: str = TAG) -> Tuple[str, bool]:
    """The rules with `tag` among the tags (owned by nobody: the network's
    admins and its own credentials may use it). (text, was it added)."""
    plain = _without_comments(text)
    if re.search(r'"%s"\s*:' % re.escape(tag), plain):
        return text, False
    line = f'\n\t\t// Krevon: the TVs and phones the Krevon server lets join (Away from home).\n\t\t"{tag}": [],'
    owners = re.search(r'"tagOwners"\s*:\s*\{', plain)
    if owners:
        at = owners.end()
        return text[:at] + line + text[at:], True
    start = plain.find("{")
    if start < 0:
        raise Problem("Your Tailscale access rules couldn't be read.")
    block = ('\n\t// Krevon: the TVs and phones the Krevon server lets join (Away from home).'
             f'\n\t"tagOwners": {{\n\t\t"{tag}": [],\n\t}},')
    return text[:start + 1] + block + text[start + 1:], True


def with_funnel(text: str, tag: str = TAG) -> Tuple[str, bool]:
    """The rules with Funnel allowed for devices carrying `tag` (Portal
    from anywhere: the server may answer on the public internet). One
    entry among the node attributes, the rest of the file as it was.
    (text, was it added)."""
    plain = _without_comments(text)
    there = re.search(r'\{[^{}]*"target"\s*:\s*\[[^\]]*"%s"[^\]]*\][^{}]*"attr"\s*:\s*\[[^\]]*"funnel"[^\]]*\][^{}]*\}'
                      % re.escape(tag), plain) \
        or re.search(r'\{[^{}]*"attr"\s*:\s*\[[^\]]*"funnel"[^\]]*\][^{}]*"target"\s*:\s*\[[^\]]*"%s"[^\]]*\][^{}]*\}'
                     % re.escape(tag), plain)
    if there:
        return text, False
    entry = ('\n\t\t// Krevon: the server may publish its portal (Portal from anywhere).'
             f'\n\t\t{{"target": ["{tag}"], "attr": ["funnel"]}},')
    attrs = re.search(r'"nodeAttrs"\s*:\s*\[', plain)
    if attrs:
        at = attrs.end()
        return text[:at] + entry + text[at:], True
    start = plain.find("{")
    if start < 0:
        raise Problem("Your Tailscale access rules couldn't be read.")
    block = ('\n\t// Krevon: the server may publish its portal (Portal from anywhere).'
             f'\n\t"nodeAttrs": [\n\t\t{{"target": ["{tag}"], "attr": ["funnel"]}},\n\t],')
    return text[:start + 1] + block + text[start + 1:], True


def with_device_tag(text: str, tag: str = DEVICE_TAG, owner: str = TAG) -> Tuple[str, bool]:
    """The rules with the devices' tag, owned by the server's. (text, was
    it added)."""
    plain = _without_comments(text)
    if re.search(r'"%s"\s*:' % re.escape(tag), plain):
        return text, False
    line = ('\n\t\t// Krevon: the TVs and phones (the server keeps its own tag, and what the rules give it).'
            f'\n\t\t"{tag}": ["{owner}"],')
    owners = re.search(r'"tagOwners"\s*:\s*\{', plain)
    if not owners:
        raise Problem("Your Tailscale access rules have no tags yet: set Away from home up first.")
    at = owners.end()
    return text[:at] + line + text[at:], True


def is_ours(device: Dict[str, Any]) -> bool:
    """A device Krevon put on the network: the server, or a TV or phone."""
    tags = device.get("tags") or []
    return any(t in tags for t in OUR_TAGS)


_NOT_MINE = ("This server's own Tailscale credential may not change your network's settings: it was made "
             "before it was given that right. Paste an access token once more, and from then on the "
             "server looks after this by itself.")


def _change_rules(bearer: str, change, what: str, mine: bool = False) -> bool:
    """Read the network's access rules, make one change (`change`: text →
    (text, changed)), have Tailscale check the result, and save it only if
    nobody changed the rules meanwhile. True when something was saved.
    `mine`: the bearer is the server's own credential, not a token its
    owner pasted."""
    got = _call("GET", "/tailnet/-/acl", bearer, headers={"Accept": "application/hujson"})
    if got.status_code in (401, 403):
        if mine:
            raise NeedsOwner(_NOT_MINE)
        raise Problem("Tailscale didn't accept that access token. Make a new one (Settings, Keys, "
                      "Generate access token) and paste it again.")
    if got.status_code != 200:
        raise Problem("Your Tailscale access rules couldn't be read: " + _why(got))
    new, changed = change(got.text)
    if not changed:
        return False
    body = new.encode("utf-8")
    kind = {"Content-Type": "application/hujson"}
    checked = _call("POST", "/tailnet/-/acl/validate", bearer, data=body, headers=kind)
    said = (checked.text or "").strip()
    if checked.status_code != 200 or (said and said not in ("{}", "null") and '"message"' in said):
        raise Problem(f"Tailscale wouldn't take {what} in your access rules: " + _why(checked))
    etag = got.headers.get("ETag") or got.headers.get("Etag") or ""
    saved = _call("POST", "/tailnet/-/acl", bearer, data=body,
                  headers=dict(kind, **({"If-Match": etag} if etag else {})))
    if saved.status_code != 200:
        raise Problem("Your Tailscale access rules couldn't be saved: " + _why(saved))
    return True


def _add_tag(bearer: str) -> bool:
    return _change_rules(bearer, with_tag, "the tag")


def _checked_token(access_token: str) -> str:
    """The pasted access token, or a Problem that says which of the Keys
    page's other things it is."""
    token = (access_token or "").strip()
    if not token:
        raise Problem("Paste the access token from Tailscale.")
    # The Keys page has two buttons, and the first makes the wrong thing.
    if token.startswith("tskey-auth-"):
        raise Problem("That is an auth key, from the first box on Tailscale's Keys page. The server needs an "
                      "access token: in the second box, API access tokens, press Generate access token.")
    if token.startswith("tskey-client-"):
        raise Problem("That is a credential's secret, not an access token. On Tailscale's Keys page, in the "
                      "box API access tokens, press Generate access token.")
    # Nothing else is ever sent to Tailscale as a token: a browser's
    # password manager can fill the box with the portal's own password
    # (seen 2026-12-13), and that must go nowhere.
    if not token.startswith("tskey-api-"):
        raise Problem("That isn't a Tailscale access token: one begins tskey-api-. If your browser filled the "
                      "box in by itself, clear it and paste the token.")
    return token


def _make_credential(token: str) -> Tuple[str, str]:
    """A credential of the server's own (an OAuth client named "Krevon"),
    made with the owner's access token. (id, secret)."""
    made = _call("POST", "/tailnet/-/keys", token, json={
        "keyType": "client", "description": "Krevon", "scopes": list(SCOPES), "tags": [TAG]})
    if made.status_code in (401, 403):
        raise Problem("Tailscale didn't accept that access token. Make a new one (Settings, Keys, "
                      "Generate access token) and paste it again.")
    if made.status_code not in (200, 201):
        raise Problem("Tailscale wouldn't make a credential for this server: " + _why(made))
    said = made.json() if made.content else {}
    cid, secret = str(said.get("id") or ""), str(said.get("key") or "")
    if not cid or not secret:
        raise Problem("Tailscale made a credential but didn't hand it over. Try again with a new access token.")
    return cid, secret


def _keep_credential(cid: str, secret: str) -> None:
    global _token, _manages
    from krevon import secrets_store
    data = secrets_store.load_secrets()
    data[CLIENT_ID_KEY], data[CLIENT_SECRET_KEY] = cid, secret
    secrets_store.save_secrets(data)
    with _lock:
        _token = ("", 0.0)
        _manages = ("", False, 0.0)


_manages: Tuple[str, bool, float] = ("", False, 0.0)     # for which credential, the answer, until when


def manages() -> bool:
    """May the server's own credential change its owner's network settings
    (the access rules, HTTPS)? One made before 2026-12-13 may not. Asked of
    Tailscale, and remembered for a while."""
    global _manages
    cred = _credential()
    if cred is None:
        return False
    with _lock:
        if _manages[0] == cred[0] and time.time() < _manages[2]:
            return _manages[1]
    try:
        got = _call("GET", "/tailnet/-/acl", _bearer(), headers={"Accept": "application/hujson"})
        yes = got.status_code == 200
    except Exception:  # noqa: BLE001
        return False
    with _lock:
        _manages = (cred[0], yes, time.time() + 600)
    return yes


def upgrade(access_token: str) -> Dict[str, Any]:
    """A server set up before its credential could change the network's
    settings gets a new credential that can, with an access token its
    owner pasted; the old one is removed in Tailscale. The server's place
    on the network and its devices are untouched."""
    token = _checked_token(access_token)
    old = _credential()
    cid, secret = _make_credential(token)
    _keep_credential(cid, secret)
    removed = False
    if old is not None and old[0] != cid:
        try:
            removed = _call("DELETE", f"/tailnet/-/keys/{old[0]}", token).status_code in (200, 204)
        except Exception:  # noqa: BLE001
            removed = False
    _log.info("Away from home: this server's Tailscale credential was replaced by one that can look after "
              "the network's settings%s", " (the old one was removed)" if removed else "")
    return {"ok": True, "old_removed": removed}


def allow_public(access_token: str = "") -> Dict[str, Any]:
    """Portal from anywhere, the network's side: it has to give out HTTPS
    certificates (and names, MagicDNS), and its access rules have to allow
    Funnel for Krevon's devices; both are turned on if they are not.

    With no token the server does it by itself, with its own credential;
    one made before it had that right raises NeedsOwner. With an access
    token its owner pasted (used here and forgotten: never kept, logged or
    returned) that credential is first replaced by one that has the right,
    so this is the last time anybody is asked. Returns what was done;
    raises Problem with words for the owner."""
    out: Dict[str, Any] = {"ok": True}
    mine = not (access_token or "").strip()
    if mine:
        token = _bearer()
    else:
        token = _checked_token(access_token)
        if not manages():
            out["credential_replaced"] = bool(upgrade(token).get("ok"))
    # Names on the network: certificates are given for those. (The
    # server's own credential isn't asked this much: names are on unless
    # their owner turned them off.)
    if not mine:
        dns = _call("GET", "/tailnet/-/dns/preferences", token)
        if dns.status_code in (401, 403):
            raise Problem("Tailscale didn't accept that access token. Make a new one (Settings, Keys, "
                          "Generate access token) and paste it again.")
        if dns.status_code == 200 and (dns.json() or {}).get("magicDNS") is False:
            on = _call("POST", "/tailnet/-/dns/preferences", token, json={"magicDNS": True})
            if on.status_code != 200:
                raise Problem("Tailscale wouldn't turn on device names (MagicDNS) for your network: " + _why(on))
            out["names_turned_on"] = True
    # HTTPS certificates.
    have = _call("GET", "/tailnet/-/settings", token)
    if mine and have.status_code in (401, 403):
        raise NeedsOwner(_NOT_MINE)
    already = have.status_code == 200 and (have.json() or {}).get("httpsEnabled") is True
    if not already:
        on = _call("PATCH", "/tailnet/-/settings", token, json={"httpsEnabled": True})
        if mine and on.status_code in (401, 403):
            raise NeedsOwner(_NOT_MINE)
        if on.status_code != 200:
            raise Problem("Tailscale wouldn't turn on HTTPS certificates for your network: " + _why(on)
                          + " You can turn it on yourself: Tailscale, DNS, Enable HTTPS.")
        out["https_turned_on"] = True
    # Funnel, for the server's tag: and the TVs and phones are given a tag
    # of their own first, so that what is allowed here is the server's
    # alone (separate_devices). A network where that can't be done yet
    # keeps working as it did.
    try:
        separate_devices()
    except Exception as e:  # noqa: BLE001
        _log.info("Away from home: the TVs and phones kept the server's tag for now (%s)", type(e).__name__)
    out["rules_changed"] = _change_rules(token, with_funnel, "Funnel for Krevon", mine=mine)
    _log.info("Away from home: this network allows the portal's public address now%s%s",
              " (HTTPS certificates were turned on)" if out.get("https_turned_on") else "",
              " (Funnel was added to the access rules)" if out["rules_changed"] else "")
    return out


# -- the server's own credential ---------------------------------------------

def _credential() -> Optional[Tuple[str, str]]:
    from krevon import secrets_store
    data = secrets_store.load_secrets()
    cid, sec = data.get(CLIENT_ID_KEY), data.get(CLIENT_SECRET_KEY)
    if isinstance(cid, str) and cid.strip() and isinstance(sec, str) and sec.strip():
        return cid.strip(), sec.strip()
    return None


def ready() -> bool:
    """Has the owner done the one-time set-up?"""
    try:
        return _credential() is not None
    except Exception:  # noqa: BLE001
        return False


def _bearer() -> str:
    """An access token made from the server's credential (they last an hour)."""
    global _token
    with _lock:
        if _token[0] and time.time() < _token[1]:
            return _token[0]
    cred = _credential()
    if cred is None:
        raise Problem("Joining by itself isn't set up on this server.")
    try:
        got = _http("POST", API + "/oauth/token",
                    data={"client_id": cred[0], "client_secret": cred[1], "grant_type": "client_credentials"})
    except Exception as e:  # noqa: BLE001
        raise Problem(f"Tailscale couldn't be reached: {type(e).__name__}") from None
    if got.status_code != 200:
        raise Problem("Tailscale no longer accepts this server's credential (was it removed in "
                      "Tailscale?). Set it up again on the Away from home card.")
    said = got.json()
    token = str(said.get("access_token") or "")
    if not token:
        raise Problem("Tailscale gave no access for this server's credential.")
    with _lock:
        _token = (token, time.time() + max(60, int(said.get("expires_in") or 3600) - 300))
    return token


def set_up(access_token: str) -> Dict[str, Any]:
    """The one-time set-up, with the access token the owner pasted. Returns
    what was done; raises Problem with words for the owner."""
    global _token
    token = _checked_token(access_token)
    tag_added = _add_tag(token)
    cid, secret = _make_credential(token)
    _keep_credential(cid, secret)
    _log.info("Away from home: this server has its own Tailscale credential now%s",
              " (the tag was added to the access rules)" if tag_added else "")
    out: Dict[str, Any] = {"ok": True, "tag_added": tag_added}
    # The server itself joins with a key of its own credential: one of
    # the network's own, so nothing about it runs out. What it was there
    # before (signed in by its owner) is removed with the owner's token,
    # so the name stays the server's.
    from krevon import away_net
    key = join_key(away_net.device_name())
    before, old = away_net.own_ip(), ""
    if before:
        try:
            got = _call("GET", "/tailnet/-/devices", token)
            for d in ((got.json() or {}).get("devices") or []) if got.status_code == 200 else []:
                if before in (d.get("addresses") or []) and TAG not in (d.get("tags") or []):
                    old = _device_id(d)
        except Exception:  # noqa: BLE001
            pass
    away_net.disconnect()                    # signed out, and forgotten here
    if old:
        gone = _call("DELETE", f"/device/{old}", token)
        out["old_removed"] = gone.status_code in (200, 204)
    st = away_net.join_with_key(key)
    out["joined"] = st.get("state") == "Running"
    out["server_kept"] = "yes" if out["joined"] and not st.get("expires") else keep_server_signed_in()
    return out


def forget() -> None:
    """Stop handing out keys: the credential is removed from this server.
    (It still exists in Tailscale until its owner removes it there.)"""
    global _token
    from krevon import secrets_store
    data = secrets_store.load_secrets()
    if CLIENT_ID_KEY in data or CLIENT_SECRET_KEY in data:
        data.pop(CLIENT_ID_KEY, None)
        data.pop(CLIENT_SECRET_KEY, None)
        secrets_store.save_secrets(data)
    with _lock:
        _token = ("", 0.0)
    _log.info("Away from home: this server's Tailscale credential was forgotten")


# -- devices -----------------------------------------------------------------

def devices() -> List[Dict[str, Any]]:
    got = _call("GET", "/tailnet/-/devices", _bearer())
    if got.status_code != 200:
        raise Problem("Tailscale wouldn't list your devices: " + _why(got))
    said = got.json() if got.content else {}
    return [d for d in (said.get("devices") or []) if isinstance(d, dict)]


def _device_id(d: Dict[str, Any]) -> str:
    return str(d.get("nodeId") or d.get("id") or "")


def find(address: str = "", name: str = "") -> Optional[Dict[str, Any]]:
    """A device by its address on the network, or by its name there."""
    want = (name or "").strip().lower().rstrip(".")
    for d in devices():
        if address and address in (d.get("addresses") or []):
            return d
        full = str(d.get("name") or "").lower().rstrip(".")
        if want and (full == want or full.split(".")[0] == want):
            return d
    return None


def keep_signed_in(device_id: str) -> bool:
    """This device's sign-in no longer runs out."""
    got = _call("POST", f"/device/{device_id}/key", _bearer(), json={"keyExpiryDisabled": True})
    return got.status_code == 200


def keep_server_signed_in() -> str:
    """The server's own place on the network: "yes" when its sign-in no
    longer runs out, else why not (the card then says how to do it by hand)."""
    try:
        from krevon import away_net
        ip = away_net.own_ip()
        if not ip:
            return "the server isn't on the network right now"
        me = find(address=ip)
        if me is None:
            return "the server wasn't found among your devices"
        if me.get("keyExpiryDisabled") is True:
            return "yes"
        return "yes" if keep_signed_in(_device_id(me)) else "Tailscale didn't allow it for this device"
    except Problem as e:
        return str(e)
    except Exception as e:  # noqa: BLE001
        return type(e).__name__


def set_tags(device_id: str, tags: List[str]) -> bool:
    got = _call("POST", f"/device/{device_id}/tags", _bearer(), json={"tags": list(tags)})
    return got.status_code == 200


def separate_devices() -> Dict[str, Any]:
    """Give the TVs and phones their own tag, apart from the server's, so
    that what the network's rules give the server stays the server's.
    The rules are told about the tag first; then each device that still
    carries the server's tag gets the devices' (never the server itself:
    it is found by its own address). Safe to run again. Returns
    {"rules": was the tag added, "moved": [names], "kept": the server's
    name, "skipped": why nothing was done}."""
    out: Dict[str, Any] = {"rules": False, "moved": [], "kept": "", "skipped": ""}
    if not ready():
        out["skipped"] = "Away from home isn't set up"
        return out
    from krevon import away_net
    mine = away_net.own_ip()
    if not mine:
        # Without knowing which device the server is, none is touched.
        out["skipped"] = "the server isn't on the network right now"
        return out
    try:
        out["rules"] = _change_rules(_bearer(), with_device_tag, "the devices' tag", mine=True)
    except NeedsOwner:
        out["skipped"] = "this server's credential may not change the network's rules"
        return out
    for d in devices():
        tags = list(d.get("tags") or [])
        if TAG not in tags:
            continue
        name = str(d.get("hostname") or d.get("name") or "")
        if mine in (d.get("addresses") or []):
            out["kept"] = name
            continue
        new = [t for t in tags if t != TAG]
        if DEVICE_TAG not in new:
            new.append(DEVICE_TAG)
        if set_tags(_device_id(d), new):
            out["moved"].append(name)
        else:
            _log.info("Away from home: %s kept the server's tag (Tailscale didn't take the change)", name)
    if out["rules"] or out["moved"]:
        _log.info("Away from home: the TVs and phones have a tag of their own (%d moved); what the "
                  "network gives the server is the server's alone", len(out["moved"]))
    return out


def rename(device_id: str, name: str) -> bool:
    got = _call("POST", f"/device/{device_id}/name", _bearer(), json={"name": name})
    return got.status_code == 200


def remove(device_id: str) -> bool:
    got = _call("DELETE", f"/device/{device_id}", _bearer())
    return got.status_code in (200, 204)


# -- a key for one device -----------------------------------------------------

def _device_key(label: str, life_s: int):
    """Ask Tailscale for a key that joins one device, with the devices'
    tag. A network whose rules don't know that tag yet (or whose server
    may not change them) gets the key with the server's tag, as before:
    a TV must be able to join either way."""
    def ask(tag: str):
        return _call("POST", "/tailnet/-/keys", _bearer(), json={
            "description": label, "expirySeconds": int(life_s),
            "capabilities": {"devices": {"create": {
                "reusable": False, "ephemeral": False, "preauthorized": True, "tags": [tag]}}}})
    got = ask(DEVICE_TAG)
    if got.status_code not in (200, 201):
        _log.info("Away from home: a key with the devices' own tag wasn't given (%s); "
                  "using the server's tag for this one", got.status_code)
        got = ask(TAG)
    return got


def join_key(for_name: str = "") -> str:
    """A key that lets one device join, once, within a few minutes, as one
    of the network's own (it will not expire there)."""
    label = re.sub(r"[^A-Za-z0-9 -]+", " ", f"Krevon {for_name}").strip()[:50]
    got = _device_key(label, KEY_LIFE_S)
    if got.status_code not in (200, 201):
        raise Problem("Tailscale wouldn't make a key for this device: " + _why(got))
    key = str((got.json() if got.content else {}).get("key") or "")
    if not key:
        raise Problem("Tailscale made a key but didn't hand it over.")
    return key


def invite_key(for_name: str, life_s: int) -> Dict[str, str]:
    """The key an invite carries (krevon/away_invite.py): as join_key's,
    one device, once, as one of the network's own, but good for as long as
    the invite is. Returns {"key", "id"}: the id is Tailscale's name for
    the key, to take it back with when the invite is cancelled."""
    label = re.sub(r"[^A-Za-z0-9 -]+", " ", f"Krevon invite {for_name}").strip()[:50]
    got = _device_key(label, life_s)
    if got.status_code not in (200, 201):
        raise Problem("Tailscale wouldn't make a key for this invite: " + _why(got))
    said = got.json() if got.content else {}
    key = str(said.get("key") or "")
    if not key:
        raise Problem("Tailscale made a key but didn't hand it over.")
    return {"key": key, "id": str(said.get("id") or "")}


def forget_key(key_id: str) -> bool:
    """A key that was never used stops working (a cancelled invite's)."""
    got = _call("DELETE", f"/tailnet/-/keys/{key_id}", _bearer())
    return got.status_code in (200, 204)


def _reset_for_tests() -> None:
    global _token
    with _lock:
        _token = ("", 0.0)
