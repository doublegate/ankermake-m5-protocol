"""A clean shutdown closes the MQTT service's print history (T-07.1-01 follow-up).

The MQTT service owns PrintHistory (history.db). ServiceManager.atexit(), which the web server
calls on SIGTERM/SIGINT, must leave it closed: its write-ahead log checkpointed, no open handle.
"""

import threading

from web.lib.service import ServiceManager
from web.service.mqtt import MqttQueue


class FakeHistory:
    def __init__(self):
        self.closed = threading.Event()

    def close(self):
        self.closed.set()


class QuietMqtt(MqttQueue):
    """MqttQueue's lifecycle without a broker: worker_init() only creates the history."""

    def worker_init(self):
        self._history = FakeHistory()

    def worker_start(self):
        pass

    def worker_run(self, timeout):
        self.idle(timeout=timeout)

    def worker_stop(self):
        pass


def test_shutdown_closes_the_print_history():
    svc = QuietMqtt(0)
    manager = ServiceManager()
    manager.register("mqttqueue", svc)
    svc.start()
    assert svc.await_ready(timeout=5)
    history = svc.history

    manager.atexit(timeout=5)

    assert history.closed.is_set(), "atexit() returned with the print history still open"
    assert not svc.is_alive()


def test_a_restart_keeps_the_print_history_open():
    svc = QuietMqtt(0)
    manager = ServiceManager()
    manager.register("mqttqueue", svc)
    svc.start()
    assert svc.await_ready(timeout=5)
    history = svc.history
    try:
        svc.stop()
        svc.await_stopped(timeout=5)
        svc.start()
        assert svc.await_ready(timeout=5)
        assert not history.closed.is_set()
    finally:
        manager.atexit(timeout=5)
    assert history.closed.is_set()
