"""IPv4 broadcast targets for the PPPP LAN search.

A datagram to the limited broadcast address ``255.255.255.255`` leaves a Linux host through the
interface of the default route only, so on a multi-homed host (for example a Raspberry Pi on the
home LAN over Ethernet that also runs a Wi-Fi access point for the printer) a printer on the
second network never sees the search.  The search therefore also goes to the directed broadcast
address of every interface that is up, running and broadcast-capable.

Interfaces are read with the standard library only: ``socket.if_nameindex()`` plus the Linux
``SIOCGIFFLAGS`` / ``SIOCGIFBRDADDR`` ioctls (see netdevice(7)).  These report each interface's
primary IPv4 address; secondary addresses on one interface are not listed.  Elsewhere (macOS,
Windows) and on any error, the search keeps the limited broadcast address alone, which is what
it always did.
"""

from __future__ import annotations

import contextlib
import ipaddress
import logging
import socket
import struct
import sys
from collections.abc import Iterable
from typing import NamedTuple

log = logging.getLogger(__name__)

LIMITED_BROADCAST = "255.255.255.255"

# Linux ioctl numbers and interface flags (linux/sockios.h, linux/if.h).
_SIOCGIFFLAGS = 0x8913
_SIOCGIFBRDADDR = 0x8919
IFF_UP = 1 << 0
IFF_BROADCAST = 1 << 1
IFF_LOOPBACK = 1 << 3
IFF_POINTOPOINT = 1 << 4
IFF_RUNNING = 1 << 6

# A host with dozens of container bridges must not turn one search into dozens of datagrams.
MAX_DIRECTED_TARGETS = 16


class InterfaceInfo(NamedTuple):
    name: str
    flags: int
    broadcast: str | None


def _ifreq(name: str) -> bytes:
    return struct.pack("256s", name.encode("utf-8", "replace")[:15])


def linux_interfaces() -> list[InterfaceInfo]:
    """Return name, flags and IPv4 broadcast address of each interface (Linux only)."""
    import fcntl  # POSIX only; callers check the platform first

    result: list[InterfaceInfo] = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        for _index, name in socket.if_nameindex():
            try:
                raw_flags = fcntl.ioctl(sock.fileno(), _SIOCGIFFLAGS, _ifreq(name))
            except OSError:
                continue
            flags = struct.unpack_from("H", raw_flags, 16)[0]
            broadcast = None
            if flags & IFF_BROADCAST:
                # EADDRNOTAVAIL when the interface has no IPv4 address.
                with contextlib.suppress(OSError):
                    raw_addr = fcntl.ioctl(sock.fileno(), _SIOCGIFBRDADDR, _ifreq(name))
                    broadcast = socket.inet_ntoa(raw_addr[20:24])
            result.append(InterfaceInfo(name, flags, broadcast))
    return result


def directed_broadcasts(interfaces: Iterable[InterfaceInfo]) -> list[str]:
    """Pick the usable directed broadcast addresses, in interface order, without duplicates."""
    addresses: list[str] = []
    wanted = IFF_UP | IFF_RUNNING | IFF_BROADCAST
    for iface in interfaces:
        if iface.flags & wanted != wanted or iface.flags & (IFF_LOOPBACK | IFF_POINTOPOINT):
            continue
        try:
            addr = ipaddress.IPv4Address(iface.broadcast or "")
        except ValueError:
            continue
        if addr.is_unspecified or addr.is_loopback or addr.is_multicast or str(addr) == LIMITED_BROADCAST:
            continue
        if str(addr) not in addresses:
            addresses.append(str(addr))
        if len(addresses) >= MAX_DIRECTED_TARGETS:
            break
    return addresses


def lan_broadcast_targets(interfaces: Iterable[InterfaceInfo] | None = None) -> list[str]:
    """Return ``255.255.255.255`` followed by each interface's directed broadcast address.

    ``interfaces`` is for tests; by default the host's interfaces are read on Linux, and on other
    platforms (or when reading fails) only the limited broadcast address is returned.
    """
    if interfaces is None:
        if not sys.platform.startswith("linux"):
            return [LIMITED_BROADCAST]
        try:
            interfaces = linux_interfaces()
        except Exception as exc:  # never let discovery break the search itself
            log.debug("LAN search: could not list network interfaces: %s", exc)
            return [LIMITED_BROADCAST]
    return [LIMITED_BROADCAST, *directed_broadcasts(interfaces)]
