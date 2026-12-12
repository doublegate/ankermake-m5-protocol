"""The home page's template context for each kind of configuration (pinned for T-07.6-02).

app_root builds about thirty template values from the configuration; this records the ones
that depend on it, for no config, a config without printers, an account-less config and an
out-of-range printer index, so moving that work out of the view cannot change the page.
"""

import pytest
from flask import template_rendered
from test_security_validation import (
    FakeConfigManager,
    _base_config,
    _install_security_state,
    _restore_security_state,
)

import web.config
from cli.model import Config
from web import app

KEYS = (
    "anker_config",
    "config_existing_email",
    "cloud_account",
    "account_user_id_missing",
    "current_country",
    "upload_rate_mbps",
    "upload_rate_config",
    "upload_rate_source",
    "printers",
    "active_printer_index",
    "configure",
    "video_supported",
    "nozzle_max_temp",
)


def _empty():
    # what AnkerConfigManager.open() yields before any login or import
    return Config(account=None, printers=[])


def _no_printers():
    cfg = _base_config()
    cfg.printers = []
    return cfg


def _no_account():
    cfg = _base_config()
    cfg.account = None
    return cfg


def _out_of_range():
    cfg = _base_config()
    cfg.active_printer_index = 5
    return cfg


@pytest.mark.parametrize(
    "make_cfg, printer_index",
    [(_empty, 0), (_no_printers, 0), (_no_account, 0), (_base_config, 0), (_out_of_range, 3)],
    ids=["empty", "no-printers", "no-account", "one-printer", "index-out-of-range"],
)
def test_the_home_page_context_follows_the_config(tmp_path, monkeypatch, make_cfg, printer_index):
    monkeypatch.delenv("UPLOAD_RATE_MBPS", raising=False)
    state = _install_security_state(tmp_path)
    app.config["api_key"] = None
    cfg = make_cfg()
    app.config["config"] = FakeConfigManager(cfg)
    app.config["printer_index"] = printer_index
    seen = []

    def record(sender, template, context, **extra):
        seen.append((template.name, context))

    template_rendered.connect(record, app)
    try:
        resp = app.test_client().get("/")
    finally:
        template_rendered.disconnect(record, app)
        _restore_security_state(*state)
    assert resp.status_code == 200
    ((_name, context),) = [item for item in seen if item[0] == "index.html"]
    got = {key: context[key] for key in KEYS}
    got["printer_sn"] = context["printer"].sn if context["printer"] is not None else None
    if cfg and cfg.printers and got["anker_config"] == str(web.config.config_show(cfg)):
        got["anker_config"] = "<config_show>"
    assert got == EXPECTED[make_cfg.__name__]


# Recorded from app_root before T-07.6-02 moved its config handling into _root_config.
EXPECTED: dict = {
    "_empty": {
        "anker_config": "No printers found, please load your login config...",
        "config_existing_email": "",
        "cloud_account": None,
        "account_user_id_missing": False,
        "current_country": "",
        "upload_rate_mbps": None,
        "upload_rate_config": None,
        "upload_rate_source": None,
        "printers": [],
        "active_printer_index": 0,
        "configure": False,
        "video_supported": False,
        "nozzle_max_temp": 260,
        "printer_sn": None,
    },
    "_no_printers": {
        "anker_config": "No printers are configured for this account. Import from eufyMake Studio "
        "or log in again from Setup.",
        "config_existing_email": "user@example.com",
        "cloud_account": True,
        "account_user_id_missing": False,
        "current_country": "",
        "upload_rate_mbps": 10,
        "upload_rate_config": 10,
        "upload_rate_source": "config",
        "printers": [],
        "active_printer_index": 0,
        "configure": False,
        "video_supported": False,
        "nozzle_max_temp": 260,
        "printer_sn": None,
    },
    "_no_account": {
        "anker_config": "No printers found, please load your login config...",
        "config_existing_email": "",
        "cloud_account": None,
        "account_user_id_missing": False,
        "current_country": "",
        "upload_rate_mbps": None,
        "upload_rate_config": None,
        "upload_rate_source": None,
        "printers": [],
        "active_printer_index": 0,
        "configure": False,
        "video_supported": False,
        "nozzle_max_temp": 260,
        "printer_sn": None,
    },
    "_base_config": {
        "anker_config": "<config_show>",
        "config_existing_email": "user@example.com",
        "cloud_account": True,
        "account_user_id_missing": False,
        "current_country": "",
        "upload_rate_mbps": 10,
        "upload_rate_config": 10,
        "upload_rate_source": "config",
        "printers": [{"index": 0, "name": "Printer", "sn": "SN1", "model": "V8111", "supported": True}],
        "active_printer_index": 0,
        "configure": True,
        "video_supported": True,
        "nozzle_max_temp": 260,
        "printer_sn": "SN1",
    },
    "_out_of_range": {
        "anker_config": "<config_show>",
        "config_existing_email": "user@example.com",
        "cloud_account": True,
        "account_user_id_missing": False,
        "current_country": "",
        "upload_rate_mbps": 10,
        "upload_rate_config": 10,
        "upload_rate_source": "config",
        "printers": [{"index": 0, "name": "Printer", "sn": "SN1", "model": "V8111", "supported": True}],
        "active_printer_index": 0,
        "configure": True,
        "video_supported": True,
        "nozzle_max_temp": 260,
        "printer_sn": "SN1",
    },
}
