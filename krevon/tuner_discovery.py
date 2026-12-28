"""Plex and Jellyfin find Krevon's tuner by themselves (2026-12-08).

Apps look for network tuners by broadcasting a small "who's there?"
message on UDP port 65001 (the HDHomeRun discovery protocol); each tuner
answers with its ID, its number of tuners and the address of its
discover.json. Jellyfin's "Detect My Devices" and Plex's scan do this.
Krevon answers it while the tuner is on, with the same address the
settings page shows (``/tuner/<key>``) at the computer's address on the
network the question came from. Broadcasts stay on the home network, so
only apps there are told.

The packet: type (2 bytes, big-endian; 2 = discover request, 3 = reply),
payload length (2 bytes), payload of tag/length/value items, then a
CRC-32 of everything before it (4 bytes, little-endian). A length under
128 is one byte; longer ones take two (low 7 bits first, high bit set).

The listener runs only while the tuner is on (``sync()``: at start and
whenever the setting changes), so a server that doesn't use the tuner
never opens the port.
"""
from __future__ import annotations

import logging
import socket
import struct
import sys
import threading
import time
import zlib
from typing import Dict, Optional, Tuple

_log = logging.getLogger("Krevon.tuner_discovery")

PORT = 65001
TYPE_DISCOVER_REQ = 0x0002
TYPE_DISCOVER_RPY = 0x0003
TAG_DEVICE_TYPE = 0x01
TAG_DEVICE_ID = 0x02
TAG_TUNER_COUNT = 0x10
TAG_LINEUP_URL = 0x27
TAG_BASE_URL = 0x2A
TAG_DEVICE_AUTH_STR = 0x2B
DEVICE_TYPE_TUNER = 0x00000001
WILDCARD = 0xFFFFFFFF


# ---------------------------------------------------------------------
# Packets
# ---------------------------------------------------------------------


def _tlv(tag: int, value: bytes) -> bytes:
    n = len(value)
    length = bytes([n]) if n < 128 else bytes([(n & 0x7F) | 0x80, n >> 7])
    return bytes([tag]) + length + value


def pack(ptype: int, items) -> bytes:
    payload = b"".join(_tlv(t, v) for t, v in items)
    head = struct.pack(">HH", ptype, len(payload)) + payload
    return head + struct.pack("<I", zlib.crc32(head) & 0xFFFFFFFF)


def unpack(data: bytes) -> Optional[Tuple[int, Dict[int, bytes]]]:
    """(type, {tag: value}) for a well-formed packet, else None."""
    if len(data) < 8:
        return None
    ptype, plen = struct.unpack(">HH", data[:4])
    if len(data) != 4 + plen + 4:
        return None
    if struct.unpack("<I", data[-4:])[0] != (zlib.crc32(data[:-4]) & 0xFFFFFFFF):
        return None
    tags: Dict[int, bytes] = {}
    i, end = 4, 4 + plen
    while i < end:
        if i + 2 > end:
            return None
        tag, n = data[i], data[i + 1]
        i += 2
        if n & 0x80:
            if i >= end:
                return None
            n = (n & 0x7F) | (data[i] << 7)
            i += 1
        if i + n > end:
            return None
        tags[tag] = data[i:i + n]
        i += n
    return ptype, tags


def answer(request: bytes, base_url: str, device_id: str, tuners: int) -> Optional[bytes]:
    """The reply to a discover request that asks for a tuner (or any
    device) with our ID (or any ID); None for anything else."""
    got = unpack(request)
    if got is None or got[0] != TYPE_DISCOVER_REQ:
        return None
    tags = got[1]
    our_id = int(device_id, 16)
    if TAG_DEVICE_TYPE in tags and len(tags[TAG_DEVICE_TYPE]) == 4:
        wanted = struct.unpack(">I", tags[TAG_DEVICE_TYPE])[0]
        if wanted not in (DEVICE_TYPE_TUNER, WILDCARD):
            return None
    if TAG_DEVICE_ID in tags and len(tags[TAG_DEVICE_ID]) == 4:
        wanted = struct.unpack(">I", tags[TAG_DEVICE_ID])[0]
        if wanted not in (our_id, WILDCARD):
            return None
    return pack(TYPE_DISCOVER_RPY, [
        (TAG_DEVICE_TYPE, struct.pack(">I", DEVICE_TYPE_TUNER)),
        (TAG_DEVICE_ID, struct.pack(">I", our_id)),
        (TAG_TUNER_COUNT, bytes([max(1, min(255, tuners))])),
        (TAG_DEVICE_AUTH_STR, b"krevon"),
        (TAG_BASE_URL, base_url.encode()),
        (TAG_LINEUP_URL, f"{base_url}/lineup.json".encode()),
    ])


# ---------------------------------------------------------------------
# The listener
# ---------------------------------------------------------------------


def _local_ip_towards(addr: str) -> Optional[str]:
    """This computer's address on the network `addr` is on (no packet
    is sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((addr, 65001))   # any port: nothing is sent
        ip = s.getsockname()[0]
        return None if ip.startswith("0.") else ip
    except OSError:
        return None
    finally:
        s.close()


def _current() -> Optional[Tuple[str, str, int, int]]:
    """(key, device id, tuners, server port) while the tuner is on, else None."""
    try:
        from krevon import listen_port, tuner
        from krevon.station_manager import StationManager
        conf = StationManager().server_conf or {}
        if (conf.get("role") or "").lower() == "player":
            return None
        s = tuner.settings(conf)
        if not s["enabled"]:
            return None
        return s["key"], tuner.device_id(s["key"]), tuner.tuner_count(conf), listen_port.port(conf)
    except Exception as e:  # noqa: BLE001
        _log.debug("tuner settings unreadable: %s", e)
        return None


def _local_source(addr: str) -> bool:
    """Only the home network asks: private, link-local, loopback or
    Tailscale (100.64.0.0/10) senders. The reply carries the tuner's key,
    and answering anyone would also let a spoofed sender aim our replies
    at a third party (review 2026-12-09)."""
    import ipaddress
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    return (ip.is_private or ip.is_link_local or ip.is_loopback
            or ip in ipaddress.ip_network("100.64.0.0/10"))


_REPLIES_PER_SOURCE = 10        # per minute; Plex asks a few times at most
_replied: dict = {}


def _allow_reply(addr: str, now: float) -> bool:
    if len(_replied) > 1000:
        _replied.clear()
    times = [t for t in _replied.get(addr, ()) if now - t < 60]
    if len(times) >= _REPLIES_PER_SOURCE:
        _replied[addr] = times
        return False
    times.append(now)
    _replied[addr] = times
    return True


class _Responder(threading.Thread):
    def __init__(self, sock: socket.socket):
        super().__init__(name="Krevon-TunerDiscovery", daemon=True)
        self.sock = sock
        self.stopping = False

    def run(self) -> None:
        while not self.stopping:
            try:
                data, (addr, port) = self.sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            if not _local_source(addr) or not _allow_reply(addr, time.monotonic()):
                continue
            now = _current()
            if now is None:
                continue
            key, did, tuners, server_port = now
            ip = _local_ip_towards(addr)
            if not ip:
                continue
            reply = answer(data, f"http://{ip}:{server_port}/tuner/{key}", did, tuners)
            if reply is None:
                continue
            try:
                self.sock.sendto(reply, (addr, port))
            except OSError as e:
                _log.debug("discovery reply to %s failed: %s", addr, e)
        try:
            self.sock.close()
        except OSError:
            pass


_lock = threading.Lock()
_running: Optional[_Responder] = None


def sync() -> bool:
    """Listen while the tuner is on, stop when it is off. Returns whether
    it is listening. A port another program holds is logged once and
    left alone: the addresses still work when typed in."""
    global _running
    with _lock:
        want = _current() is not None
        if want and _running is None:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if sys.platform == "darwin" and hasattr(socket, "SO_REUSEPORT"):
                # macOS: the socket just closed (tuner off and on within
                # the second) still holds the port without this.
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            try:
                sock.bind(("", PORT))
            except OSError as e:
                sock.close()
                _log.info("tuner discovery: UDP port %d is in use (%s); Plex and Jellyfin "
                          "can still use the address typed in", PORT, e)
                return False
            sock.settimeout(1.0)
            _running = _Responder(sock)
            _running.start()
            _log.info("tuner discovery: answering on UDP port %d", PORT)
        elif not want and _running is not None:
            _running.stopping = True
            _running = None
            _log.info("tuner discovery: stopped")
        return _running is not None
