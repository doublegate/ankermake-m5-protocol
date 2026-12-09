"""Each MQTT restart closed its paho client's sockets only at garbage collection (1.13.3).

paho-mqtt 2.x keeps a loopback socket pair per client for waking its loop and closes it only in
__del__. Our wrapper and the paho client reference each other through callbacks, so a dropped
client waits for the cyclic garbage collector, which an idle ankerctl rarely runs. On the
reference Pi with the printer off, the watchdog restarts the connection about every 6.5 minutes
and each restart left two sockets open: some 440 a day against a limit of 1024.
"""

import socket
from types import SimpleNamespace

import paho.mqtt.client as mqtt

from libflagship.mqttapi import AnkerMQTTBaseClient


def _client():
    return AnkerMQTTBaseClient(
        "SN1", mqtt.Client(mqtt.CallbackAPIVersion.VERSION2), b"0" * 16
    )


def test_close_releases_the_socket_pair_at_once():
    client = _client()
    r, w = socket.socketpair()
    client._mqtt._sockpairR, client._mqtt._sockpairW = (
        r,
        w,
    )  # as paho's loop() creates them
    client.close()
    assert r.fileno() == -1 and w.fileno() == -1


def test_close_is_safe_without_a_connection_and_twice():
    client = _client()
    client.close()
    client.close()


def test_worker_stop_closes_the_client():
    from web.service.mqtt import MqttQueue

    calls = []
    fake = SimpleNamespace(
        _timelapse=None,
        _ha=None,
        _watchdog_restart=False,
        wanted=False,
        _printer_talking=True,
        _ha_update=lambda **kw: None,
        client=SimpleNamespace(
            close=lambda: calls.append("close"),
            disconnect=lambda: calls.append("disconnect"),
        ),
    )
    MqttQueue.worker_stop(fake)
    assert calls == ["close"]
    assert not hasattr(fake, "client")


def test_repeated_reconnects_leave_no_descriptors_behind():
    import gc
    import os

    import pytest

    if not os.path.isdir("/proc/self/fd"):
        pytest.skip(
            "counts descriptors through /proc (Linux); the socket-pair test covers the rest"
        )

    def open_fds():
        return len(os.listdir("/proc/self/fd"))

    gc.disable()  # the leak showed only because the cyclic collector rarely ran
    try:
        before = open_fds()
        for _ in range(20):
            client = _client()
            client._mqtt.loop(timeout=0)  # paho creates its wake-up socket pair here
            pair = (client._mqtt._sockpairR, client._mqtt._sockpairW)
            assert None not in pair
            client.close()
            assert all(s.fileno() == -1 for s in pair)
            del client
        assert open_fds() - before <= 1
    finally:
        gc.enable()
