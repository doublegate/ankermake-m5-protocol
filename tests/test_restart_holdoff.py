"""A service's own restart (ServiceRestartSignal) on the reference Pi with the printer off (1.13.2).

The MQTT watchdog says "reconnecting in 60 s", but the delay was spent before the stop, still
on the dead connection, and the restart then happened at once. Meanwhile every /ws/mqtt
stream ended as soon as the service left Running, and the page's reconnects found it
Stopping: ServiceManager.get() logged "Service started while waiting for it to stop", the
stale ready flag let the stream start and end at once, and the page reconnected every
second for the whole back-off.
"""

import logging
import threading
import time

import pytest

from web.lib.service import RunState, Service, ServiceManager, ServiceRestartSignal


class RestartingService(Service):
    """Runs until told to raise ServiceRestartSignal(delay); records worker transitions."""

    def __init__(self):
        self.events = []
        self.restart_with = None
        self.lock = threading.Lock()
        super().__init__()
        self.persistent = True

    def _record(self, what):
        with self.lock:
            self.events.append((what, time.monotonic()))

    def worker_start(self):
        self._record("start")

    def worker_run(self, timeout):
        delay = self.restart_with
        if delay is not None:
            self.restart_with = None
            self._record("restart-signal")
            raise ServiceRestartSignal("test", delay=delay)
        self.notify({"tick": time.monotonic()})
        time.sleep(0.02)

    def worker_stop(self):
        self._record("stop")

    def times(self, what):
        with self.lock:
            return [t for w, t in self.events if w == what]


def _wait(cond, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def svc():
    s = RestartingService()
    s.start()
    assert _wait(lambda: s.state == RunState.Running)
    yield s
    s.shutdown()
    s.join(2.0)


def test_a_restart_disconnects_first_and_waits_before_reconnecting(svc):
    svc.restart_with = 0.6
    assert _wait(lambda: len(svc.times("start")) == 2)
    signal = svc.times("restart-signal")[0]
    stop = svc.times("stop")[0]
    second_start = svc.times("start")[1]
    assert stop - signal < 0.3  # disconnects at once, not after the delay
    assert second_start - stop >= 0.55  # the delay is spent disconnected


def test_a_new_borrower_during_a_restart_waits_without_a_false_warning(svc, caplog):
    manager = ServiceManager()
    manager.register("svc", svc)
    svc.restart_with = 0.5
    assert _wait(lambda: svc.state in (RunState.Stopping, RunState.Stopped, RunState.Starting), 2)
    with caplog.at_level(logging.WARNING), manager.borrow("svc") as borrowed:
        assert borrowed.state == RunState.Running  # waited for the restart to finish
    assert "while waiting for it to stop" not in caplog.text


def test_a_stream_survives_the_services_own_restart(svc):
    manager = ServiceManager()
    manager.register("svc", svc)
    seen = []
    done = threading.Event()

    def consume():
        for item in manager.stream("svc", keep_streaming=lambda: not done.is_set()):
            seen.append(item["tick"])
            if done.is_set():
                break

    t = threading.Thread(target=consume, daemon=True)
    t.start()
    assert _wait(lambda: len(seen) > 2)
    svc.restart_with = 1.6  # longer than the stream's 1 s poll, like the real 60 s back-off
    assert _wait(lambda: len(svc.times("start")) == 2, 5)
    restarted_at = svc.times("start")[1]
    assert _wait(lambda: any(tick > restarted_at for tick in seen))  # same stream, after the restart
    assert t.is_alive()
    done.set()
    t.join(3.0)


def test_a_real_stop_still_ends_the_stream():
    s = RestartingService()
    s.persistent = False
    manager = ServiceManager()
    manager.register("svc", s)
    ended = threading.Event()

    def consume():
        for _ in manager.stream("svc"):
            pass
        ended.set()

    t = threading.Thread(target=consume, daemon=True)
    t.start()
    try:
        assert _wait(lambda: s.state == RunState.Running)
        s.stop()
        assert ended.wait(3.0)
    finally:
        s.shutdown()
        s.join(2.0)


# --- review of #29: a cancelled restart delay ------------------------------------------------


class AbandoningService(RestartingService):
    def __init__(self):
        self.abandoned = 0
        super().__init__()

    def worker_abandon(self):
        self.abandoned += 1


def test_a_stop_during_the_restart_delay_forgets_the_delay(svc):
    svc.restart_with = 5.0
    assert _wait(lambda: len(svc.times("stop")) == 1)
    svc.stop()
    assert _wait(lambda: svc.state == RunState.Stopped)
    svc.start()
    assert _wait(lambda: len(svc.times("start")) == 2, 2.0)  # a deliberate start: no old back-off


def test_wake_cancels_a_pending_restart_delay(svc):
    svc.restart_with = 5.0
    assert _wait(lambda: len(svc.times("stop")) == 1)
    svc.wake()  # the Reconnect button
    assert _wait(lambda: len(svc.times("start")) == 2, 2.0)


def test_cancelling_a_pending_restart_lets_the_service_clean_up():
    """A worker that keeps something across its own restart (MqttQueue keeps the Home Assistant
    bridge) must be told when the restart is cancelled during the delay."""
    s = AbandoningService()
    try:
        s.start()
        assert _wait(lambda: s.state == RunState.Running)
        s.restart_with = 5.0
        assert _wait(lambda: len(s.times("stop")) == 1)
        s.stop()
        assert _wait(lambda: s.state == RunState.Stopped)
        assert s.abandoned == 1
    finally:
        s.shutdown()
        s.join(2.0)


def test_shutdown_during_the_restart_delay_also_cleans_up():
    s = AbandoningService()
    s.start()
    assert _wait(lambda: s.state == RunState.Running)
    s.restart_with = 5.0
    assert _wait(lambda: len(s.times("stop")) == 1)
    s.running = False
    s._event.set()
    s.join(3.0)
    assert s.abandoned == 1


def test_mqttqueue_abandon_stops_a_kept_home_assistant_bridge():
    from types import SimpleNamespace

    from web.service.mqtt import MqttQueue

    stopped = []
    fake = SimpleNamespace(_ha=SimpleNamespace(stop=lambda: stopped.append(1)))
    MqttQueue.worker_abandon(fake)
    assert stopped == [1]
    MqttQueue.worker_abandon(SimpleNamespace(_ha=None))  # nothing kept: nothing to do


class SlowStopService(AbandoningService):
    """worker_stop() takes a while, like MqttQueue disconnecting from the broker."""

    def __init__(self, *args, **kwargs):
        # The disconnect lasts until the test opens the gate (or 0.4 s, as before, if it never
        # does): a stop() can then be sent while it is still running, without a fixed sleep.
        self.disconnect_done = threading.Event()
        super().__init__(*args, **kwargs)

    def worker_stop(self):
        self._record("stop-begin")
        self.disconnect_done.wait(0.4)
        super().worker_stop()


def test_a_stop_during_the_restarts_disconnect_still_cleans_up():
    s = SlowStopService()
    try:
        s.start()
        assert _wait(lambda: s.state == RunState.Running)
        s.restart_with = 5.0
        assert _wait(lambda: len(s.times("stop-begin")) == 1)
        s.stop()  # arrives while the restart is still disconnecting (state Stopping)
        s.disconnect_done.set()
        assert _wait(lambda: s.state == RunState.Stopped and s.abandoned == 1)
        s.shutdown()
        s.join(2.0)
        assert s.abandoned == 1  # once only: the thread has ended, nothing can follow
    finally:
        s.shutdown()
        s.join(2.0)


def test_a_completed_restart_abandons_nothing():
    s = AbandoningService()
    try:
        s.start()
        assert _wait(lambda: s.state == RunState.Running)
        s.restart_with = 0.2
        assert _wait(lambda: len(s.times("start")) == 2)
        s.stop()
        assert _wait(lambda: s.state == RunState.Stopped)
        assert s.abandoned == 0  # worker_stop() ran for the real stop; nothing was pending
    finally:
        s.shutdown()
        s.join(2.0)


class SlowAbandonService(SlowStopService):
    def worker_abandon(self):
        time.sleep(0.3)
        super().worker_abandon()


def test_await_stopped_returns_only_after_the_cleanup():
    """replace_service() and restart_all() wait with await_stopped(); the cleanup of a cancelled
    restart must be finished by then."""
    s = SlowAbandonService()
    try:
        s.start()
        assert _wait(lambda: s.state == RunState.Running)
        s.restart_with = 5.0
        assert _wait(lambda: len(s.times("stop-begin")) == 1)
        s.stop()
        s.await_stopped(timeout=3.0)
        assert s.abandoned == 1
    finally:
        s.shutdown()
        s.join(2.0)


def test_the_stopped_signal_never_precedes_the_cleanup():
    """A stop() landing between the restart's worker_stop() and the next loop iteration must not
    let await_stopped() return before worker_abandon() (Cursor Bugbot on #31)."""
    s = AbandoningService()
    try:
        s.start()
        assert _wait(lambda: s.state == RunState.Running)
        abandoned_when_signalled = []
        real_set, real_clear = s._stopped_event.set, s._ready_event.clear

        def recording_set():
            abandoned_when_signalled.append(s.abandoned)
            real_set()

        def clear_then_stop():
            real_clear()
            if s._restart_pending and s.wanted and s.state == RunState.Stopping:  # in _attempt_stop
                s.stop()  # deterministically inside the window

        s._stopped_event.set = recording_set
        s._ready_event.clear = clear_then_stop
        s.restart_with = 5.0
        assert _wait(lambda: s.state == RunState.Stopped and s.abandoned == 1)
        assert s._stopped_event.is_set()
        assert abandoned_when_signalled and all(n == 1 for n in abandoned_when_signalled)
        assert s.await_stopped(timeout=1.0) and s.abandoned == 1
    finally:
        s.shutdown()
        s.join(2.0)
