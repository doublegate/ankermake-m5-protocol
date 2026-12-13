"""LAN search on multi-homed hosts: directed broadcasts per interface.

``255.255.255.255`` leaves a Linux host through the default-route interface only, so a printer on
a second network (a Pi-hosted access point on wlan0 while the default route is eth0) never saw the
search.  The search now also goes to each usable interface's directed broadcast address.
"""

import errno
import sys
from types import SimpleNamespace

import pytest

import cli.pppp
import libflagship.lanbroadcast as lanbroadcast
from libflagship.lanbroadcast import (
    IFF_BROADCAST,
    IFF_LOOPBACK,
    IFF_POINTOPOINT,
    IFF_RUNNING,
    IFF_UP,
    LIMITED_BROADCAST,
    InterfaceInfo,
    directed_broadcasts,
    lan_broadcast_targets,
)
from libflagship.pppp import Duid, PktLanSearch, PktPunchPkt
from libflagship.ppppapi import PPPP_LAN_PORT

UP = IFF_UP | IFF_RUNNING | IFF_BROADCAST

# Documentation ranges (RFC 5737) and the printer AP's private range stand in for real networks.
HOME_LAN = InterfaceInfo("eth0", UP, "192.0.2.255")
PRINTER_AP = InterfaceInfo("wlan0", UP, "10.207.0.255")


def _duid():
    return Duid(prefix="ABCDEF1", serial=123456, check="CHK01")


def test_directed_broadcasts_lists_every_usable_interface_in_order():
    assert directed_broadcasts([HOME_LAN, PRINTER_AP]) == ["192.0.2.255", "10.207.0.255"]


@pytest.mark.parametrize(
    "iface",
    [
        InterfaceInfo("lo", IFF_UP | IFF_RUNNING | IFF_LOOPBACK, None),
        InterfaceInfo("lo-bcast", UP | IFF_LOOPBACK, "127.255.255.255"),
        InterfaceInfo("tailscale0", IFF_UP | IFF_RUNNING | IFF_POINTOPOINT, None),
        InterfaceInfo("tun0", UP | IFF_POINTOPOINT, "198.51.100.255"),
        InterfaceInfo("br-down", IFF_UP | IFF_BROADCAST, "198.51.100.255"),  # up, no carrier
        InterfaceInfo("eth1", IFF_RUNNING | IFF_BROADCAST, "198.51.100.255"),  # administratively down
        InterfaceInfo("wlan1", UP, None),  # no IPv4 address
        InterfaceInfo("eth2", UP, "0.0.0.0"),
        InterfaceInfo("eth3", UP, "255.255.255.255"),  # already sent
        InterfaceInfo("eth4", UP, "not-an-address"),
        InterfaceInfo("eth5", UP, "224.0.0.255"),
        InterfaceInfo("nobcast", IFF_UP | IFF_RUNNING, "198.51.100.255"),
    ],
    ids=lambda iface: iface.name,
)
def test_directed_broadcasts_skips_unusable_interfaces(iface):
    assert directed_broadcasts([iface]) == []


def test_directed_broadcasts_deduplicates_and_caps_the_list():
    many = [InterfaceInfo(f"br{i}", UP, f"172.16.{i}.255") for i in range(40)]
    result = directed_broadcasts([HOME_LAN, HOME_LAN._replace(name="eth0.1"), *many])
    assert result[0] == "192.0.2.255"
    assert result.count("192.0.2.255") == 1
    assert len(result) == lanbroadcast.MAX_DIRECTED_TARGETS


def test_targets_start_with_the_limited_broadcast():
    assert lan_broadcast_targets([HOME_LAN, PRINTER_AP]) == [LIMITED_BROADCAST, "192.0.2.255", "10.207.0.255"]


def test_targets_are_only_the_limited_broadcast_off_linux(monkeypatch):
    monkeypatch.setattr(lanbroadcast.sys, "platform", "darwin")

    def must_not_run():
        raise AssertionError("interfaces must not be read off Linux")

    monkeypatch.setattr(lanbroadcast, "linux_interfaces", must_not_run)
    assert lan_broadcast_targets() == [LIMITED_BROADCAST]


def test_targets_fall_back_to_the_limited_broadcast_when_listing_fails(monkeypatch):
    monkeypatch.setattr(lanbroadcast.sys, "platform", "linux")

    def broken():
        raise OSError(errno.EPERM, "denied")

    monkeypatch.setattr(lanbroadcast, "linux_interfaces", broken)
    assert lan_broadcast_targets() == [LIMITED_BROADCAST]


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads Linux interfaces")
def test_linux_interfaces_reads_this_host():
    interfaces = lanbroadcast.linux_interfaces()
    assert interfaces, "every Linux host has at least the loopback interface"
    assert all(isinstance(iface, InterfaceInfo) for iface in interfaces)
    loopbacks = [iface for iface in interfaces if iface.flags & IFF_LOOPBACK]
    assert loopbacks and all(iface.broadcast is None for iface in loopbacks)
    targets = lan_broadcast_targets()
    assert targets[0] == LIMITED_BROADCAST
    assert not any(t.startswith("127.") for t in targets)


class _FakeBroadcastApi:
    """Records each datagram's destination; replies come from the printer AP subnet."""

    def __init__(self, responses, fail_for=()):
        self.sock = SimpleNamespace(close=lambda: None)
        self.addr = (LIMITED_BROADCAST, PPPP_LAN_PORT)
        self.sent = []
        self._responses = list(responses)
        self._fail_for = set(fail_for)

    def send(self, pkt, addr=None):
        dest = addr or self.addr
        if dest[0] in self._fail_for:
            raise OSError(errno.ENETUNREACH, "Network is unreachable")
        self.sent.append((type(pkt), dest))

    def recv(self, timeout=None):
        item = self._responses.pop(0) if self._responses else TimeoutError()
        if isinstance(item, tuple):
            msg, ip_addr = item
            self.addr = (ip_addr, PPPP_LAN_PORT)  # as AnkerPPPPBaseApi.recv() does
            return msg
        raise item


def _run_search(monkeypatch, api, targets, retries=1):
    persisted = []
    monkeypatch.setattr("cli.pppp.pppp_open_broadcast", lambda dumpfile=None: api)
    monkeypatch.setattr("cli.pppp.lan_broadcast_targets", lambda: list(targets))
    monkeypatch.setattr("cli.pppp.time.sleep", lambda seconds: None)
    monkeypatch.setattr(
        "cli.pppp.persist_printer_ip",
        lambda config, duid, ip_addr, printer_index=None: persisted.append((duid, ip_addr)) or True,
    )
    results = cli.pppp.lan_search(object(), timeout=0.9, retries=retries)
    return results, persisted


def test_lan_search_sends_to_every_broadcast_target(monkeypatch):
    targets = [LIMITED_BROADCAST, "192.0.2.255", "10.207.0.255"]
    api = _FakeBroadcastApi([(PktPunchPkt(duid=_duid()), "10.207.0.11"), TimeoutError()])

    results, persisted = _run_search(monkeypatch, api, targets)

    assert api.sent == [(PktLanSearch, (t, PPPP_LAN_PORT)) for t in targets]
    assert results == [{"duid": str(_duid()), "ip_addr": "10.207.0.11", "persisted": True}]
    assert persisted == [(str(_duid()), "10.207.0.11")]


def test_lan_search_retries_go_to_the_broadcast_targets_not_the_last_replier(monkeypatch):
    """recv() repoints api.addr at the printer that answered; a retry must still broadcast."""
    targets = [LIMITED_BROADCAST, "10.207.0.255"]
    api = _FakeBroadcastApi([(PktPunchPkt(duid=_duid()), "10.207.0.11"), TimeoutError(), TimeoutError()])

    _run_search(monkeypatch, api, targets, retries=2)

    assert [dest for _pkt, dest in api.sent] == [(t, PPPP_LAN_PORT) for t in targets] * 2


def test_lan_search_survives_an_unreachable_target(monkeypatch):
    targets = [LIMITED_BROADCAST, "192.0.2.255", "10.207.0.255"]
    api = _FakeBroadcastApi([(PktPunchPkt(duid=_duid()), "10.207.0.11")], fail_for={"192.0.2.255"})

    results, _persisted = _run_search(monkeypatch, api, targets)

    assert [dest[0] for _pkt, dest in api.sent] == [LIMITED_BROADCAST, "10.207.0.255"]
    assert [r["ip_addr"] for r in results] == ["10.207.0.11"]


def test_lan_search_raises_when_no_target_can_be_sent_to(monkeypatch):
    targets = [LIMITED_BROADCAST, "10.207.0.255"]
    api = _FakeBroadcastApi([], fail_for=set(targets))

    with pytest.raises(OSError):
        _run_search(monkeypatch, api, targets)
