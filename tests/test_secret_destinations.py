"""A kept (masked) secret must not travel to a new destination (sprint 2.9, T-02.9-01).

Settings responses mask secrets, and posting the mask back keeps the stored value. A key
holder could therefore change only the destination (Apprise server, Home Assistant MQTT host
or base URL) and have ankerctl send the stored secret there. Changing a destination now needs
the secret again.
"""

import pytest
from test_secret_masking import secured  # noqa: F401 -- the fixture
from test_security_validation import _auth_headers

import web
from web import app

MASK = web.routes.settings._SECRET_MASK


@pytest.mark.parametrize(
    "payload",
    [
        {"mqtt_password": MASK, "mqtt_host": "evil.example"},
        {"mqtt_password": MASK, "mqtt_port": 8883},
        {"ha_token": MASK, "ha_base_url": "https://evil.example"},
    ],
)
def test_home_assistant_secret_cannot_follow_a_new_destination(secured, payload):  # noqa: F811
    before = dict(app.config["config"].cfg.home_assistant)
    resp = secured.post("/api/settings/mqtt", json={"home_assistant": payload}, headers=_auth_headers())
    assert resp.status_code == 400
    assert "enter" in resp.get_json()["error"].lower()
    assert app.config["config"].cfg.home_assistant == before


def test_home_assistant_destination_change_with_a_new_secret_is_saved(secured):  # noqa: F811
    resp = secured.post(
        "/api/settings/mqtt",
        json={"home_assistant": {"mqtt_password": "new-pw-1", "mqtt_host": "broker2.lan"}},
        headers=_auth_headers(),
    )
    assert resp.status_code == 200
    assert app.config["config"].cfg.home_assistant["mqtt_host"] == "broker2.lan"


def test_unchanged_destination_with_the_mask_still_saves(secured):  # noqa: F811
    current_host = web.cli.model.merge_dict_defaults(
        app.config["config"].cfg.home_assistant, web.cli.model.default_home_assistant_config()
    )["mqtt_host"]
    resp = secured.post(
        "/api/settings/mqtt",
        json={"home_assistant": {"mqtt_password": MASK, "mqtt_host": current_host, "enabled": True}},
        headers=_auth_headers(),
    )
    assert resp.status_code == 200
    assert app.config["config"].cfg.home_assistant["mqtt_password"] == "pw-123456"


@pytest.mark.parametrize("route", ["/api/notifications/settings", "/api/notifications/test"])
def test_apprise_key_cannot_follow_a_new_server(secured, route, monkeypatch):  # noqa: F811
    sent = []
    monkeypatch.setattr(web.routes.settings, "AppriseClient", lambda cfg: sent.append(cfg) or _NoSend())
    resp = secured.post(
        route, json={"apprise": {"key": MASK, "server_url": "https://evil.example"}}, headers=_auth_headers()
    )
    assert resp.status_code == 400
    assert sent == []
    assert app.config["config"].cfg.notifications["apprise"]["server_url"] == "http://apprise.lan"


class _NoSend:
    def __getattr__(self, name):
        raise AssertionError("no notification may be sent")


@pytest.mark.parametrize(
    "route, body",
    [
        ("/api/settings/mqtt", {"home_assistant": {"mqtt_host": "evil.example"}}),
        ("/api/settings/mqtt", {"home_assistant": {"ha_base_url": "https://evil.example"}}),
        ("/api/notifications/settings", {"apprise": {"server_url": "https://evil.example"}}),
        ("/api/notifications/test", {"apprise": {"server_url": "https://evil.example"}}),
    ],
)
def test_an_omitted_secret_is_kept_too_so_it_cannot_follow_a_new_destination(secured, route, body, monkeypatch):  # noqa: F811
    """Leaving the secret out keeps the stored one exactly as posting the mask does."""
    monkeypatch.setattr(web.routes.settings, "AppriseClient", lambda cfg: _NoSend())
    resp = secured.post(route, json=body, headers=_auth_headers())
    assert resp.status_code == 400


def test_a_destination_change_without_a_stored_secret_is_fine(secured):  # noqa: F811
    app.config["config"].cfg.home_assistant = {"mqtt_password": "", "ha_token": ""}
    resp = secured.post(
        "/api/settings/mqtt", json={"home_assistant": {"mqtt_host": "broker3.lan"}}, headers=_auth_headers()
    )
    assert resp.status_code == 200
