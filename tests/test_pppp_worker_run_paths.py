"""Characterization of PPPPService.worker_run() (T-07.6-01).

worker_run() is the PPPP hot path tuned in sprint 5.1 (complexity 31). These tests pin every
branch through it with real Channel objects, so splitting it into helpers cannot change which
packets reach the handlers, which restart reasons are raised, or how many polls it makes.
"""

import threading
from types import SimpleNamespace

import pytest

from libflagship.pppp import Aabb, FileTransfer, P2PCmdType, Type, Xzyh
from libflagship.ppppapi import Channel, PPPPState
from web.lib.service import ServiceRestartSignal
from web.service.pppp import PPPPService

DRAIN_LIMIT = 4096


class FakeApi:
    """poll() hands out `first` once, then `drained` empty-socket results (None ends the drain)."""

    def __init__(self, first=None, *, chans=None, state=PPPPState.Connected, drained=0, on_poll=None):
        self.state = state
        self.chans = chans if chans is not None else [Channel(0), Channel(1)]
        self.polls = []
        self._results = [first] + [SimpleNamespace(type=Type.DRW_ACK, chan=0)] * drained
        self._on_poll = on_poll

    def poll(self, timeout=None):
        self.polls.append(timeout)
        if self._on_poll is not None:
            self._on_poll(self, len(self.polls))
        if self._results:
            return self._results.pop(0)
        return None


def _service(api, *, wanted=True):
    svc = object.__new__(PPPPService)
    svc._api = api
    svc.wanted = wanted
    svc._handler_lock = threading.Lock()
    svc.xzyh_handlers = []
    svc.notified = []
    svc.notify = svc.notified.append
    svc._note_connection_lost = lambda: 2.5
    return svc


def _drw(chan):
    return SimpleNamespace(type=Type.DRW, chan=chan)


def _xzyh(payload, chan=1):
    frame = Xzyh(
        cmd=P2PCmdType.P2P_SEND_FILE,
        len=len(payload),
        unk0=0,
        unk1=0,
        chan=chan,
        sign_code=0,
        unk3=0,
        dev_type=0,
        data=payload,
    )
    return frame.pack()


def _aabb(data=b"\x00"):
    return Aabb(frametype=FileTransfer.REPLY, sn=0, pos=0, len=len(data)).pack_with_crc(data)


def _feed(chan, raw):
    chan.rx_drw(int(chan.rx_ctr), raw)


def _restart_reason(svc, timeout=0.0):
    with pytest.raises(ServiceRestartSignal) as info:
        svc.worker_run(timeout=timeout)
    return str(info.value), info.value.delay


# --- before the poll ------------------------------------------------------------------------


def test_a_missing_api_restarts_a_wanted_service():
    svc = _service(None)
    assert _restart_reason(svc) == ("PPPP API missing while service is wanted", 2.5)


def test_a_missing_api_is_ignored_when_the_service_is_not_wanted():
    assert _service(None, wanted=False).worker_run(timeout=0.0) is None


def test_a_disconnected_api_restarts_a_wanted_service():
    api = FakeApi(state=PPPPState.Disconnected)
    svc = _service(api)
    assert _restart_reason(svc) == ("PPPP API exists but is not connected while service is wanted", 2.5)
    assert api.polls == []


def test_a_disconnected_api_is_left_alone_when_the_service_is_not_wanted():
    api = FakeApi(state=PPPPState.Disconnected)
    assert _service(api, wanted=False).worker_run(timeout=0.0) is None
    assert api.polls == []


# --- the poll and the drain -----------------------------------------------------------------


@pytest.mark.parametrize("error", [ConnectionResetError(), OSError("gone")])
def test_a_failing_poll_restarts_a_wanted_service(error):
    api = FakeApi()
    api.poll = lambda timeout=None: (_ for _ in ()).throw(error)
    svc = _service(api)
    reason, delay = _restart_reason(svc)
    assert (reason, delay) == ("", 2.5)


def test_a_failing_poll_is_ignored_when_the_service_is_not_wanted():
    api = FakeApi()
    api.poll = lambda timeout=None: (_ for _ in ()).throw(OSError("gone"))
    assert _service(api, wanted=False).worker_run(timeout=0.0) is None


def test_the_socket_is_drained_without_blocking_after_the_first_poll():
    api = FakeApi(drained=5)
    _service(api).worker_run(timeout=0.25)
    # one blocking poll, five packets drained, one empty poll that ends the drain
    assert api.polls == [0.25] + [0] * 6


def test_the_drain_stops_after_its_limit():
    api = FakeApi(drained=DRAIN_LIMIT + 10)
    _service(api).worker_run(timeout=0.0)
    assert len(api.polls) == 1 + DRAIN_LIMIT


def test_a_drain_error_is_swallowed():
    def fail_on_drain(api, n):
        if n == 2:
            raise ConnectionResetError()

    api = FakeApi(_drw(0), on_poll=fail_on_drain)
    _feed(api.chans[0], _aabb(b"\x00"))
    svc = _service(api)
    svc.worker_run(timeout=0.0)
    assert len(svc.notified) == 1


# --- after the drain ------------------------------------------------------------------------


def test_an_api_removed_during_the_drain_restarts_a_wanted_service():
    holder = {}

    def drop(api, n):
        holder["svc"]._api = None

    svc = _service(FakeApi(on_poll=drop))
    holder["svc"] = svc
    assert _restart_reason(svc) == ("PPPP API disappeared during worker loop", 2.5)


def test_an_api_removed_during_the_drain_is_ignored_when_not_wanted():
    holder = {}
    svc = _service(FakeApi(on_poll=lambda api, n: setattr(holder["svc"], "_api", None)), wanted=False)
    holder["svc"] = svc
    assert svc.worker_run(timeout=0.0) is None


def test_an_api_disconnected_during_the_drain_restarts_a_wanted_service():
    svc = _service(FakeApi(_drw(0), on_poll=lambda api, n: setattr(api, "state", PPPPState.Disconnected)))
    assert _restart_reason(svc) == ("PPPP API disconnected during worker loop", 2.5)


def test_an_api_disconnected_during_the_drain_is_ignored_when_not_wanted():
    api = FakeApi(_drw(0), on_poll=lambda api, n: setattr(api, "state", PPPPState.Disconnected))
    svc = _service(api, wanted=False)
    _feed(api.chans[0], _aabb())
    assert svc.worker_run(timeout=0.0) is None
    assert svc.notified == []


def test_a_video_gap_is_skipped_and_channel_one_drained_even_without_a_message():
    api = FakeApi(None)
    video = api.chans[1]
    frame = _xzyh(b"frame-after-gap")
    # index 0 never arrives; nine later packets are queued behind the gap
    video.rx_drw(1, frame)
    for i in range(2, 10):
        video.rx_drw(i, b"")
    seen = []
    svc = _service(api)
    svc.xzyh_handlers.append(seen.append)

    svc.worker_run(timeout=0.0)

    assert [(chan, x.data) for chan, x in seen] == [(1, b"frame-after-gap")]


# --- dispatch of the polled message ---------------------------------------------------------


@pytest.mark.parametrize("msg", [None, SimpleNamespace(type=Type.DRW_ACK, chan=0)])
def test_only_drw_messages_are_dispatched(msg):
    api = FakeApi(msg)
    _feed(api.chans[0], _aabb())
    svc = _service(api)
    svc.worker_run(timeout=0.0)
    assert svc.notified == []


def test_an_aabb_reply_is_read_and_notified():
    api = FakeApi(_drw(0))
    _feed(api.chans[0], _aabb(b"\x00"))
    svc = _service(api)

    svc.worker_run(timeout=0.0)

    ((chan, aabb),) = svc.notified
    assert (chan, aabb.frametype, aabb.data) == (0, FileTransfer.REPLY, b"\x00")
    assert api.chans[0].peek(1, timeout=0) is None


@pytest.mark.parametrize("cut", [0, 3, 8, 13])
def test_an_incomplete_aabb_reply_waits_for_more_data(cut):
    api = FakeApi(_drw(0))
    raw = _aabb(b"\x00")
    _feed(api.chans[0], raw[:cut])
    svc = _service(api)

    svc.worker_run(timeout=0.0)

    assert svc.notified == []
    if cut:
        assert api.chans[0].peek(cut, timeout=0) == raw[:cut]


def test_an_aabb_reply_with_more_than_one_byte_is_an_error():
    api = FakeApi(_drw(0))
    _feed(api.chans[0], _aabb(b"\x00\x01"))
    with pytest.raises(ValueError, match="Unexpected reply from aabb request"):
        _service(api).worker_run(timeout=0.0)


def test_xzyh_frames_are_drained_to_the_handlers_in_order():
    api = FakeApi(_drw(1))
    for payload in (b"one", b"two", b"three"):
        _feed(api.chans[1], _xzyh(payload))
    seen = []
    svc = _service(api)
    svc.xzyh_handlers.append(seen.append)

    svc.worker_run(timeout=0.0)

    assert [(chan, x.data) for chan, x in seen] == [(1, b"one"), (1, b"two"), (1, b"three")]
    assert svc.notified == []


def test_garbage_on_the_video_channel_is_skipped_to_the_next_frame():
    api = FakeApi(_drw(1))
    _feed(api.chans[1], b"junk" + _xzyh(b"frame"))
    seen = []
    svc = _service(api)
    svc.xzyh_handlers.append(seen.append)

    svc.worker_run(timeout=0.0)

    assert [x.data for _, x in seen] == [b"frame"]


def test_garbage_on_the_video_channel_without_a_frame_waits():
    api = FakeApi(_drw(1))
    _feed(api.chans[1], b"junkjunk")
    seen = []
    svc = _service(api)
    svc.xzyh_handlers.append(seen.append)

    svc.worker_run(timeout=0.0)

    assert seen == []


def test_garbage_on_another_channel_is_an_error():
    api = FakeApi(_drw(0))
    _feed(api.chans[0], b"junk")
    with pytest.raises(ValueError, match=r"Unexpected data in stream: b'junk'"):
        _service(api).worker_run(timeout=0.0)


def test_an_empty_channel_is_left_alone():
    api = FakeApi(_drw(0))
    svc = _service(api)
    svc.worker_run(timeout=0.0)
    assert svc.notified == []
