"""IPv4 broadcast targets for the PPPP LAN search.

A datagram to the limited broadcast address ``255.255.255.255`` leaves a Linux host through the
interface of the default route only, so on a multi-homed host (for example a Raspberry Pi on the
home LAN over Ethernet that also runs a Wi-Fi access point for the printer) a printer on the
second network never sees the search.  The search therefore also goes to the directed broadcast
address of every interface that is up, running and broadcast-capable.

Interfaces are read with the standard library only: their names from ``/sys/class/net`` and
their flags and broadcast addresses with the Linux ``SIOCGIFFLAGS`` / ``SIOCGIFBRDADDR`` ioctls on
an ``AF_INET`` socket (see netdevice(7)).  ``socket.if_nameindex()`` is only the fallback when sysfs
is unavailable: glibc implements it with an ``AF_NETLINK`` socket, which the packaged systemd unit's
``RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX`` forbids (``EAFNOSUPPORT``).  The ioctls report
each interface's primary IPv4 address; secondary addresses on one interface are not listed.
Elsewhere (macOS, Windows) and on any error, the search keeps the limited broadcast address alone,
which is what it always did.
"""

from __future__ import annotations

import contextlib
import ipaddress
import logging
import socket
import struct
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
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

# Interface names, one entry (a symlink to the device directory) per interface; see sysfs-class-net.
SYSFS_NET = Path("/sys/class/net")
_IFNAMSIZ = 16

# The ioctl used to query interfaces; tests replace it.
_ioctl: Callable[[int, int, bytes], bytes] | None = None

# Each kind of fallback is logged once per process, not on every search.
_logged_fallbacks: set[str] = set()


class InterfaceInfo(NamedTuple):
    name: str
    flags: int
    broadcast: str | None


def _ifreq(name: str) -> bytes:
    return struct.pack("256s", name.encode("utf-8", "replace")[:15])


def _log_fallback_once(kind: str, message: str, *args: object) -> None:
    if kind not in _logged_fallbacks:
        _logged_fallbacks.add(kind)
        log.debug(message, *args)


def _valid_ifname(name: str) -> bool:
    """Apply the kernel's dev_valid_name() rules: 1..15 bytes, not '.'/'..', no '/', ':' or space."""
    if not name or len(name.encode("utf-8", "surrogateescape")) >= _IFNAMSIZ or name in (".", ".."):
        return False
    return not any(ch in "/:\0" or ch.isspace() for ch in name)


def _ifindex(entry: Path) -> int:
    try:
        return int((entry / "ifindex").read_text().strip())
    except (OSError, ValueError):
        return sys.maxsize


def _sysfs_interface_names(sysfs_dir: Path) -> list[str]:
    entries = []
    for entry in sysfs_dir.iterdir():
        # Interfaces are (symlinks to) directories; skip regular files such as bonding_masters and
        # dangling links.  is_dir() follows the symlink.
        if _valid_ifname(entry.name) and entry.is_dir():
            entries.append(entry)
    entries.sort(key=lambda entry: (_ifindex(entry), entry.name))
    return [entry.name for entry in entries]


def interface_names() -> list[str]:
    """Return the host's interface names, in ifindex order (Linux only).

    Read from ``/sys/class/net`` so that no netlink socket is needed; ``socket.if_nameindex()`` is
    the fallback when sysfs cannot be read.
    """
    try:
        return _sysfs_interface_names(SYSFS_NET)
    except OSError as exc:
        _log_fallback_once("sysfs", "LAN search: cannot read %s (%s), using if_nameindex()", SYSFS_NET, exc)
    return [name for _index, name in socket.if_nameindex() if _valid_ifname(name)]


def linux_interfaces() -> list[InterfaceInfo]:
    """Return name, flags and IPv4 broadcast address of each interface (Linux only)."""
    ioctl = _ioctl
    if ioctl is None:
        import fcntl  # POSIX only; callers check the platform first

        ioctl = fcntl.ioctl

    result: list[InterfaceInfo] = []
    names = interface_names()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        for name in names:
            try:
                raw_flags = ioctl(sock.fileno(), _SIOCGIFFLAGS, _ifreq(name))
            except OSError:
                continue
            flags = struct.unpack_from("H", raw_flags, 16)[0]
            broadcast = None
            if flags & IFF_BROADCAST:
                # EADDRNOTAVAIL when the interface has no IPv4 address.
                with contextlib.suppress(OSError):
                    raw_addr = ioctl(sock.fileno(), _SIOCGIFBRDADDR, _ifreq(name))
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
            _log_fallback_once(
                "limited",
                "LAN search: could not list network interfaces, broadcasting to %s only: %s",
                LIMITED_BROADCAST,
                exc,
            )
            return [LIMITED_BROADCAST]
    return [LIMITED_BROADCAST, *directed_broadcasts(interfaces)]
