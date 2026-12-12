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


class FakeTimelapse:
    def __init__(self):
        self.stopped = 0

    def handle_mqtt_service_stopped(self):
        self.stopped += 1

    def shutdown(self):
        pass


class FakeClient:
    def close(self):
        pass


class QuietMqtt(MqttQueue):
    """MqttQueue without a broker: worker_init() and worker_start() only create stand-ins for the
    history, the timelapse service and the MQTT client. worker_stop() is the real one, so a
    restart runs the production stop hook."""

    def worker_init(self):
        self._history = FakeHistory()
        self._timelapse = FakeTimelapse()
        self._ha = None

    def worker_start(self):
        self.client = FakeClient()

    def worker_run(self, timeout):
        self.idle(timeout=timeout)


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
        assert svc._timelapse.stopped == 1, "the real worker_stop() did not run"
        assert not history.closed.is_set()
    finally:
        manager.atexit(timeout=5)
    assert history.closed.is_set()
