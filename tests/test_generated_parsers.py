"""Edge cases of the generated protocol parsers (BUG-16).

Malformed or short input must raise ValueError, which the PPPP and MQTT
receive loops already catch, never IndexError/struct.error or a silent
success. Valid packets must still encode and decode byte-for-byte as before.
"""

import threading
from types import SimpleNamespace

import pytest

from libflagship.pppp import P2PCmdType, Xzyh
from libflagship.ppppapi import AnkerPPPPApi


def _xzyh(data=b"ping"):
    return Xzyh(cmd=P2PCmdType.P2P_JSON_CMD, len=len(data), unk0=1, unk1=2, chan=3,
                sign_code=4, unk3=5, dev_type=6, data=data)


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
