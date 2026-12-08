"""Behaviour of a configuration without an AnkerMake cloud account (T-03.3-03).

LAN features keep working; the cloud-only ones (config fetch/refresh, cloud login) say
"requires the AnkerMake cloud" instead of failing with a raw error.
"""

import contextlib
import json
import logging
from types import SimpleNamespace

import pytest
import requests
from test_config_backup import _config as _cloud_config
from test_config_manual import DUID, MQTT_KEY_HEX, P2P_KEY, SN, USER_ID
from test_security_validation import API_KEY, _install_security_state, _restore_security_state

import cli.config
import cli.model
import cli.mqtt
import web.config
from cli.config import AnkerConfigManager
from cli.model import Account, Config, Printer
from web import app
from web.service.video import VideoQueue


def _manual(user_id="", email=""):
    return cli.config.build_manual_config(
        sn=SN,
        mqtt_key=MQTT_KEY_HEX,
        p2p_duid=DUID,
        p2p_key=P2P_KEY,
        ip_addr="192.168.1.50",
        user_id=user_id,
        email=email,
    )


def _manager(tmp_path, cfg):
    manager = AnkerConfigManager(SimpleNamespace(user_config_path=tmp_path), classes=(Config, Account, Printer))
    manager.save("default", cfg)
    return manager


def test_has_cloud_account():
    assert cli.model.has_cloud_account(_cloud_config()) is True
    assert cli.model.has_cloud_account(_manual(USER_ID, "me@example.com")) is False
    assert cli.model.has_cloud_account(None) is False


def test_config_refresh_without_cloud_account_says_so_and_calls_nothing(tmp_path, monkeypatch):
    manager = _manager(tmp_path, _manual())
    monkeypatch.setattr(cli.config, "load_config_from_api", lambda *a, **k: pytest.fail("cloud call"))
    with pytest.raises(cli.config.CloudRequiredError, match="requires the AnkerMake cloud"):
        cli.config.attempt_config_upgrade(manager, "default", False)


def test_config_show_marks_the_missing_cloud_account():
    text = web.config.config_show(_manual())
    assert "no cloud account" in text
    assert "(not set)" in text  # user_id
    assert SN in text


@pytest.mark.parametrize("call", ["login", "import"])
def test_unreachable_cloud_is_reported_as_such(monkeypatch, call):
    def offline(*args, **kwargs):
        raise requests.exceptions.ConnectionError("Failed to resolve host")

    monkeypatch.setattr(cli.config, "fetch_config_by_login", offline)
    monkeypatch.setattr(cli.config, "import_config_from_server", offline)
    with pytest.raises(web.config.ConfigImportError, match="requires the AnkerMake cloud"):
        if call == "login":
            web.config.config_login("me@example.com", "pw", "DE", "", "", object())
        else:
            blob = json.dumps({"data": {"auth_token": "t", "ab_code": "DE"}}).encode()
            web.config.config_import(SimpleNamespace(stream=__import__("io").BytesIO(blob)), object())


def test_mqtt_open_explains_missing_broker_credentials(caplog):
    cfg = _manual()
    opened = []

    class FakeClient:
        @classmethod
        def login(cls, *args, **kwargs):
            opened.append(args)
            return cls()

        def connect(self, server):
            pass

    @contextlib.contextmanager
    def open_cfg():
        yield cfg

    import unittest.mock

    with unittest.mock.patch.object(cli.mqtt, "AnkerMQTTBaseClient", FakeClient), caplog.at_level(logging.WARNING):
        cli.mqtt.mqtt_open(SimpleNamespace(open=open_cfg), 0, insecure=False)
    assert opened
    assert "user ID and email" in caplog.text
    assert MQTT_KEY_HEX not in caplog.text


def test_live_video_without_user_id_says_what_is_missing(tmp_path, caplog):
    old = app.config.get("config")
    app.config["config"] = _manager(tmp_path, _manual())
    queue = VideoQueue.__new__(VideoQueue)
    queue._service_printer_index = lambda: 0
    try:
        with caplog.at_level(logging.WARNING):
            assert queue._live_auth_data() is None
    finally:
        app.config["config"] = old
    assert "user ID" in caplog.text
    assert P2P_KEY not in caplog.text


def test_setup_tab_shows_cloud_required_state_for_manual_config(tmp_path):
    state = _install_security_state(tmp_path)
    app.config["config"] = _manager(tmp_path, _manual())
    try:
        client = app.test_client()
        client.get(f"/?apikey={API_KEY}")
        html = client.get("/").get_data(as_text=True)
    finally:
        _restore_security_state(*state)
    assert 'id="cloud-required-notice"' in html
    assert "requires the AnkerMake cloud" in html
    assert MQTT_KEY_HEX not in html and P2P_KEY not in html


def test_setup_tab_has_no_cloud_notice_with_a_cloud_account(tmp_path):
    state = _install_security_state(tmp_path)
    app.config["config"] = _manager(tmp_path, _cloud_config())
    try:
        client = app.test_client()
        client.get(f"/?apikey={API_KEY}")
        html = client.get("/").get_data(as_text=True)
    finally:
        _restore_security_state(*state)
    assert 'id="cloud-required-notice"' not in html


def test_cli_config_show_marks_the_missing_cloud_account(tmp_path, monkeypatch):
    from click.testing import CliRunner

    import ankerctl

    manager = _manager(tmp_path, _manual())
    monkeypatch.setattr("ankerctl.cli.config.configmgr", lambda: manager)
    monkeypatch.setattr("ankerctl.cli.logfmt.setup_logging", lambda level, log_dir=None: None)
    result = CliRunner().invoke(ankerctl.main, ["config", "show"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    assert "no cloud account" in result.output
    assert "(not set)" in result.output
    assert MQTT_KEY_HEX not in result.output and P2P_KEY not in result.output
