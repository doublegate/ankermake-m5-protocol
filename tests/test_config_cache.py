"""Config cache (T-05.2-01): one parse per change of default.json, independent copies for every
caller, and no throwaway default Config when the file exists."""

import json
import os
from datetime import datetime
from types import SimpleNamespace

import pytest

import cli.config
from cli.model import Account, Config, Printer


def _printer(name="M5"):
    now = datetime.now()
    return Printer(
        id="p1",
        sn="AK7ZPU0C00000000",
        name=name,
        model="V8111",
        create_time=now,
        update_time=now,
        wifi_mac="00:00:5e:00:53:01",
        ip_addr="192.0.2.20",
        mqtt_key=b"k" * 16,
        api_hosts="api.example",
        p2p_hosts="p2p.example",
        p2p_duid="EUPRAKM-000000-AAAAA",
        p2p_key="key",
    )


@pytest.fixture
def manager(tmp_path):
    m = cli.config.AnkerConfigManager(SimpleNamespace(user_config_path=tmp_path), classes=(Config, Account, Printer))
    m.save("default", Config(account=None, printers=[_printer()]))
    return m


@pytest.fixture
def parses(monkeypatch):
    calls = []
    real = cli.config.json.load

    def counting_load(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(cli.config.json, "load", counting_load)
    return calls


def test_an_unchanged_file_is_parsed_once(manager, parses):
    for _ in range(5):
        with manager.open() as cfg:
            assert cfg.printers[0].name == "M5"
    assert len(parses) == 1


def test_every_caller_gets_its_own_copy(manager):
    with manager.open() as cfg:
        cfg.printers[0].name = "changed in memory only"
        cfg.printers.append(_printer("extra"))
    with manager.open() as cfg:
        assert [p.name for p in cfg.printers] == ["M5"]


def test_save_is_seen_by_the_next_load(manager, parses):
    with manager.modify() as cfg:
        cfg.printers[0].name = "Renamed"
    with manager.open() as cfg:
        assert cfg.printers[0].name == "Renamed"


def test_a_write_by_another_process_is_picked_up(manager, parses):
    with manager.open():
        pass
    path = manager.config_path("default")
    data = json.loads(path.read_text())
    data["printers"][0]["name"] = "Edited elsewhere"
    tmp = path.with_name("other-process.tmp")
    tmp.write_text(json.dumps(data))
    os.replace(tmp, path)  # how ankerctl's CLI and editors save
    with manager.open() as cfg:
        assert cfg.printers[0].name == "Edited elsewhere"
    assert len(parses) == 2


def test_an_in_place_rewrite_is_picked_up(manager):
    with manager.open():
        pass
    path = manager.config_path("default")
    data = json.loads(path.read_text())
    data["printers"][0]["name"] = "Rewritten in place, longer name"
    path.write_text(json.dumps(data))  # same inode, new size and mtime
    with manager.open() as cfg:
        assert cfg.printers[0].name == "Rewritten in place, longer name"


def test_a_removed_file_gives_the_default(manager):
    with manager.open():
        pass
    manager.config_path("default").unlink()
    with manager.open() as cfg:
        assert cfg.printers == []


def test_no_default_config_is_built_when_the_file_exists(manager, monkeypatch):
    def no_default(*args, **kwargs):
        raise AssertionError("built a throwaway default Config")

    with manager.open():
        pass
    monkeypatch.setattr(cli.config, "Config", no_default)
    with manager.open() as cfg:
        assert cfg.printers[0].name == "M5"


def test_a_corrupt_file_is_still_moved_aside(manager):
    with manager.open():
        pass
    path = manager.config_path("default")
    path.write_text("{ not json")
    with manager.open() as cfg:
        assert cfg.printers == []
    assert not path.exists()
    assert list(path.parent.glob("default.json.corrupt-*"))


def test_other_names_are_cached_separately(manager):
    manager.set_api_key("first-key-0123456789")
    assert manager.get_api_key() == "first-key-0123456789"
    manager.set_api_key("second-key-0123456789")
    assert manager.get_api_key() == "second-key-0123456789"
    manager.remove_api_key()
    assert manager.get_api_key() is None
