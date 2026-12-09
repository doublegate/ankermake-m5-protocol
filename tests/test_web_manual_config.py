"""Setup tab "Offline / manual" configuration (T-03.3-02)."""

import logging
from types import SimpleNamespace

import pytest
from test_config_manual import DUID, MQTT_KEY_HEX, P2P_KEY, SN, USER_ID
from test_security_validation import API_KEY, _install_security_state, _restore_security_state

from cli.config import AnkerConfigManager
from cli.model import Account, Config, Printer
from web import app

MANUAL = "/api/ankerctl/config/manual"
FORM = {
    "manual_sn": SN,
    "manual_mqtt_key": MQTT_KEY_HEX,
    "manual_p2p_duid": DUID,
    "manual_p2p_key": P2P_KEY,
    "manual_ip_addr": "192.168.1.50",
    "manual_user_id": USER_ID,
    "manual_email": "me@example.com",
    "manual_region": "eu",
    "manual_model": "M5",
    "manual_name": "",
}


@pytest.fixture
def web(tmp_path):
    state = _install_security_state(tmp_path)
    root = tmp_path / "cfg"
    root.mkdir()
    manager = AnkerConfigManager(SimpleNamespace(user_config_path=root), classes=(Config, Account, Printer))
    app.config["config"] = manager
    try:
        yield SimpleNamespace(manager=manager, root=root, client=app.test_client())
    finally:
        _restore_security_state(*state)


def _post(web, **overrides):
    return web.client.post(MANUAL, data={**FORM, **overrides}, headers={"X-Api-Key": API_KEY})


def _secret_free(body):
    return all(s.encode() not in body for s in (MQTT_KEY_HEX, P2P_KEY, USER_ID))


def test_manual_requires_authentication(web):
    assert web.client.post(MANUAL, data=FORM).status_code == 401


def test_manual_saves_config_and_returns_reload(web, caplog):
    with caplog.at_level(logging.DEBUG):
        resp = _post(web)
    assert resp.status_code == 200, resp.get_json()
    assert "/api/ankerctl/server/reload" in resp.get_json()["redirect"]
    assert _secret_free(resp.data) and _secret_free(caplog.text.encode())
    with web.manager.open() as cfg:
        assert cfg.printers[0].sn == SN
        assert cfg.account.auth_token == ""


def test_manual_invalid_field_names_it_without_echoing(web):
    resp = _post(web, manual_mqtt_key="zz" * 32)
    assert resp.status_code == 400
    body = resp.get_json()
    assert body["field"] == "mqtt_key"
    assert "zz" * 32 not in body["error"]
    assert not web.manager.config_path("default").exists()


def test_manual_confirms_before_replacing(web):
    assert _post(web).status_code == 200
    resp = _post(web, manual_name="Other")
    assert resp.status_code == 409 and resp.get_json()["confirm_required"] is True
    assert _post(web, manual_name="Other", confirm_overwrite="1").status_code == 200
    with web.manager.open() as cfg:
        assert cfg.printers[0].name == "Other"
    assert len(list((web.root / "backups").iterdir())) == 1


def test_setup_tab_has_offline_manual_form(web):
    web.client.get(f"/?apikey={API_KEY}")
    html = web.client.get("/").get_data(as_text=True)
    assert 'id="config-manual-form"' in html
    assert "Offline / manual" in html
