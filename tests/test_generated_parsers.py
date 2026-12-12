"""Edge cases of the generated protocol parsers (BUG-16).

Malformed or short input must raise ValueError, which the PPPP and MQTT
receive loops already catch, never IndexError/struct.error or a silent
success. Valid packets must still encode and decode byte-for-byte as before.
"""

import threading
from socket import AF_INET
from types import SimpleNamespace

import pytest

from libflagship.amtypes import Bytes, IPv4, String, Zeroes, i32le, u8, u16le, u32be
from libflagship.mqtt import MqttMsg, MqttMsgType, MqttPktType
from libflagship.pppp import (
    Aabb,
    Duid,
    FileTransfer,
    Host,
    Message,
    P2PCmdType,
    PktDevLgnCrc,
    PktDrw,
    PktDrwAck,
    PktLanSearch,
    PktPunchPkt,
    PktSessionReady,
    Version,
    Xzyh,
)
from libflagship.ppppapi import AnkerPPPPApi


def _xzyh(data=b"ping"):
    return Xzyh(
        cmd=P2PCmdType.P2P_JSON_CMD, len=len(data), unk0=1, unk1=2, chan=3, sign_code=4, unk3=5, dev_type=6, data=data
    )


class _Chan:
    def __init__(self, buf):
        self.buf = buf
        self.lock = threading.Lock()

    def peek(self, size, timeout=None):
        return self.buf[:size] if len(self.buf) >= size else None

    def read(self, size, timeout=None):
        if len(self.buf) < size:
            return None
        out, self.buf = self.buf[:size], self.buf[size:]
        return out


def test_xzyh_parse_header_reads_only_the_fixed_header():
    wire = _xzyh(b"payload").pack()

    header, rest = Xzyh.parse_header(wire[:16])

    assert header.len == 7
    assert header.cmd == P2PCmdType.P2P_JSON_CMD
    assert (header.chan, header.sign_code, header.dev_type) == (3, 4, 6)
    assert header.data == b""
    assert rest == b""


def test_xzyh_parse_header_rejects_short_header():
    with pytest.raises(ValueError):
        Xzyh.parse_header(_xzyh().pack()[:15])


def test_recv_xzyh_reads_header_then_payload():
    wire = _xzyh(b"hello").pack()
    api = SimpleNamespace(chans=[None, _Chan(wire)])

    xzyh = AnkerPPPPApi.recv_xzyh(api, chan=1, timeout=0)

    assert xzyh.len == 5
    assert xzyh.data == b"hello"


# --- wire compatibility -----------------------------------------------------
#
# Byte strings recorded from the parsers before the BUG-16 changes. Every
# fixture must still pack to exactly these bytes and parse back to an object
# that packs to the same bytes again.

KEY = b"0123456789abcdef"


def _host(addr="192.168.1.25", port=32108):
    return Host(afam=AF_INET, port=port, addr=addr)


def _duid():
    return Duid(prefix="ABCDEF1", serial=123456, check="CHK01")


def _mqtt(m5):
    return MqttMsg(
        size=0,
        m3=5,
        m4=1,
        m5=m5,
        m6=5,
        m7=ord("F"),
        packet_type=MqttPktType.Single,
        packet_num=7,
        time=1712345678,
        device_guid="device-guid-123",
        padding=(b"\x11" * 12 if m5 == 1 else b"\x22" * 11),
        data=b'{"ok":true}',
    )


def _message_parse(data):
    return Message.parse(data)


def _mqtt_parse(data):
    return MqttMsg.parse(data, KEY)


GOLDEN = [
    ("host", _host, Host.parse, lambda o: o.pack(), "00026c7d1901a8c00000000000000000"),
    ("duid", _duid, Duid.parse, lambda o: o.pack(), "41424344454631000001e24043484b3031000000"),
    ("xzyh", lambda: _xzyh(b"ping"), Xzyh.parse, lambda o: o.pack(), "585a5948a4060400000001020304050670696e67"),
    ("lan_search", PktLanSearch, _message_parse, lambda o: o.pack(), "f1300000"),
    (
        "drw",
        lambda: PktDrw(chan=1, index=42, data=b"chunk"),
        _message_parse,
        lambda o: o.pack(),
        "f1d00009d101002a6368756e6b",
    ),
    (
        "drw_ack",
        lambda: PktDrwAck(chan=1, count=2, acks=[1, 2]),
        _message_parse,
        lambda o: o.pack(),
        "f1d10008d101000200010002",
    ),
    (
        "punch",
        lambda: PktPunchPkt(duid=_duid()),
        _message_parse,
        lambda o: o.pack(),
        "f141001441424344454631000001e24043484b3031000000",
    ),
    (
        "dev_login",
        lambda: PktDevLgnCrc(duid=_duid(), nat_type=1, version=Version(major=1, minor=2, patch=3), host=_host()),
        _message_parse,
        lambda o: o.pack(),
        "f112002c8d42c11c7352c17e74d1c07a1f6c5766050e0adec7e9ae3326a4b08f073b9e50bff6368c9f4264f6cf8fdb73",
    ),
    (
        "session_ready",
        lambda: PktSessionReady(
            duid=_duid(),
            handle=12,
            max_handles=16,
            active_handles=3,
            startup_ticks=99,
            b1=1,
            b2=2,
            b3=3,
            b4=4,
            addr_local=_host("192.168.1.10", 32108),
            addr_wan=_host("10.0.0.25", 32100),
            addr_relay=_host("8.8.8.8", 32100),
        ),
        _message_parse,
        lambda o: o.pack(),
        "f1f90054010f0e260378bdd943f5dc3039860cb9ea3390014d31be788cb196ef"
        "2256b9d9407176202e11947886463f7ea7e842087936307a14a0f760717620242c"
        "7ea7e8420879363078e83fb661595e5a28b727e12235f4",
    ),
    (
        "mqtt_m5",
        lambda: _mqtt(2),
        _mqtt_parse,
        lambda o: o.pack(KEY),
        "4d4151000501020546c007004e5210666465766963652d677569642d31323300"
        "00000000000000000000000000000000000000000022222222222222222222222e"
        "fc4b4de125a367eaf37ac9f43e741d7d",
    ),
    (
        "mqtt_m5c",
        lambda: _mqtt(1),
        _mqtt_parse,
        lambda o: o.pack(KEY),
        "4d4129000501010546c007001111111111111111111111112efc4b4de125a367eaf37ac9f43e741d79",
    ),
]


@pytest.mark.parametrize("name,build,parse,pack,expected", GOLDEN, ids=[g[0] for g in GOLDEN])
def test_valid_packets_keep_their_wire_format(name, build, parse, pack, expected):
    wire = bytes.fromhex(expected)

    assert pack(build()) == wire
    parsed, rest = parse(wire)
    assert rest == b""
    assert pack(parsed) == wire


def test_aabb_with_crc_keeps_its_wire_format():
    wire = bytes.fromhex("aabb01070004000004000000646174612168")

    assert Aabb(frametype=FileTransfer.DATA, sn=7, pos=1024, len=4).pack_with_crc(b"data") == wire
    header, data, rest = Aabb.parse_with_crc(wire)
    assert (header.sn, header.pos, header.len, data, rest) == (7, 1024, 4, b"data", b"")


# --- short input --------------------------------------------------------------


@pytest.mark.parametrize(
    "parse",
    [
        lambda: Zeroes.parse(b"", 8),
        lambda: Zeroes.parse(b"\x00" * 3, 4),
        lambda: Bytes.parse(b"abc", 4),
        lambda: String.parse(b"", 4),
        lambda: String.parse(b"ab", 4),
        lambda: u8.parse(b""),
        lambda: u16le.parse(b"\x01"),
        lambda: u32be.parse(b"\x01\x02\x03"),
        lambda: i32le.parse(b""),
        lambda: IPv4.parse(b"\x01\x02"),
    ],
    ids=[
        "zeroes-empty",
        "zeroes-short",
        "bytes",
        "string-empty",
        "string-short",
        "u8",
        "u16le",
        "u32be",
        "i32le",
        "ipv4",
    ],
)
def test_short_input_raises_value_error(parse):
    with pytest.raises(ValueError):
        parse()


def test_xzyh_parse_rejects_truncated_payload():
    wire = _xzyh(b"payload").pack()

    with pytest.raises(ValueError):
        Xzyh.parse(wire[:-1])


def test_xzyh_parse_rejects_truncated_header():
    with pytest.raises(ValueError):
        Xzyh.parse(_xzyh().pack()[:10])


def test_exact_length_input_still_parses():
    assert Zeroes.parse(b"\x00" * 4 + b"x", 4) == (b"\x00" * 4, b"x")
    assert Bytes.parse(b"abcd", 4) == (b"abcd", b"")
    assert String.parse(b"abc\x00rest", 4) == ("abc", b"rest")
    assert u16le.parse(b"\x01\x02") == (0x0201, b"")


# --- String.pack ----------------------------------------------------------------


@pytest.mark.parametrize(
    "value,size,expected",
    [
        ("abc", 4, b"abc\x00"),
        ("abcdef", 4, b"abc\x00"),
        ("", 3, b"\x00\x00\x00"),
        ("ééééé", 6, "éé".encode() + b"\x00\x00"),
        ("aé", 3, b"a\x00\x00"),
    ],
)
def test_string_pack_fills_exactly_size_bytes(value, size, expected):
    packed = String.pack(value, size)

    assert packed == expected
    assert len(packed) == size
    assert String.parse(packed, size)[0] == expected[:-1].decode()


# --- MQTT enums -------------------------------------------------------------------


def test_mqtt_msg_type_packs_as_u16le():
    cmd = MqttMsgType.ZZ_MQTT_CMD_GCODE_COMMAND

    assert cmd.pack() == b"\x13\x04"
    assert MqttMsgType.parse(b"\x13\x04rest") == (cmd, b"rest")


def test_mqtt_packet_type_still_packs_as_one_byte():
    assert MqttPktType.Single.pack() == b"\xc0"
    assert MqttPktType.parse(b"\xc1x") == (MqttPktType.MultiBegin, b"x")


@pytest.mark.parametrize(
    "parse",
    [
        lambda: MqttPktType.parse(b""),
        lambda: MqttMsgType.parse(b"\x13"),
    ],
)
def test_mqtt_enum_short_input_raises_value_error(parse):
    with pytest.raises(ValueError):
        parse()


# --- PPPP Message framing -----------------------------------------------------


@pytest.mark.parametrize(
    "wire",
    [
        b"",
        b"\xf1\x30\x00",
        bytes.fromhex("f2300000"),
        bytes.fromhex("f1300005"),
        bytes.fromhex("f1d00009d101002a6368756e"),
    ],
    ids=["empty", "short-header", "bad-magic", "lan-search-declares-more", "drw-truncated"],
)
def test_message_parse_rejects_bad_framing(wire):
    with pytest.raises(ValueError):
        Message.parse(wire)
