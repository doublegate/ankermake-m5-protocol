"""Two PPPP sessions talking to each other over real UDP sockets on the loopback interface.

The protocol code runs unchanged on both ends: DRW chunking, ACKs, retransmission bookkeeping,
the XZYH and AABB framings and the session's reactions to handshake packets. One end plays the
printer. Nothing of ppppapi is replaced by a fake (T-06.4-01, ARCH-05).
"""

import errno
import socket
import threading
from types import SimpleNamespace

import pytest

from libflagship.pppp import (
    Duid,
    FileTransfer,
    FileTransferReply,
    Message,
    P2PCmdType,
    PktAlive,
    PktDrw,
    PktHello,
    PktP2pRdy,
    PktPunchPkt,
    Type,
)
from libflagship.ppppapi import (
    AnkerPPPPApi,
    FileUploadInfo,
    PPPPError,
    PPPPState,
    Wire,
    _bind_in_range,
    _configure_udp_socket,
)

DUID = Duid.from_string("EUPRAKM-100000-TESTS")
TIMEOUT = 5.0


def _udp():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    return sock


@pytest.fixture
def session_pair():
    """(app, printer): two connected AnkerPPPPApi threads addressed at each other."""
    app_sock, printer_sock = _udp(), _udp()
    app = AnkerPPPPApi(app_sock, DUID, addr=printer_sock.getsockname())
    printer = AnkerPPPPApi(printer_sock, DUID, addr=app_sock.getsockname())
    for api in (app, printer):
        api.state = PPPPState.Connected
        api.start()
    try:
        yield app, printer
    finally:
        for api in (app, printer):
            api.stop(timeout=2)
        app_sock.close()
        printer_sock.close()


@pytest.fixture
def session_and_peer():
    """A session (not running its thread) and a raw socket that sees what it sends."""
    sock, peer = _udp(), _udp()
    peer.settimeout(1.0)
    api = AnkerPPPPApi(sock, DUID, addr=peer.getsockname())
    api.state = PPPPState.Connected
    try:
        yield api, peer
    finally:
        sock.close()
        peer.close()


def _received(peer):
    data, _addr = peer.recvfrom(65535)
    return Message.parse(data)[0]


def _nothing_received(peer):
    peer.settimeout(0.1)
    try:
        peer.recvfrom(65535)
    except TimeoutError:
        return True
    return False


def test_an_xzyh_command_crosses_in_several_drw_chunks_and_is_acknowledged(session_pair):
    app, printer = session_pair
    payload = bytes(range(256)) * 12  # 3,072 bytes: three 1 KiB DRW packets

    start, done = app.send_xzyh(payload, cmd=P2PCmdType.P2P_JSON_CMD, chan=0, block=True, timeout=TIMEOUT)
    received = printer.recv_xzyh(chan=0, timeout=TIMEOUT)

    # XZYH adds a 16-byte header, so the 3,088 bytes need four packets
    assert int(done - start) == 4
    # the blocking write returned, so every chunk was acknowledged and nothing is left in flight
    assert app.chans[0].tx_ack == done
    assert not app.chans[0].txqueue and not app.chans[0].backlog
    assert received.cmd == P2PCmdType.P2P_JSON_CMD
    assert received.data == payload


def test_an_aabb_request_returns_the_printers_reply(session_pair):
    app, printer = session_pair
    seen = {}

    def printer_side():
        aabb, data = printer.recv_aabb(chan=1, timeout=TIMEOUT)
        seen["frametype"], seen["pos"], seen["data"] = aabb.frametype, aabb.pos, data
        printer.send_aabb(bytes([FileTransferReply.OK]), frametype=FileTransfer.REPLY, chan=1, timeout=TIMEOUT)

    worker = threading.Thread(target=printer_side)
    worker.start()
    reply = app.aabb_request(b"file-chunk", frametype=FileTransfer.DATA, pos=4096, chan=1, timeout=TIMEOUT)
    worker.join(TIMEOUT)

    assert reply == FileTransferReply.OK
    assert seen == {"frametype": FileTransfer.DATA, "pos": 4096, "data": b"file-chunk"}


def test_an_error_reply_raises_unless_the_caller_checks_it_itself(session_pair):
    app, printer = session_pair

    def reply(code):
        printer.send_aabb(bytes([code]), frametype=FileTransfer.REPLY, chan=1, timeout=TIMEOUT)

    reply(FileTransferReply.ERR_WRONG_MD5)
    with pytest.raises(PPPPError) as caught:
        app.recv_aabb_reply(chan=1, timeout=TIMEOUT)
    assert caught.value.err == FileTransferReply.ERR_WRONG_MD5
    assert "ERR_WRONG_MD5" in str(caught.value)

    reply(FileTransferReply.ERR_BUSY)
    assert app.recv_aabb_reply(chan=1, check=False, timeout=TIMEOUT) == FileTransferReply.ERR_BUSY


def test_a_reply_that_is_not_one_byte_is_refused(session_pair):
    app, printer = session_pair
    printer.send_aabb(b"\x00\x00", frametype=FileTransfer.REPLY, chan=1, timeout=TIMEOUT)

    with pytest.raises(ValueError, match="Unexpected reply"):
        app.recv_aabb_reply(chan=1, timeout=TIMEOUT)


def test_receiving_nothing_times_out_instead_of_blocking(session_and_peer):
    api, _peer = session_and_peer

    assert api.recv_xzyh(chan=0, timeout=0.05) is None
    with pytest.raises(TimeoutError, match="AABB header"):
        api.recv_aabb(chan=1, timeout=0.05)


def test_a_truncated_aabb_payload_times_out(session_and_peer):
    api, _peer = session_and_peer
    # a complete 12-byte AABB header announcing 100 bytes, followed by nothing
    from libflagship.pppp import Aabb

    header = Aabb(frametype=FileTransfer.DATA, sn=0, pos=0, len=100).pack_with_crc(b"x" * 100)[:12]
    api.chans[1].rx.write(header)

    with pytest.raises(TimeoutError, match="AABB payload"):
        api.recv_aabb(chan=1, timeout=0.05)


def test_an_xzyh_header_without_its_body_times_out(session_and_peer):
    api, _peer = session_and_peer
    from libflagship.pppp import Xzyh

    packed = Xzyh(
        cmd=P2PCmdType.P2P_JSON_CMD, len=50, data=b"y" * 50, chan=0, unk0=0, unk1=0, sign_code=0, unk3=0, dev_type=0
    ).pack()
    api.chans[0].rx.write(packed[:16])

    assert api.recv_xzyh(chan=0, timeout=0.05) is None


@pytest.mark.parametrize(
    "incoming, reply_type",
    [
        (PktAlive(), Type.ALIVE_ACK),
        (PktHello(), Type.HELLO_ACK),
        (SimpleNamespace(type=Type.DEV_LGN_CRC), Type.DEV_LGN_ACK_CRC),
    ],
)
def test_keepalive_and_hello_packets_are_answered(session_and_peer, incoming, reply_type):
    api, peer = session_and_peer
    if not isinstance(incoming, SimpleNamespace):
        incoming = Message.parse(incoming.pack())[0]

    api.process(incoming)

    assert _received(peer).type == reply_type


def test_p2p_ready_is_acknowledged_and_connects_the_session(session_and_peer):
    api, peer = session_and_peer
    api.state = PPPPState.Connecting

    api.process(Message.parse(PktP2pRdy(duid=DUID).pack())[0])

    ack = _received(peer)
    assert ack.type == Type.P2P_RDY_ACK
    assert str(ack.duid) == str(DUID)
    assert api.state == PPPPState.Connected


def test_a_punch_while_connecting_answers_close_then_ready(session_and_peer):
    api, peer = session_and_peer
    api.state = PPPPState.Connecting
    punch = Message.parse(PktPunchPkt(duid=DUID).pack())[0]

    api.process(punch)
    assert [_received(peer).type, _received(peer).type] == [Type.CLOSE, Type.P2P_RDY]

    api.state = PPPPState.Connected
    api.process(punch)
    assert _nothing_received(peer)


def test_a_drw_is_acknowledged_and_delivered_but_one_for_a_bad_channel_is_dropped(session_and_peer):
    api, peer = session_and_peer

    api.process(Message.parse(PktDrw(chan=2, index=0, data=b"hello").pack())[0])
    ack = _received(peer)
    assert ack.type == Type.DRW_ACK
    assert (ack.chan, list(ack.acks)) == (2, [0])
    assert api.chans[2].read(5, timeout=0) == b"hello"

    api.process(SimpleNamespace(type=Type.DRW, chan=9, index=0, data=b"x"))
    api.process(SimpleNamespace(type=Type.DRW_ACK, chan=-1, acks=[0]))
    assert _nothing_received(peer)


def test_a_remote_close_ends_the_session():
    sock = _udp()
    try:
        api = AnkerPPPPApi(sock, DUID, addr=("127.0.0.1", 9))
        with pytest.raises(ConnectionResetError):
            api.process(SimpleNamespace(type=Type.CLOSE))
    finally:
        sock.close()


def test_an_idle_or_closed_session_refuses_to_send_or_receive():
    sock = _udp()
    try:
        api = AnkerPPPPApi(sock, DUID, addr=("127.0.0.1", 9))
        for state in (PPPPState.Idle, PPPPState.Disconnected):
            api.state = state
            with pytest.raises(ConnectionError):
                api.send(PktAlive())
            with pytest.raises(ConnectionError):
                api.recv(timeout=0)
    finally:
        sock.close()


def test_a_dumper_sees_every_packet_in_both_directions(session_and_peer):
    api, peer = session_and_peer
    seen = []
    api.set_dumper(
        SimpleNamespace(
            tx=lambda data, addr: seen.append(("tx", data)), rx=lambda data, addr: seen.append(("rx", data))
        )
    )

    api.send(PktAlive())
    raw, _addr = peer.recvfrom(65535)
    peer.sendto(PktAlive().pack(), api.sock.getsockname())
    msg = api.recv(timeout=TIMEOUT)

    assert msg.type == Type.ALIVE
    assert seen == [("tx", raw), ("rx", PktAlive().pack())]


def test_file_upload_info_from_file_matches_from_data(tmp_path):
    path = tmp_path / "my part (v2).gcode"
    path.write_bytes(b"G28\nG1 X10\n")

    info = FileUploadInfo.from_file(str(path), user_name="user", user_id="uid", machine_id="mid")

    assert info == FileUploadInfo.from_data(b"G28\nG1 X10\n", str(path), "user", "uid", "mid")
    assert info.name == "my_part__v2_.gcode"
    assert bytes(info) == f"0,my_part__v2_.gcode,11,{info.md5},user,uid,mid".encode() + b"\x00"


def test_wire_peek_and_read_time_out_when_too_little_data_arrives():
    wire = Wire()
    wire.write(b"abc")

    assert wire.peek(4, timeout=0.01) is None
    assert wire.read(4, timeout=0.01) is None
    assert wire.peek(3, timeout=0) == b"abc"
    assert wire.read(2, timeout=0) == b"ab"
    assert wire.read(1, timeout=0) == b"c"


def test_a_taken_fixed_local_port_names_the_likely_cause():
    holder = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    holder.bind(("", 0))
    port = holder.getsockname()[1]
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        with pytest.raises(RuntimeError, match="another ankerctl instance"):
            _configure_udp_socket(sock, local_port=port)
    finally:
        sock.close()
        holder.close()


class _RefusingSocket:
    def __init__(self, err):
        self.err = err
        self.attempts = []

    def bind(self, addr):
        self.attempts.append(addr[1])
        raise OSError(self.err, "refused")


def test_binding_in_a_range_stops_at_an_error_other_than_address_in_use():
    sock = _RefusingSocket(errno.EACCES)

    with pytest.raises(OSError) as caught:
        _bind_in_range(sock, (40000, 40005))

    assert caught.value.errno == errno.EACCES
    assert sock.attempts == [40000]
