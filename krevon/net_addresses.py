"""This computer's addresses, for a player's Settings (This Player →
Address): the local network address, and the Tailscale one when Tailscale
is up (2026-12-07). Read-only; cached for a short while because Settings
rebuilds its rows often."""
from __future__ import annotations

import ipaddress
import socket
import subprocess
import sys
import time
from typing import List, Optional, Tuple

# Tailscale gives every device an address in 100.64.0.0/10 (CGNAT space).
_TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")
_CACHE_SECONDS = 30.0
_cache: Tuple[float, Tuple[Optional[str], Optional[str]]] = (0.0, (None, None))


def _primary_lan_ip() -> Optional[str]:
    """The address the computer would use to reach the internet (no
    packet is sent): almost always the local network one."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()
    return None if ip.startswith("127.") else ip


def _linux_interfaces() -> List[Tuple[str, str]]:
    """(interface, IPv4 address) for each interface, straight from the
    kernel: the server's Docker image has neither psutil nor the `ip`
    command (2026-12-08: a server on the host network missed its
    Tailscale address). Empty off Linux or on failure."""
    if not sys.platform.startswith("linux"):
        return []
    try:
        import fcntl
        import struct
        out = []
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            for _idx, name in socket.if_nameindex():
                try:
                    raw = fcntl.ioctl(s.fileno(), 0x8915,  # SIOCGIFADDR
                                      struct.pack("256s", name[:15].encode()))
                    out.append((name, socket.inet_ntoa(raw[20:24])))
                except OSError:
                    continue    # no IPv4 address on it
        finally:
            s.close()
        return out
    except Exception:  # noqa: BLE001
        return []


def _all_ipv4() -> List[str]:
    """Every IPv4 address on the computer, best effort."""
    try:
        import psutil  # the Mac and Windows bundles have it
        return [a.address for addrs in psutil.net_if_addrs().values()
                for a in addrs if a.family == socket.AF_INET]
    except Exception:  # noqa: BLE001
        pass
    found = _linux_interfaces()
    if found:
        return [ip for _name, ip in found]
    if sys.platform.startswith("linux"):
        try:
            out = subprocess.run(["ip", "-4", "-o", "addr", "show"], capture_output=True,
                                 text=True, timeout=2).stdout
            return [line.split()[3].split("/")[0] for line in out.splitlines() if len(line.split()) > 3]
        except Exception:  # noqa: BLE001
            pass
    try:
        return sorted({info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)})
    except OSError:
        return []


# Interfaces that are not the computer's own network card: VPN tunnels,
# Tailscale, virtual machines' and Docker's bridges, Apple's peer links.
_VIRTUAL_PREFIXES = ("utun", "tun", "tap", "ppp", "ipsec", "wg", "tailscale", "zt",
                     "bridge", "vmnet", "vboxnet", "docker", "br-", "veth", "virbr", "awdl",
                     "llw", "gif", "stf", "anpi", "vethernet", "loopback", "lxcbr", "lxdbr")


def _is_virtual_name(name: str) -> bool:
    """Not the network card: a tunnel, a bridge, loopback ("lo", "lo0";
    Windows' "Local Area Connection" is a card)."""
    n = (name or "").lower()
    return n in ("lo", "lo0") or n.startswith(_VIRTUAL_PREFIXES)


def _virtual_ips() -> set:
    """The IPv4 addresses on those interfaces (2026-12-08): a computer
    whose internet traffic goes through a VPN showed the tunnel's address
    as its local one. Empty when the names can't be read."""
    try:
        import psutil
        return {a.address for name, addrs in psutil.net_if_addrs().items()
                if _is_virtual_name(name)
                for a in addrs if a.family == socket.AF_INET}
    except Exception:  # noqa: BLE001
        pass
    found = _linux_interfaces()
    if found:
        return {ip for name, ip in found if _is_virtual_name(name)}
    if sys.platform.startswith("linux"):
        try:
            out = subprocess.run(["ip", "-4", "-o", "addr", "show"], capture_output=True,
                                 text=True, timeout=2).stdout
            return {f[3].split("/")[0] for f in (line.split() for line in out.splitlines())
                    if len(f) > 3 and _is_virtual_name(f[1])}
        except Exception:  # noqa: BLE001
            pass
    return set()


def _is_private(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return a.is_private and not a.is_loopback and not a.is_link_local and not _is_tailscale(ip)


def _is_tailscale(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip) in _TAILSCALE_NET
    except ValueError:
        return False


def addresses() -> Tuple[Optional[str], Optional[str]]:
    """(local network address, Tailscale address); either may be None."""
    global _cache
    now = time.monotonic()
    if now - _cache[0] < _CACHE_SECONDS:
        return _cache[1]
    every = _all_ipv4()
    tailscale = next((ip for ip in every if _is_tailscale(ip)), None)
    virtual = _virtual_ips()
    lan = _primary_lan_ip()
    if lan is None or _is_tailscale(lan) or lan in virtual:
        usable = [ip for ip in every if not ip.startswith("127.") and not _is_tailscale(ip)
                  and not ip.startswith("169.254.") and ip not in virtual]
        lan = next((ip for ip in usable if _is_private(ip)), None) \
            or next(iter(usable), None)
    _cache = (now, (lan, tailscale))
    return _cache[1]


def describe() -> str:
    """One line for Settings: "192.168.1.20  ·  Tailscale 100.64.0.1"."""
    lan, tailscale = addresses()
    parts = [lan or "No network"]
    if tailscale:
        parts.append(f"Tailscale {tailscale}")
    return "  ·  ".join(parts)
