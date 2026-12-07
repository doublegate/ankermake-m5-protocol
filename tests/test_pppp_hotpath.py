"""PPPP hot path (T-05.1-01, T-05.1-02): no per-packet work for debug logging that is off, cheap
idle polls, and channel queues that stay correct with deque/heap bookkeeping."""

import logging
import socket

import pytest

import libflagship.ppppapi as ppppapi
from libflagship.cyclic import CyclicU16
from libflagship.pppp import Duid, Message, PktDrw, PktDrwAck
from libflagship.ppppapi import AnkerPPPPAsyncApi, Channel, PPPPState


@pytest.fixture
def api_and_peer():
    api_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    api_sock.bind(("127.0.0.1", 0))
    peer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    peer.bind(("127.0.0.1", 0))
    peer.settimeout(1.0)
    api = AnkerPPPPAsyncApi(api_sock, duid=Duid.from_string("EUPRAKM-100000-TESTS"), addr=peer.getsockname())
    api.state = PPPPState.Connected
    try:
        yield api, peer
    finally:
        api_sock.close()
        peer.close()


@pytest.fixture
def debug_off():
    logger = logging.getLogger()
    level = logger.level
    logger.setLevel(logging.WARNING)
    try:
        yield
    finally:
        logger.setLevel(level)


def test_send_does_not_reparse_the_packet_it_already_holds(api_and_peer, debug_off, monkeypatch):
    api, peer = api_and_peer

    def no_parse(*args, **kwargs):
        raise AssertionError("send() re-parsed its own packet")

    monkeypatch.setattr(Message, "parse", no_parse)
    api.send(PktDrw(chan=1, index=7, data=b"x" * 32))
    assert peer.recv(2048) == PktDrw(chan=1, index=7, data=b"x" * 32).pack()


def test_send_and_recv_do_not_format_packets_when_debug_is_off(api_and_peer, debug_off, monkeypatch):
    api, peer = api_and_peer
    formatted = []
    original = PktDrw.__repr__
    monkeypatch.setattr(PktDrw, "__repr__", lambda self: formatted.append(1) or original(self))

    api.send(PktDrw(chan=1, index=1, data=b"y" * 16))
    peer.recv(2048)
    peer.sendto(PktDrw(chan=1, index=2, data=b"z" * 16).pack(), api.sock.getsockname())
    msg = api.recv(timeout=1.0)

    assert msg.index == 2
    assert formatted == []


def test_debug_logging_still_shows_packets(api_and_peer, caplog):
    api, peer = api_and_peer
    with caplog.at_level(logging.DEBUG):
        api.send(PktDrw(chan=1, index=3, data=b"d" * 8))
        peer.recv(2048)
        peer.sendto(PktDrw(chan=1, index=4, data=b"e" * 8).pack(), api.sock.getsockname())
        api.recv(timeout=1.0)
    text = caplog.text
    assert "TX  --> PktDrw" in text
    assert "RX <--  PktDrw" in text


def test_recv_restores_the_socket_timeout(api_and_peer):
    api, peer = api_and_peer
    api.sock.settimeout(2.5)
    peer.sendto(PktDrw(chan=1, index=5, data=b"t").pack(), api.sock.getsockname())
    api.recv(timeout=0.5)
    assert api.sock.gettimeout() == 2.5
    with pytest.raises(TimeoutError):
        api.recv(timeout=0.01)
    assert api.sock.gettimeout() == 2.5


def test_an_idle_channel_poll_skips_the_clock_and_the_queues(monkeypatch):
    chan = Channel(index=3)

    def no_clock():
        raise AssertionError("idle poll read the clock")

    monkeypatch.setattr(ppppapi.time, "monotonic", no_clock)
    assert chan.poll() == []


def test_backlog_drains_in_order_and_each_packet_is_sent_once_when_acked():
    chan = Channel(index=1, max_in_flight=8)
    chan.write(bytes(range(256)) * 4 * 100, block=False)  # 100 packets
    sent = []
    while chan.backlog or chan.txqueue:
        out = chan.poll()
        sent.extend(int(p.index) for p in out)
        chan.rx_ack({p.index for p in out})
    assert sent == list(range(100))
    assert chan.tx_ack == CyclicU16(100)


def test_unacked_packets_are_retransmitted_once_per_poll_in_deadline_order(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(ppppapi.time, "monotonic", lambda: now[0])
    chan = Channel(index=1, max_in_flight=4)
    chan.write(b"a" * 1024 * 3, block=False)

    first = chan.poll()
    assert [int(p.index) for p in first] == []  # deadline == now: not yet due
    now[0] += 0.01
    first = chan.poll()
    assert [int(p.index) for p in first] == [0, 1, 2]

    chan.rx_ack({CyclicU16(1)})
    now[0] += 10.0  # far past every deadline: still one retransmission each
    again = chan.poll()
    assert [int(p.index) for p in again] == [0, 2]


def test_an_ack_packet_round_trips_through_send(api_and_peer, debug_off):
    api, peer = api_and_peer
    api.send(PktDrwAck(chan=1, count=2, acks=[4, 5]))
    assert Message.parse(peer.recv(2048))[0].acks == [4, 5]


def _write_in_thread(chan, payload, **kw):
    import threading

    result = {}

    def target():
        result["ret"] = chan.write(payload, **kw)

    t = threading.Thread(target=target, daemon=True)
    t.start()
    return t, result


def test_an_ack_that_advances_tx_ack_signals_the_writer():
    """The writer waits for tx_ack; rx_ack() moves it, so rx_ack() must wake the writer.
    Idle polls no longer signal every channel on every packet."""
    chan = Channel(index=1)
    chan.write(b"p" * 2048, block=False)
    sent = chan.poll()
    chan.event.clear()
    chan.rx_ack({sent[1].index})  # out of order: tx_ack cannot move yet
    assert not chan.event.is_set()
    chan.rx_ack({sent[0].index})
    assert chan.tx_ack == CyclicU16(2)
    assert chan.event.is_set()


def test_an_empty_blocking_write_returns_at_once():
    chan = Channel(index=1)
    t, result = _write_in_thread(chan, b"", block=True)
    t.join(1.0)
    assert not t.is_alive()
    assert result["ret"] == (CyclicU16(0), CyclicU16(0))


def test_an_idle_poll_does_not_signal_the_channel():
    chan = Channel(index=1)
    chan.event.clear()
    chan.poll()
    assert not chan.event.is_set()
