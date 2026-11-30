"""A new config (cloud login or manual) keeps every local preference section (review S5)."""

import json
from types import SimpleNamespace

import cli.config
from cli.config import AnkerConfigManager, merge_config_preferences
from cli.model import Account, Config, Printer

from test_config_manual import _valid


def _existing():
    cfg = _valid()
    cfg.upload_rate_mbps = 25
    cfg.timelapse["interval"] = 99
    cfg.home_assistant["mqtt_host"] = "broker.lan"
    cfg.filament_service["per_printer"] = {"0": {"all_metal_hotend": True}}
    cfg.camera["per_printer"] = {"0": {"source": "external"}}
    return cfg


def test_merge_keeps_every_preference_section():
    merged = merge_config_preferences(_existing(), _valid(name="New"))
    assert merged.printers[0].name == "New"
    assert merged.upload_rate_mbps == 25
    assert merged.timelapse["interval"] == 99
    assert merged.home_assistant["mqtt_host"] == "broker.lan"
    assert merged.filament_service["per_printer"] == {"0": {"all_metal_hotend": True}}
    assert merged.camera["per_printer"] == {"0": {"source": "external"}}
    assert "swap_load_length_mm" in merged.filament_service  # defaults still filled in


def test_manual_save_over_an_outdated_config_does_not_crash(tmp_path):
    manager = AnkerConfigManager(SimpleNamespace(user_config_path=tmp_path), classes=(Config, Account, Printer))
    # An old schema Config.from_dict cannot load (Printer without required fields).
    manager.config_path("default").write_text(json.dumps({
        "__type__": "Config",
        "account": {"__type__": "Account", "auth_token": "", "region": "us", "user_id": "u", "email": "e@x"},
        "printers": [{"__type__": "Printer", "sn": "OLD"}],
    }))
    previous = cli.config.save_manual_config(manager, _valid(), overwrite=True)
    assert previous is not None and previous.exists()
    with manager.open() as cfg:
        assert cfg.printers[0].sn == _valid().printers[0].sn
