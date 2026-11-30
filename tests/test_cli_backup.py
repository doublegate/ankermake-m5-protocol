"""`ankerctl config export` / `config import --input` (T-03.2-01, T-03.2-02)."""

import stat
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

import ankerctl
import cli.backup as backup
from cli.config import AnkerConfigManager
from cli.model import Account, Config, Printer

from test_config_backup import MQTT_KEY, P2P_KEY, PASSPHRASE, _config


@pytest.fixture
def env(tmp_path, monkeypatch):
    root = tmp_path / "cfg"
    root.mkdir()
    manager = AnkerConfigManager(SimpleNamespace(user_config_path=root), classes=(Config, Account, Printer))
    manager.save("default", _config())
    upgrades = []
    monkeypatch.setattr("ankerctl.cli.config.configmgr", lambda: manager)
    monkeypatch.setattr("ankerctl.cli.logfmt.setup_logging", lambda level, log_dir=None: None)
    monkeypatch.setattr("ankerctl.Environment.upgrade_config_if_needed", lambda self: upgrades.append(1))
    monkeypatch.delenv(backup.PASSPHRASE_ENVVAR, raising=False)
    return SimpleNamespace(root=root, manager=manager, upgrades=upgrades, tmp=tmp_path)


def _run(args, **kwargs):
    return CliRunner().invoke(ankerctl.main, args, catch_exceptions=False, **kwargs)


def _no_secrets(text):
    return MQTT_KEY.hex() not in text and P2P_KEY not in text and PASSPHRASE not in text


def test_export_plain_writes_private_archive_without_cloud_refresh(env):
    out = env.tmp / "b.zip"
    result = _run(["config", "export", "--output", str(out)])
    assert result.exit_code == 0, result.output
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    assert not backup.is_encrypted(out.read_bytes())
    assert env.upgrades == []
    assert _no_secrets(result.output)


def test_export_encrypted_prompts_twice_for_the_passphrase(env):
    out = env.tmp / "b.ankerctl"
    result = _run(["config", "export", "--output", str(out), "--encrypt"], input=f"{PASSPHRASE}\n{PASSPHRASE}\n")
    assert result.exit_code == 0, result.output
    assert backup.is_encrypted(out.read_bytes())
    assert _no_secrets(result.output)


def test_export_passphrase_from_environment(env, monkeypatch):
    monkeypatch.setenv(backup.PASSPHRASE_ENVVAR, PASSPHRASE)
    out = env.tmp / "b.ankerctl"
    assert _run(["config", "export", "--output", str(out), "--encrypt"]).exit_code == 0
    assert backup.decrypt(out.read_bytes(), PASSPHRASE)


def test_export_refuses_to_overwrite(env):
    out = env.tmp / "b.zip"
    out.write_bytes(b"keep me")
    result = _run(["config", "export", "--output", str(out)])
    assert result.exit_code != 0
    assert out.read_bytes() == b"keep me"
