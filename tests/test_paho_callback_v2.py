"""paho-mqtt callback API v2 (T-04.1-02): no deprecated v1 clients, v2 callback signatures."""

import logging
import warnings

import paho.mqtt.client as paho_mqtt
import pytest
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.reasoncodes import ReasonCode

from libflagship.mqttapi import AnkerMQTTBaseClient


def _connack(name):
    return ReasonCode(PacketTypes.CONNACK, name)


class FakeClient:
    def __init__(self):
        self.subscribed = []

    def subscribe(self, topic):
        self.subscribed.append(topic)


def _base_client():
    client = AnkerMQTTBaseClient.__new__(AnkerMQTTBaseClient)
    client._mqtt = FakeClient()
    client._printersn = "SN1"
    client._connected = False
    return client


# --- libflagship.mqttapi ------------------------------------------------------------------------


def test_login_creates_a_v2_client_without_deprecation_warning():
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        api = AnkerMQTTBaseClient.login("SN1", "user", "pass", key=b"\0" * 16)  # bundled CA; no connect
    assert api._mqtt._callback_api_version == paho_mqtt.CallbackAPIVersion.VERSION2


def test_on_connect_success_subscribes_and_marks_connected():
    api = _base_client()
    api._on_connect(None, None, paho_mqtt.ConnectFlags(session_present=False), _connack("Success"), None)
    assert api._connected is True
    assert api._mqtt.subscribed == [
        "/phone/maker/SN1/notice",
        "/phone/maker/SN1/command/reply",
        "/phone/maker/SN1/query/reply",
    ]


def test_on_connect_failure_raises_with_the_reason():
    api = _base_client()
    with pytest.raises(IOError, match="Not authorized"):
        api._on_connect(None, None, paho_mqtt.ConnectFlags(session_present=False), _connack("Not authorized"), None)
    assert api._connected is False


def test_on_disconnect_takes_the_v2_signature():
    api = _base_client()
    api._connected = True
    api._on_disconnect(
        None,
        None,
        paho_mqtt.DisconnectFlags(is_disconnect_packet_from_server=False),
        ReasonCode(PacketTypes.DISCONNECT, "Unspecified error"),
        None,
    )
    assert api._connected is False


def test_on_publish_accepts_the_v2_arguments():
    api = _base_client()
    api.on_publish(None, None, 7, ReasonCode(PacketTypes.PUBACK, "Success"), None)


# --- web.service.homeassistant ------------------------------------------------------------------


def test_homeassistant_client_is_v2(monkeypatch):
    from web.service import homeassistant as ha

    created = []

    class Recorder:
        def __init__(self, *args, **kwargs):
            created.append((args, kwargs))
            raise RuntimeError("stop after construction")

    monkeypatch.setattr(ha.paho_mqtt, "Client", Recorder)
    svc = ha.HomeAssistantService.__new__(ha.HomeAssistantService)
    import threading

    svc._lock = threading.RLock()
    svc._enabled = True
    svc._client = None
    svc._host, svc._port, svc._printer_sn = "broker", 1883, "SN1"
    with pytest.raises(RuntimeError, match="stop after construction"):
        svc.start()
    ((args, _kwargs),) = created
    assert args[0] is ha.paho_mqtt.CallbackAPIVersion.VERSION2


def test_homeassistant_refused_connect_logs_the_reason(caplog):
    from web.service.homeassistant import HomeAssistantService

    svc = HomeAssistantService.__new__(HomeAssistantService)
    with caplog.at_level(logging.ERROR):
        svc._on_connect(None, None, None, _connack("Bad user name or password"), None)
    assert "Bad user name or password" in caplog.text


def test_homeassistant_disconnect_takes_the_v2_signature(caplog):
    from web.service.homeassistant import HomeAssistantService

    svc = HomeAssistantService.__new__(HomeAssistantService)
    svc._connected = True
    with caplog.at_level(logging.WARNING):
        svc._on_disconnect(None, None, None, ReasonCode(PacketTypes.DISCONNECT, "Unspecified error"), None)
    assert svc._connected is False
    assert "Unspecified error" in caplog.text
