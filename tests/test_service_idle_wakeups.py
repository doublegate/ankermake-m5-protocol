"""Idle service threads (T-05.4-01): a stopped service sleeps until something changes, and
still reacts at once to start() and shutdown()."""

import time

from web.lib.service import RunState, Service


class _Quiet(Service):
    def worker_start(self):
        pass

    def worker_run(self, timeout):
        self.idle(timeout=timeout)

    def worker_stop(self):
        pass


def _count_idle_calls(svc, seconds):
    calls = []
    real = svc.idle

    def counting(timeout=None):
        calls.append(timeout)
        return real(timeout=timeout)

    svc.idle = counting
    time.sleep(seconds)
    svc.idle = real
    return len(calls)


def test_a_stopped_service_does_not_wake_on_a_timer():
    svc = _Quiet()
    try:
        time.sleep(0.1)  # let it reach the idle wait
        assert _count_idle_calls(svc, 0.5) <= 1  # was about 5 (a wake-up every 0.1 s)
    finally:
        t0 = time.monotonic()
        svc.shutdown()
        assert time.monotonic() - t0 < 1.0


def test_a_stopped_service_starts_at_once():
    svc = _Quiet()
    try:
        time.sleep(0.2)
        t0 = time.monotonic()
        svc.start()
        assert svc.await_ready(timeout=2)
        assert time.monotonic() - t0 < 0.5
        assert svc.state == RunState.Running
    finally:
        svc.shutdown()


def _pppp_service_with(api):
    from web.service.pppp import PPPPService

    svc = object.__new__(PPPPService)
    svc._api = api
    svc.wanted = True
    return svc


def test_the_pppp_loop_cannot_spin_when_poll_stops_blocking():
    """PPPPService has no iteration floor (video needs every packet); if its socket ever stops
    blocking, an empty poll() must not turn into a 100% CPU loop."""
    from types import SimpleNamespace

    from libflagship.ppppapi import PPPPState

    api = SimpleNamespace(state=PPPPState.Connected, poll=lambda timeout=None: None)
    svc = _pppp_service_with(api)
    t0 = time.monotonic()
    for _ in range(200):
        svc.worker_run(timeout=0.1)
    assert time.monotonic() - t0 >= 0.15  # was ~0 s: 200 empty iterations back to back


def test_the_pppp_loop_does_not_slow_down_while_packets_arrive():
    from types import SimpleNamespace

    from libflagship.pppp import Type
    from libflagship.ppppapi import PPPPState

    pending = [SimpleNamespace(type=Type.ALIVE)] * 400  # not DRW: the loop returns after draining

    def poll(timeout=None):
        return pending.pop() if pending else None

    api = SimpleNamespace(state=PPPPState.Connected, poll=poll)
    svc = _pppp_service_with(api)
    t0 = time.monotonic()
    svc.worker_run(timeout=0.1)  # a packet first, then the non-blocking drain
    assert time.monotonic() - t0 < 0.05
