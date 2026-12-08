"""A new config (cloud login or manual) keeps every local preference section (review S5)."""

import json
from types import SimpleNamespace

from test_config_manual import _valid

import cli.config
from cli.config import AnkerConfigManager, merge_config_preferences
from cli.model import Account, Config, Printer


def _existing():
    cfg = _valid()
    cfg.upload_rate_mbps = 25
    cfg.timelapse["interval"] = 99
    cfg.home_assistant["mqtt_host"] = "broker.lan"
    sn = cfg.printers[0].sn  # per_printer is keyed by serial number
    cfg.filament_service["per_printer"] = {sn: {"all_metal_hotend": True}}
    cfg.camera["per_printer"] = {sn: {"source": "external"}}
    return cfg


def test_merge_keeps_every_preference_section():
    merged = merge_config_preferences(_existing(), _valid(name="New"))
    assert merged.printers[0].name == "New"
    assert merged.upload_rate_mbps == 25
    assert merged.timelapse["interval"] == 99
    assert merged.home_assistant["mqtt_host"] == "broker.lan"
    sn = merged.printers[0].sn
    assert merged.filament_service["per_printer"] == {sn: {"all_metal_hotend": True}}
    assert merged.camera["per_printer"] == {sn: {"source": "external"}}
    assert "swap_load_length_mm" in merged.filament_service  # defaults still filled in


def test_manual_save_over_an_outdated_config_does_not_crash(tmp_path):
    manager = AnkerConfigManager(SimpleNamespace(user_config_path=tmp_path), classes=(Config, Account, Printer))
    # An old schema Config.from_dict cannot load (Printer without required fields).
    manager.config_path("default").write_text(
        json.dumps(
            {
                "__type__": "Config",
                "account": {"__type__": "Account", "auth_token": "", "region": "us", "user_id": "u", "email": "e@x"},
                "printers": [{"__type__": "Printer", "sn": "OLD"}],
            }
        )
    )
    previous = cli.config.save_manual_config(manager, _valid(), overwrite=True)
    assert previous is not None and previous.exists()
    with manager.open() as cfg:
        assert cfg.printers[0].sn == _valid().printers[0].sn


# --- round-2 review -------------------------------------------------------------------------


def test_timelapse_defaults_have_per_printer():
    from cli.model import default_timelapse_config

    assert default_timelapse_config()["per_printer"] == {}


def test_merged_sections_are_deep_copies():
    existing = _existing()
    sn = existing.printers[0].sn
    existing.camera["per_printer"] = {sn: {"source": "external"}}
    merged = merge_config_preferences(existing, _valid())
    merged.camera["per_printer"][sn]["source"] = "changed"
    assert existing.camera["per_printer"][sn]["source"] == "external"


def test_values_of_the_wrong_type_fall_back_to_the_default():
    existing = _existing()
    existing.timelapse["output_dir"] = 123
    existing.timelapse["per_printer"] = "not a dict"
    existing.home_assistant["mqtt_port"] = "abc"
    existing.home_assistant["enabled"] = "yes"
    existing.filament_service["swap_load_length_mm"] = 99  # int where the default is a float: fine
    merged = merge_config_preferences(existing, _valid())
    defaults = _valid()
    assert merged.timelapse["output_dir"] == defaults.timelapse["output_dir"]
    assert merged.timelapse["per_printer"] == {}
    assert merged.home_assistant["mqtt_port"] == defaults.home_assistant["mqtt_port"]
    assert merged.home_assistant["enabled"] is defaults.home_assistant["enabled"]
    assert merged.filament_service["swap_load_length_mm"] == 99


def test_per_printer_entries_of_removed_printers_are_dropped():
    existing = _existing()
    new = _valid()
    sn = new.printers[0].sn
    for section in ("timelapse", "filament_service", "camera"):
        getattr(existing, section)["per_printer"] = {sn: {"kept": True}, "GONE0000PRINTER": {"kept": False}}
    merged = merge_config_preferences(existing, new)
    for section in ("timelapse", "filament_service", "camera"):
        assert getattr(merged, section)["per_printer"] == {sn: {"kept": True}}
