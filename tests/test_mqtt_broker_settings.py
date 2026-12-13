"""The broker setting (T-08.3-01), pinned local hosts (FORK-03, T-08.2-02) and the local CA
(OPS-22, T-08.2-03): settings, refusals, and that the cloud path is unchanged by default.

The real TLS connections are in test_local_broker_integration.py.
"""

import contextlib
import logging
from types import SimpleNamespace
from typing import ClassVar

import pytest
from test_config_backup import _config as _cloud_config

import cli.broker
import cli.mqtt
from cli.broker import BrokerConfigError

ENV_NAMES = (
    "ANKERCTL_MQTT_BROKER",
    "ANKERCTL_MQTT_LOCAL_HOST",
    "ANKERCTL_MQTT_LOCAL_PORT",
    "ANKERCTL_MQTT_LOCAL_CA_CERT",
    "ANKERCTL_MQTT_LOCAL_USERNAME",
    "ANKERCTL_MQTT_LOCAL_PASSWORD_FILE",
    "ANKERCTL_MQTT_LOCAL_ALLOW_REMOTE",
    "ANKERCTL_MQTT_CA_CERT",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def local(tmp_path, monkeypatch):
    """A complete local-broker configuration; returns the files it names."""
    ca = tmp_path / "ca-cert.pem"
    ca.write_text("-----BEGIN CERTIFICATE-----\n")
    password = tmp_path / "password"
    password.write_text("s3cret-broker-pw\n")
    password.chmod(0o600)
    monkeypatch.setenv("ANKERCTL_MQTT_BROKER", "local")
    monkeypatch.setenv("ANKERCTL_MQTT_LOCAL_CA_CERT", str(ca))
    monkeypatch.setenv("ANKERCTL_MQTT_LOCAL_PASSWORD_FILE", str(password))
    return SimpleNamespace(ca=ca, password=password)


# --- the setting ---


def test_cloud_is_the_default_and_unknown_values_mean_cloud(monkeypatch, caplog):
    assert cli.broker.broker_mode() == "cloud"
    monkeypatch.setenv("ANKERCTL_MQTT_BROKER", " LOCAL ")
    assert cli.broker.broker_mode() == "local"
    monkeypatch.setenv("ANKERCTL_MQTT_BROKER", "lcoal")
    with caplog.at_level(logging.WARNING, logger="cli.env"):
        assert cli.broker.broker_mode() == "cloud"
    assert "ANKERCTL_MQTT_BROKER" in caplog.text


def test_local_broker_defaults(local):
    broker = cli.broker.local_broker()
    assert (broker.host, broker.port, broker.username) == ("127.0.0.1", 8789, "ankerctl")
    assert broker.ca_cert == str(local.ca)
    assert broker.password == "s3cret-broker-pw"  # the trailing newline is not part of it
    assert "s3cret" not in repr(broker)


@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.2", "localhost", "LOCALHOST.", "::1", "[::1]"])
def test_loopback_hosts_are_allowed(local, monkeypatch, host):
    monkeypatch.setenv("ANKERCTL_MQTT_LOCAL_HOST", host)
    # A bracketed IPv6 literal is what URLs use; the socket layer needs it bare, and a trailing dot
    # would fail TLS hostname verification against a certificate naming "localhost" (Codex on #102).
    expected = {"[::1]": "::1", "LOCALHOST.": "LOCALHOST"}.get(host, host)
    assert cli.broker.local_broker().host == expected


@pytest.mark.parametrize("host", ["broker.example.", "make-mqtt.ankermake.com."])
def test_a_trailing_dot_is_dropped_from_remote_names(local, monkeypatch, host):
    monkeypatch.setenv("ANKERCTL_MQTT_LOCAL_HOST", host)
    monkeypatch.setenv("ANKERCTL_MQTT_LOCAL_ALLOW_REMOTE", "true")
    assert cli.broker.local_broker().host == host.rstrip(".")


@pytest.mark.parametrize("host", ["192.0.2.10", "broker.example", "make-mqtt.ankermake.com", "0.0.0.0", "::"])
def test_other_hosts_need_the_explicit_opt_in(local, monkeypatch, host):
    monkeypatch.setenv("ANKERCTL_MQTT_LOCAL_HOST", host)
    with pytest.raises(BrokerConfigError, match="ANKERCTL_MQTT_LOCAL_ALLOW_REMOTE"):
        cli.broker.local_broker()
    monkeypatch.setenv("ANKERCTL_MQTT_LOCAL_ALLOW_REMOTE", "true")
    assert cli.broker.local_broker().host == host


def test_the_ca_is_required_and_never_the_bundled_anker_certificate(local, monkeypatch):
    monkeypatch.delenv("ANKERCTL_MQTT_LOCAL_CA_CERT")
    with pytest.raises(BrokerConfigError, match="ANKERCTL_MQTT_LOCAL_CA_CERT"):
        cli.broker.local_broker()
    # --mqtt-ca-cert, then ANKERCTL_MQTT_CA_CERT, stand in for it
    assert cli.broker.local_broker(str(local.ca)).ca_cert == str(local.ca)
    monkeypatch.setenv("ANKERCTL_MQTT_CA_CERT", str(local.ca))
    assert cli.broker.local_broker().ca_cert == str(local.ca)
    monkeypatch.setenv("ANKERCTL_MQTT_LOCAL_CA_CERT", str(local.ca.parent / "missing.pem"))
    with pytest.raises(BrokerConfigError, match="is not a file"):
        cli.broker.local_broker()


def test_the_password_file_is_required_and_checked(local, monkeypatch, tmp_path):
    monkeypatch.delenv("ANKERCTL_MQTT_LOCAL_PASSWORD_FILE")
    with pytest.raises(BrokerConfigError, match="ANKERCTL_MQTT_LOCAL_PASSWORD_FILE"):
        cli.broker.local_broker()
    empty = tmp_path / "empty"
    empty.write_text("\n")
    monkeypatch.setenv("ANKERCTL_MQTT_LOCAL_PASSWORD_FILE", str(empty))
    with pytest.raises(BrokerConfigError, match="is empty"):
        cli.broker.local_broker()
    monkeypatch.setenv("ANKERCTL_MQTT_LOCAL_PASSWORD_FILE", str(tmp_path))
    with pytest.raises(BrokerConfigError, match="not a regular file"):
        cli.broker.local_broker()
    big = tmp_path / "big"
    big.write_text("x" * 5000)
    monkeypatch.setenv("ANKERCTL_MQTT_LOCAL_PASSWORD_FILE", str(big))
    with pytest.raises(BrokerConfigError, match="too large"):
        cli.broker.local_broker()


def test_a_world_readable_password_file_is_warned_about_on_connect_only(local, caplog):
    local.password.chmod(0o644)
    with caplog.at_level(logging.WARNING, logger="cli.broker"):
        cli.broker.summary()
        assert "readable by every user" not in caplog.text
        cli.broker.local_broker()
    assert "readable by every user" in caplog.text
    assert "s3cret" not in caplog.text


@pytest.mark.parametrize(("value", "ok"), [("1883", True), ("0", False), ("70000", False)])
def test_port(local, monkeypatch, value, ok):
    monkeypatch.setenv("ANKERCTL_MQTT_LOCAL_PORT", value)
    if value == "70000":
        with pytest.raises(BrokerConfigError, match="not a TCP port"):
            cli.broker.local_broker()
    else:
        assert cli.broker.local_broker().port == (1883 if ok else 8789)


def test_summary_names_the_broker_and_problems_without_credentials(local, monkeypatch):
    assert cli.broker.summary() == {
        "mode": "local",
        "host": "127.0.0.1",
        "port": 8789,
        "ca_cert": str(local.ca),
        "error": None,
    }
    monkeypatch.delenv("ANKERCTL_MQTT_LOCAL_PASSWORD_FILE")
    info = cli.broker.summary()
    assert info["mode"] == "local" and "ANKERCTL_MQTT_LOCAL_PASSWORD_FILE" in info["error"]
    monkeypatch.setenv("ANKERCTL_MQTT_BROKER", "cloud")
    assert cli.broker.summary() == {"mode": "cloud", "host": None, "port": 8789, "ca_cert": None, "error": None}
    assert cli.broker.summary("/x/ca.pem")["ca_cert"] == "/x/ca.pem"


# --- mqtt_open ---


class _FakeClient:
    """Records how mqtt_open() logs in and connects; no network."""

    calls: ClassVar[list] = []

    def __init__(self, args, kwargs):
        self.login_args = args
        self.login_kwargs = kwargs

    @classmethod
    def login(cls, *args, **kwargs):
        client = cls(args, kwargs)
        cls.calls.append(client)
        return client

    def connect(self, *args):
        self.connect_args = args

    def peer_certificate(self):
        return None


def _manager(cfg):
    @contextlib.contextmanager
    def open_cfg():
        yield cfg

    return SimpleNamespace(open=open_cfg)


@pytest.fixture
def fake_client(monkeypatch):
    _FakeClient.calls = []
    monkeypatch.setattr(cli.mqtt, "AnkerMQTTBaseClient", _FakeClient)
    return _FakeClient


@pytest.mark.parametrize("insecure", [False, True])
def test_cloud_path_is_unchanged_by_default(fake_client, insecure):
    """The exact call the cloud path made before v1.18.0: region broker, default port, the
    account's MQTT credentials, the bundled certificate (ca_cert=None) unless -k."""
    cfg = _cloud_config()
    cli.mqtt.mqtt_open(_manager(cfg), 0, insecure=insecure)
    (client,) = fake_client.calls
    printer = cfg.printers[0]
    assert client.login_args == (printer.sn, cfg.account.mqtt_username, cfg.account.mqtt_password, printer.mqtt_key)
    assert client.login_kwargs == {"ca_cert": None, "verify": not insecure}
    assert client.connect_args == (cli.mqtt.servertable[cfg.account.region],)


def test_cloud_path_keeps_using_the_configured_ca(fake_client, monkeypatch):
    monkeypatch.setenv("ANKERCTL_MQTT_CA_CERT", "/etc/ca.pem")
    cli.mqtt.mqtt_open(_manager(_cloud_config()), 0, insecure=False)
    assert fake_client.calls[0].login_kwargs == {"ca_cert": "/etc/ca.pem", "verify": True}


def test_local_path_uses_its_own_account_host_and_ca_and_always_verifies(fake_client, local, caplog):
    cfg = _cloud_config()
    with caplog.at_level(logging.INFO, logger="cli.mqtt"):
        cli.mqtt.mqtt_open(_manager(cfg), 0, insecure=True)
    (client,) = fake_client.calls
    printer = cfg.printers[0]
    assert client.login_args == (printer.sn, "ankerctl", "s3cret-broker-pw", printer.mqtt_key)
    assert client.login_kwargs == {"ca_cert": str(local.ca), "verify": True}
    assert client.connect_args == ("127.0.0.1", 8789)
    assert "does not apply to the local MQTT broker" in caplog.text
    assert "s3cret" not in caplog.text
    assert cfg.account.mqtt_password not in caplog.text


def test_local_path_needs_no_anker_account(fake_client, local):
    cfg = _cloud_config()
    cfg.account = None
    cli.mqtt.mqtt_open(_manager(cfg), 0, insecure=False)
    assert fake_client.calls[0].connect_args == ("127.0.0.1", 8789)


def test_local_path_refuses_before_connecting_when_a_setting_is_missing(fake_client, local, monkeypatch):
    monkeypatch.setenv("ANKERCTL_MQTT_LOCAL_HOST", "192.0.2.10")
    with pytest.raises(BrokerConfigError):
        cli.mqtt.mqtt_open(_manager(_cloud_config()), 0, insecure=False)
    assert fake_client.calls == []


def test_local_path_checks_the_printer_index(fake_client, local):
    with pytest.raises(ValueError, match="out of range"):
        cli.mqtt.mqtt_open(_manager(_cloud_config()), 5, insecure=False)


def test_broker_certificate_expiry_is_logged_and_warned(caplog, monkeypatch):
    import time

    soon = time.strftime("%b %d %H:%M:%S %Y GMT", time.gmtime(time.time() + 5 * 86400))
    cert = {
        "subject": ((("commonName", "make-mqtt.ankermake.com"),),),
        "subjectAltName": (("DNS", "localhost"), ("IP Address", "127.0.0.1")),
        "notAfter": soon,
    }
    client = SimpleNamespace(peer_certificate=lambda: cert)
    with caplog.at_level(logging.INFO, logger="cli.mqtt"):
        cli.mqtt._log_broker_certificate(client, "127.0.0.1")
    assert "commonName=make-mqtt.ankermake.com" in caplog.text
    assert "IP Address:127.0.0.1" in caplog.text
    assert "expires in 5 days" in caplog.text or "expires in 4 days" in caplog.text
