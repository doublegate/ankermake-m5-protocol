"""HomeAssistantService.reload_config(): which action each change takes (pinned for T-07.6-02).

reload_config() decides between nothing, start, stop and restart from the running state and
what changed. Each case here records the action and the settings it leaves behind.
"""

from types import SimpleNamespace

import pytest
from test_homeassistant_service import FakeConfigManager, FakeMQTTClient

from web.service.homeassistant import HomeAssistantService

BASE = {
    "enabled": True,
    "mqtt_host": "mqtt.example",
    "mqtt_port": 1884,
    "mqtt_username": "ha-user",
    "mqtt_password": "ha-pass",
    "discovery_prefix": "ha",
}


def _cfg(**changes):
    return SimpleNamespace(home_assistant={**BASE, **changes})


@pytest.fixture
def service(monkeypatch):
    for name in ("HA_MQTT_TLS", "HA_MQTT_CA_CERT", "HA_MQTT_TOPIC_PREFIX", "HA_BASE_URL", "HA_TOKEN"):
        monkeypatch.delenv(name, raising=False)

    def make(*, running, enabled=True):
        svc = HomeAssistantService(FakeConfigManager(_cfg(enabled=False)), printer_sn="SN1", printer_name="P")
        svc.calls = []
        monkeypatch.setattr(svc, "stop", lambda: svc.calls.append("stop"))
        monkeypatch.setattr(svc, "start", lambda: svc.calls.append("start"))
        svc.reload_config(_cfg(enabled=enabled))
        svc.calls.clear()
        svc._client = FakeMQTTClient() if running else None
        return svc

    return make


@pytest.mark.parametrize(
    "running, was_enabled, changes, calls",
    [
        (True, True, {}, []),
        (True, True, {"mqtt_host": "other"}, ["stop", "start"]),
        (True, True, {"mqtt_port": "1885"}, ["stop", "start"]),
        (True, True, {"mqtt_username": "u2"}, ["stop", "start"]),
        (True, True, {"mqtt_password": "p2"}, ["stop", "start"]),
        (True, True, {"discovery_prefix": "hass"}, ["stop", "start"]),
        (True, True, {"mqtt_tls": True}, ["stop", "start"]),
        (True, True, {"mqtt_ca_cert": "/ca.pem"}, ["stop", "start"]),
        (True, True, {"enabled": False}, ["stop"]),
        (True, True, {"enabled": False, "mqtt_host": "other"}, ["stop"]),
        (True, True, {"enabled": False, "mqtt_tls": True}, ["stop"]),
        (True, False, {}, []),
        (True, False, {"mqtt_host": "other"}, ["stop", "start"]),
        (False, True, {}, ["start"]),
        (False, True, {"mqtt_host": "other"}, ["start"]),
        (False, False, {"enabled": False}, []),
        (False, True, {"enabled": False}, []),
    ],
)
def test_reload_action(service, running, was_enabled, changes, calls):
    svc = service(running=running, enabled=was_enabled)
    svc.reload_config(_cfg(**changes))
    assert svc.calls == calls
    assert svc._enabled is changes.get("enabled", True)


def test_a_restart_needs_the_service_enabled(service):
    svc = service(running=True, enabled=False)
    svc.reload_config(_cfg(enabled=False, mqtt_host="other"))
    assert svc.calls == []
    assert svc._host == "other"


def test_settings_are_taken_over(service, monkeypatch):
    monkeypatch.setenv("HA_MQTT_TOPIC_PREFIX", "custom")
    svc = service(running=False)
    svc.reload_config(_cfg(mqtt_port="2000", ha_base_url="http://ha.example:8123/", mqtt_tls="yes"))
    assert (svc._port, svc._topic_prefix, svc._ha_base_url, svc._mqtt_tls) == (
        2000,
        "custom",
        "http://ha.example:8123",
        True,
    )


@pytest.mark.parametrize("config", [None, SimpleNamespace(home_assistant=None), SimpleNamespace(home_assistant={})])
def test_a_config_without_home_assistant_changes_nothing(service, config):
    svc = service(running=True)
    before = (svc._host, svc._enabled)
    svc.reload_config(FakeConfigManager(config) if config is not None else FakeConfigManager(None))
    assert svc.calls == []
    assert (svc._host, svc._enabled) == before


def test_without_an_argument_the_stored_config_manager_is_read(service):
    svc = service(running=False)
    svc._config_manager = FakeConfigManager(_cfg(mqtt_host="stored"))
    svc.reload_config()
    assert (svc._host, svc.calls) == ("stored", ["start"])
