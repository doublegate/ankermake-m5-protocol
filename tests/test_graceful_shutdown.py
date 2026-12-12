"""Graceful shutdown (T-07.1-01, audit OPS-03).

`systemctl stop` sends SIGTERM. Before v1.17.0 ankerctl had no handler for it, so the process died
without running `ServiceManager.atexit()`: no PPPP close, no MQTT disconnect, no Home Assistant
"offline". The shutdown also had no deadline: one service that never stopped held the process
until systemd's SIGKILL.
"""

import atexit
import logging
import threading
import time

import pytest

from web.lib import service as service_mod
from web.lib.service import RunState, Service, ServiceManager


@pytest.fixture(autouse=True)
def _no_exit_registration(monkeypatch):
    # Managers built here must not run again at interpreter exit.
    monkeypatch.setattr(service_mod.atexit, "register", lambda fn: None)


class _StopRecorder(Service):
    def __init__(self, block_stop: threading.Event | None = None):
        self.stops = 0
        self.block_stop = block_stop
        super().__init__()

    def worker_stop(self) -> None:
        self.stops += 1
        if self.block_stop is not None:
            self.block_stop.wait()


def _started(svc: Service) -> Service:
    svc.start()
    svc.await_ready(timeout=5)
    return svc


def _run_bounded(fn, limit: float) -> bool:
    """Run fn in a thread; True when it returned (without raising) within ``limit`` seconds."""
    errors: list[BaseException] = []

    def target():
        try:
            fn()
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(limit)
    if errors:
        raise errors[0]
    return not thread.is_alive()


def test_atexit_stops_every_running_service():
    manager = ServiceManager()
    first = _started(_StopRecorder())
    second = _started(_StopRecorder())
    manager.register("mqttqueue", first)
    manager.register("pppp", second)

    manager.atexit()

    assert first.stops == 1 and second.stops == 1
    assert first.state == RunState.Stopped and second.state == RunState.Stopped
    assert not first.is_alive() and not second.is_alive()


def test_atexit_is_bounded_by_its_timeout(caplog):
    """A service stuck in worker_stop() must not hold the process until SIGKILL."""
    release = threading.Event()
    manager = ServiceManager()
    stuck = _started(_StopRecorder(block_stop=release))
    healthy = _started(_StopRecorder())
    manager.register("stuck", stuck)
    manager.register("healthy", healthy)

    try:
        with caplog.at_level(logging.WARNING, logger=service_mod.__name__):
            started = time.monotonic()
            assert _run_bounded(lambda: manager.atexit(timeout=0.5), limit=5)
            elapsed = time.monotonic() - started
        assert elapsed < 3
        assert healthy.state == RunState.Stopped
        assert "stuck" in caplog.text
    finally:
        release.set()


def test_atexit_runs_once():
    """A signal-driven shutdown and the later interpreter-exit hook must not stop twice."""
    manager = ServiceManager()
    svc = _started(_StopRecorder())
    manager.register("pppp", svc)

    manager.atexit()
    manager.atexit()

    assert svc.stops == 1
    assert manager.shutting_down


def test_second_caller_waits_for_the_first_shutdown():
    release = threading.Event()
    manager = ServiceManager()
    svc = _started(_StopRecorder(block_stop=release))
    manager.register("pppp", svc)

    first = threading.Thread(target=manager.atexit, kwargs={"timeout": 5}, daemon=True)
    first.start()
    time.sleep(0.2)
    second_done = threading.Event()
    second = threading.Thread(target=lambda: (manager.atexit(timeout=5), second_done.set()), daemon=True)
    second.start()
    time.sleep(0.2)
    assert not second_done.is_set(), "the second call returned while the first was still stopping"
    release.set()
    first.join(5)
    second.join(5)
    assert second_done.is_set()
    assert svc.stops == 1


def test_service_shutdown_accepts_a_deadline():
    release = threading.Event()
    svc = _started(_StopRecorder(block_stop=release))
    try:
        assert _run_bounded(lambda: svc.shutdown(timeout=0.3), limit=3)
    finally:
        release.set()
        svc.join(5)


def test_manager_registers_its_exit_hook(monkeypatch):
    registered = []
    monkeypatch.setattr(service_mod.atexit, "register", registered.append)
    manager = ServiceManager()
    assert registered == [manager.atexit]
    atexit.unregister(manager.atexit)
