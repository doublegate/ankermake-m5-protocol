"""`ankerctl config manual`: configuration without any cloud call (T-03.3-01).

The idea and the first implementation come from bigminer's fork (commit 3546ef9); this is a
reimplementation with per-field validation and confirmation before replacing a config.
"""

import logging
import stat
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

import ankerctl
import cli.config
from cli.config import AnkerConfigManager, ManualConfigError, build_manual_config
from cli.model import Account, Config, Printer

SN = "AK7ZRM2A12345678"
MQTT_KEY_HEX = "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff"
DUID = "EUPRAKM-012345-ABCDE"
P2P_KEY = "Zx9Qw3Er5Ty7Ui"
USER_ID = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"


def _valid(**overrides):
    fields = dict(
        sn=SN,
        mqtt_key=MQTT_KEY_HEX,
        p2p_duid=DUID,
        p2p_key=P2P_KEY,
        ip_addr="192.168.1.50",
        user_id=USER_ID,
        email="me@example.com",
        region="eu",
        name="",
        model="M5C",
    )
    fields.update(overrides)
    return build_manual_config(**fields)


def test_builds_a_complete_config_without_network(monkeypatch):
    # requests.get/post (used by AnkerHTTPApi) end in Session.request; both targets must exist.
    monkeypatch.setattr("requests.Session.request", lambda *a, **k: pytest.fail("network"))
    monkeypatch.setattr("libflagship.httpapi.AnkerHTTPApi.guess_region", lambda *a, **k: pytest.fail("network"))
    cfg = _valid()
    assert bool(cfg)
    assert cfg.account.auth_token == ""
    assert cfg.account.region == "eu"
    assert cfg.account.mqtt_username == f"eufy_{USER_ID}"
    printer = cfg.printers[0]
    assert printer.sn == SN
    assert printer.mqtt_key == bytes.fromhex(MQTT_KEY_HEX)
    assert printer.p2p_duid == DUID and printer.p2p_did == DUID
    assert printer.p2p_key == P2P_KEY
    assert printer.ip_addr == "192.168.1.50"
    assert printer.model == "V8110"
    assert printer.name == "M5C"
    assert printer.api_hosts == [] and printer.p2p_hosts == []


def test_inputs_are_normalised():
    cfg = _valid(
        sn=" ak7zrm2a12345678 ",
        mqtt_key=MQTT_KEY_HEX.upper(),
        p2p_duid="euprakm-012345-abcde",
        model="v8111",
        region="US",
        ip_addr="",
    )
    assert cfg.printers[0].sn == SN
    assert cfg.printers[0].p2p_duid == DUID
    assert cfg.printers[0].model == "V8111"
    assert cfg.account.region == "us"
    assert cfg.printers[0].ip_addr == ""  # optional: LAN search fills it in


def test_account_fields_are_optional():
    cfg = _valid(user_id="", email="")
    assert cfg.account.user_id == "" and cfg.account.email == ""


@pytest.mark.parametrize(
    "field, value",
    [
        ("sn", ""),
        ("sn", "AK7-ZRM2"),
        ("sn", "SHORT"),
        ("mqtt_key", ""),
        ("mqtt_key", "zz" * 32),
        ("mqtt_key", "00" * 31),
        ("mqtt_key", "0" * 63),
        ("p2p_duid", "EUPRAKM012345ABCDE"),
        ("p2p_duid", "EUPRAKM-12345-ABCDE"),
        ("p2p_duid", "TOOLONGX-012345-ABCDE"),
        ("p2p_key", ""),
        ("p2p_key", "has space in it"),
        ("p2p_key", "short"),
        ("ip_addr", "printer.local"),
        ("ip_addr", "0.0.0.0"),  # noqa: S104 -- an invalid value the validator must refuse
        ("ip_addr", "255.255.255.255"),
        ("ip_addr", "224.0.0.1"),
        ("ip_addr", "127.0.0.1"),
        ("ip_addr", "fe80::1"),
        ("user_id", "bad id"),
        ("email", "not-an-email"),
        ("region", "cn"),
        ("model", "X1"),
        ("name", "bad\nname"),
        ("name", "x" * 65),
    ],
)
def test_each_field_is_validated_without_echoing_the_value(field, value):
    with pytest.raises(ManualConfigError) as err:
        _valid(**{field: value})
    message = str(err.value)
    assert err.value.field == field
    if value.strip():
        assert value.strip() not in message


# --- CLI ------------------------------------------------------------------------------------


@pytest.fixture
def env(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)  # setup_logging is stubbed: check the records themselves
    root = tmp_path / "cfg"
    root.mkdir()
    manager = AnkerConfigManager(SimpleNamespace(user_config_path=root), classes=(Config, Account, Printer))
    upgrades = []
    monkeypatch.setattr("ankerctl.cli.config.configmgr", lambda: manager)
    monkeypatch.setattr("ankerctl.cli.logfmt.setup_logging", lambda level, log_dir=None: None)
    monkeypatch.setattr("ankerctl.Environment.upgrade_config_if_needed", lambda self: upgrades.append(1))
    return SimpleNamespace(root=root, manager=manager, upgrades=upgrades, caplog=caplog)


def _run(args, **kwargs):
    return CliRunner().invoke(ankerctl.main, args, catch_exceptions=False, **kwargs)


BASE = ["config", "manual", "--sn", SN, "--p2p-duid", DUID, "--ip", "192.168.1.50", "--region", "eu"]
# Prompts: MQTT key, PPPP key, user ID, email (secrets are never needed on the command line).
PROMPTS = f"{MQTT_KEY_HEX}\n{P2P_KEY}\n{USER_ID}\nme@example.com\n"


def test_cli_manual_prompts_for_secrets_and_saves_private_config(env):
    result = _run(BASE, input=PROMPTS)
    assert result.exit_code == 0, result.output
    for text in (result.output, env.caplog.text):
        assert MQTT_KEY_HEX not in text and P2P_KEY not in text and USER_ID not in text
    assert "Saved manual configuration" in env.caplog.text  # the log really was captured
    assert stat.S_IMODE(env.manager.config_path("default").stat().st_mode) == 0o600
    with env.manager.open() as cfg:
        assert cfg.printers[0].mqtt_key == bytes.fromhex(MQTT_KEY_HEX)
        assert cfg.account.user_id == USER_ID
    assert env.upgrades == []


def test_cli_manual_rejects_invalid_input_and_writes_nothing(env):
    result = _run(["config", "manual", "--sn", "bad sn", "--p2p-duid", DUID], input=PROMPTS)
    assert result.exit_code != 0
    assert "sn" in result.output.lower()
    assert not env.manager.config_path("default").exists()


def test_cli_manual_confirms_before_replacing_and_keeps_old_state(env):
    assert _run(BASE, input=PROMPTS).exit_code == 0
    with env.manager.modify() as cfg:
        cfg.upload_rate_mbps = 25

    refused = _run([*BASE, "--name", "New"], input=PROMPTS + "n\n")
    assert refused.exit_code != 0
    with env.manager.open() as cfg:
        assert cfg.printers[0].name == "M5"

    result = _run([*BASE, "--name", "New"], input=PROMPTS + "y\n")
    assert result.exit_code == 0, result.output
    with env.manager.open() as cfg:
        assert cfg.printers[0].name == "New"
        assert cfg.upload_rate_mbps == 25  # preferences survive, as with a cloud login
    assert len(list((env.root / "backups").iterdir())) == 1


def test_save_manual_config_helper_is_shared(env):
    cfg = _valid()
    assert cli.config.save_manual_config(env.manager, cfg) is None  # nothing to back up yet
    with pytest.raises(cli.config.ConfigExistsError):
        cli.config.save_manual_config(env.manager, cfg)
    assert cli.config.save_manual_config(env.manager, cfg, overwrite=True) is not None
