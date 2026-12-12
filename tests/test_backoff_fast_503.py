"""During a service's restart back-off, requests answer 503 at once (1.13.3).

On the reference Pi with the printer off, the MQTT watchdog waits 60 s (then longer) before
reconnecting. Each status poll from the page waited the full 5 s request deadline for a
service that could not be ready before the back-off ended, then answered 503 with a WARNING,
every 10 s for the whole back-off.
"""

import logging
import threading
import time
from contextlib import contextmanager

import pytest
from test_mqtt_unavailable import API_KEY, _install

import web
from web import app
from web.lib.service import (
    RunState,
    Service,
    ServiceRestartSignal,
    ServiceUnavailableError,
)


class BackingOff(Service):
    def __init__(self):
        self.restart_with = None
        super().__init__()
        self.persistent = True

    def worker_run(self, timeout):
        if self.restart_with is not None:
            delay, self.restart_with = self.restart_with, None
            raise ServiceRestartSignal("test", delay=delay)
        time.sleep(0.02)


def _wait(cond, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def backing_off():
    s = BackingOff()
    s.start()
    assert _wait(lambda: s.state == RunState.Running)
    s.restart_with = 30.0
    assert _wait(lambda: s.state == RunState.Starting)
    yield s
    s.shutdown()
    s.join(2.0)


def test_await_ready_fails_at_once_inside_a_long_back_off(backing_off):
    started = time.monotonic()
    with pytest.raises(ServiceUnavailableError) as info:
        backing_off.await_ready(timeout=5.0)
    assert time.monotonic() - started < 0.5
    assert 25 <= info.value.retry_after <= 30


def test_a_back_off_shorter_than_the_deadline_is_still_waited_out():
    s = BackingOff()
    try:
        s.start()
        assert _wait(lambda: s.state == RunState.Running)
        s.restart_with = 0.5
        assert _wait(lambda: s.state == RunState.Starting)
        assert s.await_ready(timeout=5.0)
    finally:
        s.shutdown()
        s.join(2.0)


def test_a_slow_start_is_waited_for_up_to_the_deadline():
    release = threading.Event()

    class SlowStart(Service):
        def worker_start(self):
            release.wait(5.0)  # a start that is still going when the caller's deadline passes

    s = SlowStart()
    try:
        s.start()
        started = time.monotonic()
        with pytest.raises(ServiceUnavailableError) as info:
            s.await_ready(timeout=0.6)
        assert time.monotonic() - started >= 0.5
        assert info.value.retry_after is None
    finally:
        release.set()  # shutdown no longer sits out the rest of a fixed two-second start
        s.shutdown()
        s.join(2.0)


class BackingOffServices:
    def __init__(self):
        self.svcs = {"mqttqueue": object(), "mqttqueue:0": object()}

    @contextmanager
    def borrow(self, name, timeout=None):
        if name.startswith("mqttqueue"):
            raise ServiceUnavailableError(f"{name}: reconnecting in 42 s", retry_after=41.3)
        raise KeyError(name)


def test_a_known_back_off_is_a_quiet_503_with_retry_after(monkeypatch, caplog):
    _install(monkeypatch, BackingOffServices())
    with caplog.at_level(logging.DEBUG, logger=web.log.name):
        resp = app.test_client().get("/api/printer/runtime-state", headers={"X-Api-Key": API_KEY})
    assert resp.status_code == 503
    assert resp.headers["Retry-After"] == "42"
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING and "not ready" in r.getMessage()]
