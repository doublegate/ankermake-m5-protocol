"""ankerctl against a real Mosquitto with the offline stack's TLS, accounts and ACL (phase 8).

Runs the repository's own offline/mosquitto/config/mosquitto.conf and acl (paths and port
rewritten), with certificates from offline/setup-certs.sh and accounts from
scripts/mqtt_broker_tool.py, using the system ``mosquitto`` when installed, else the
``eclipse-mosquitto:2`` image through podman or docker (``ANKERCTL_TEST_BROKER=container``
forces the image,
``podman`` or ``docker`` picks the runtime); skipped when neither is available.

Proves (T-08.2-02, T-08.2-03, T-08.3-01, OPS-19): ankerctl connects with the configured CA and
hostname verification, refuses a broker certificate from another CA and one without the host
name, the broker refuses anonymous clients and wrong passwords, a simulated printer and ankerctl
exchange encrypted messages on the printer topics, and ANKERCTL_MQTT_BROKER=cloud goes back to
the cloud settings. No real printer, no cloud.
"""

import contextlib
import importlib.util
import os
import shutil
import socket
import ssl
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import paho.mqtt.client as paho
import pytest
from test_config_backup import _config as _cloud_config

import cli.mqtt
from libflagship.mqttapi import AnkerMQTTBaseClient

ROOT = Path(__file__).resolve().parents[1]
IMAGE = "docker.io/library/eclipse-mosquitto:2"
PRINTER_USER_PREFIX = "eufy_fdm_"  # what an M5 sends (documentation/offline-feasibility.md)
OTHER_SN = "AK7ZRM2B00000000"  # a second printer on the same broker (made-up serial)
ENTRYPOINT = ROOT / "offline" / "mosquitto" / "entrypoint.sh"
PERMISSION_WARNING = "Future versions will refuse to load this file"


def _tool():
    spec = importlib.util.spec_from_file_location("mqtt_broker_tool", ROOT / "scripts" / "mqtt_broker_tool.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _setup_certs(*args, check=False):
    """Run offline/setup-certs.sh with ``args``."""
    return subprocess.run(
        [shutil.which("bash") or "/bin/bash", str(ROOT / "offline" / "setup-certs.sh"), *args],
        check=check,
        capture_output=True,
    )


def _openssl(*args, check=True):
    return subprocess.run([shutil.which("openssl") or "openssl", *args], capture_output=True, text=True, check=check)


def _make_certs(directory):
    if shutil.which("openssl") is None:
        pytest.skip("openssl is not installed")
    _setup_certs("--dir", str(directory), check=True)
    return directory


def _wait_for_port(port, proc=None, timeout=20.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if proc is not None and proc.poll() is not None:
            return False
        with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
        time.sleep(0.1)
    return False


def _container_runtime(prefer=None):
    for name in (prefer,) if prefer in ("podman", "docker") else ("docker", "podman"):
        path = shutil.which(name)
        # 'version' rather than 'info': both fail without a daemon or socket, but 'podman info'
        # can take half a minute gathering host details; a failing 'run' skips the tests anyway.
        if path and subprocess.run([path, "version"], capture_output=True, timeout=30).returncode == 0:
            return path
    return None


def _start_container(runtime, port, config, certs, data, base):
    """The image with the offline stack's own entrypoint (offline/mosquitto/entrypoint.sh)."""
    # Test keys in a temp dir: readable for the container's mosquitto user (1883).
    for path in certs.iterdir():
        path.chmod(0o644)
    for path in (base, certs, config, data):
        path.chmod(0o777 if path in (data, base) else 0o755)
    run = subprocess.run(
        [
            runtime, "run", "-d", "--network", "host", "--tmpfs", "/mosquitto/auth",
            "-v", f"{config}:/mosquitto/config:ro", "-v", f"{certs}:/mosquitto/certs:ro",
            "-v", f"{data}:/mosquitto/data",
            "-v", f"{ENTRYPOINT}:/usr/local/bin/ankerctl-mosquitto-entrypoint:ro",
            "--entrypoint", "/bin/sh", IMAGE, "/usr/local/bin/ankerctl-mosquitto-entrypoint",
            "/usr/sbin/mosquitto", "-c", "/mosquitto/config/mosquitto.conf",
        ],
        capture_output=True,
        text=True,
        timeout=300,
    )  # fmt: skip
    if run.returncode != 0:
        pytest.skip(f"could not start {IMAGE}: {run.stderr.strip()[:200]}")
    return run.stdout.strip(), _wait_for_port(port)


def _container_logs(runtime, container):
    logs = subprocess.run([runtime, "logs", container], capture_output=True, text=True, timeout=60)
    return logs.stdout + logs.stderr


@pytest.fixture(scope="module")
def broker(tmp_path_factory):
    tool = _tool()
    base = tmp_path_factory.mktemp("broker")
    certs = _make_certs(base / "certs")
    config = base / "config"
    data = base / "data"
    secrets = base / "secrets"
    for path in (config, data, secrets):
        path.mkdir()
    cfg = _cloud_config()
    sn = cfg.printers[0].sn
    accounts = {
        "ankerctl": None,
        "healthcheck": None,
        f"{PRINTER_USER_PREFIX}{sn}": None,
        f"{PRINTER_USER_PREFIX}{OTHER_SN}": None,
    }
    for name in accounts:
        password_file = secrets / f"{name}.password"
        accounts[name] = tool.generate_password_file(str(password_file))
        tool.set_password_entry(str(config / "passwd"), name, accounts[name])
    # The per-printer ACL, made the way offline/setup-users.sh makes it (T-08.2-09).
    assert tool.main(["acl", str(config / "passwd"), str(config / "acl")]) == 0
    port = _free_port()
    conf = (ROOT / "offline" / "mosquitto" / "config" / "mosquitto.conf").read_text(encoding="utf-8")
    assert "listener 8789\n" in conf
    conf = conf.replace("listener 8789\n", f"listener {port}\n")
    # Mosquitto reports password-file and ACL permission problems at information level, which
    # the stack does not log; the tests turn it on to see them.
    conf += "\nlog_type information\n"

    # ANKERCTL_TEST_BROKER=container skips the system binary (to exercise the image path).
    choice = os.environ.get("ANKERCTL_TEST_BROKER", "")
    binary = None if choice in ("container", "podman", "docker") else shutil.which("mosquitto")
    proc = container = runtime = None
    if binary:
        conf = (
            conf.replace("/mosquitto/certs/", f"{certs}/")
            .replace("/mosquitto/config/", f"{config}/")
            .replace("/mosquitto/auth/", f"{config}/")
            .replace("/mosquitto/data/", f"{data}/")
        )
        (config / "mosquitto.conf").write_text(conf, encoding="utf-8")
        log = open(base / "mosquitto.log", "w")  # noqa: SIM115  # closed at teardown
        proc = subprocess.Popen([binary, "-c", str(config / "mosquitto.conf")], stdout=log, stderr=subprocess.STDOUT)
        started = _wait_for_port(port, proc)
    else:
        runtime = _container_runtime(choice)
        if runtime is None:
            pytest.skip("neither mosquitto nor podman/docker is available")
        (config / "mosquitto.conf").write_text(conf, encoding="utf-8")
        # The password file and ACL stay 0600 and the operator's: the compose entrypoint hands
        # copies to the container's mosquitto user, as in docker-compose_offline.yaml.
        shutil.copy(config / "acl", config / "acl.generated")
        container, started = _start_container(runtime, port, config, certs, data, base)
    try:
        if not started:
            output = (base / "mosquitto.log").read_text() if proc else _container_logs(runtime, container)
            pytest.fail(f"mosquitto did not start:\n{output}")

        def read_log():
            if proc is not None:
                return (base / "mosquitto.log").read_text(encoding="utf-8", errors="replace")
            return _container_logs(runtime, container)

        yield SimpleNamespace(
            read_log=read_log,
            other_user=f"{PRINTER_USER_PREFIX}{OTHER_SN}",
            port=port,
            certs=certs,
            ca=certs / "ca-cert.pem",
            secrets=secrets,
            accounts=accounts,
            cfg=cfg,
            sn=sn,
            printer_user=f"{PRINTER_USER_PREFIX}{sn}",
            base=base,
        )
    finally:
        if proc is not None:
            proc.terminate()
            proc.wait(timeout=10)
            log.close()
        if container:
            subprocess.run([runtime, "rm", "-f", container], capture_output=True, timeout=60)


@pytest.fixture
def local_env(broker, monkeypatch):
    for name in ("ANKERCTL_MQTT_CA_CERT", "ANKERCTL_MQTT_LOCAL_ALLOW_REMOTE", "ANKERCTL_MQTT_LOCAL_USERNAME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ANKERCTL_MQTT_BROKER", "local")
    monkeypatch.setenv("ANKERCTL_MQTT_LOCAL_HOST", "127.0.0.1")
    monkeypatch.setenv("ANKERCTL_MQTT_LOCAL_PORT", str(broker.port))
    monkeypatch.setenv("ANKERCTL_MQTT_LOCAL_CA_CERT", str(broker.ca))
    monkeypatch.setenv("ANKERCTL_MQTT_LOCAL_PASSWORD_FILE", str(broker.secrets / "ankerctl.password"))
    return monkeypatch


def _manager(cfg):
    @contextlib.contextmanager
    def open_cfg():
        yield cfg

    return SimpleNamespace(open=open_cfg)


@contextlib.contextmanager
def _printer(broker):
    """A simulated printer: the printer's account, its MQTT key, the device topics."""
    printer = broker.cfg.printers[0]
    client = AnkerMQTTBaseClient.login(
        printer.sn, broker.printer_user, broker.accounts[broker.printer_user], printer.mqtt_key, ca_cert=str(broker.ca)
    )
    client.connect("localhost", broker.port, timeout=10)
    client.subscribe_device_topics()
    try:
        yield client
    finally:
        client.close()


def _wait_for(client, predicate, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        for _, objs in client.fetch(timeout=0.2):
            for obj in objs:
                if predicate(obj):
                    return obj
    return None


def test_ankerctl_and_a_printer_exchange_messages_through_the_verified_local_broker(broker, local_env, caplog):
    with _printer(broker) as printer:
        caplog.set_level("INFO", logger="cli.mqtt")
        ankerctl = cli.mqtt.mqtt_open(_manager(broker.cfg), 0, insecure=False)
        try:
            cert = ankerctl.peer_certificate()
            assert ("IP Address", "127.0.0.1") in cert["subjectAltName"]
            assert "presented a verified certificate" in caplog.text
            ankerctl.fetch(timeout=0.5)  # let the subscriptions settle

            # printer -> ankerctl on /phone/maker/<sn>/notice, AES-encrypted with the printer's key
            printer.send(f"/phone/maker/{broker.sn}/notice", {"commandType": 1003, "currentTemp": 21500})
            got = _wait_for(ankerctl, lambda obj: obj.get("commandType") == 1003)
            assert got == {"commandType": 1003, "currentTemp": 21500}

            # ankerctl -> printer on /device/maker/<sn>/command
            ankerctl.command({"commandType": 1008, "value": 2})
            got = _wait_for(printer, lambda obj: obj.get("commandType") == 1008)
            assert got == {"commandType": 1008, "value": 2}
        finally:
            ankerctl.close()


def test_a_broker_certificate_from_another_ca_is_refused(broker, local_env, tmp_path):
    other = _make_certs(tmp_path / "other")
    local_env.setenv("ANKERCTL_MQTT_LOCAL_CA_CERT", str(other / "ca-cert.pem"))
    with pytest.raises(ssl.SSLCertVerificationError, match="certificate verify failed"):
        cli.mqtt.mqtt_open(_manager(broker.cfg), 0, insecure=False)


def test_a_host_the_certificate_does_not_name_is_refused_even_with_k(broker, local_env):
    # 127.0.0.2 reaches the same broker (loopback, so the pin allows it) but is not in the
    # certificate: hostname verification must refuse it, and -k does not switch that off.
    local_env.setenv("ANKERCTL_MQTT_LOCAL_HOST", "127.0.0.2")
    with pytest.raises(ssl.SSLCertVerificationError, match="mismatch"):
        cli.mqtt.mqtt_open(_manager(broker.cfg), 0, insecure=True)


def test_a_wrong_password_is_refused(broker, local_env, tmp_path):
    wrong = tmp_path / "wrong"
    wrong.write_text("not-the-password\n")
    local_env.setenv("ANKERCTL_MQTT_LOCAL_PASSWORD_FILE", str(wrong))
    with pytest.raises(OSError, match="could not connect"):
        cli.mqtt.mqtt_open(_manager(broker.cfg), 0, insecure=False)


def test_anonymous_clients_are_refused(broker):
    results = []
    client = paho.Client(paho.CallbackAPIVersion.VERSION2)
    client.tls_set(ca_certs=str(broker.ca))
    client.on_connect = lambda c, u, f, reason_code, p=None: results.append(reason_code)
    client.connect("localhost", broker.port, 10)
    end = time.monotonic() + 10
    while not results and time.monotonic() < end:
        client.loop(timeout=0.2)
    client.disconnect()
    client.reinitialise()
    assert results and results[0].is_failure


def test_accounts_cannot_leave_the_printer_topics(broker, local_env):
    """The ACL: a message outside the printer topic trees is neither published nor delivered,
    even to a client subscribed to everything; one on the printer topics is."""
    topics = []
    with _printer(broker) as printer:
        printer._mqtt.on_message = lambda c, u, msg: topics.append(msg.topic)
        printer._mqtt.subscribe("#")
        ankerctl = cli.mqtt.mqtt_open(_manager(broker.cfg), 0, insecure=False)
        try:
            printer.fetch(timeout=0.5)
            ankerctl._mqtt.publish("/elsewhere/topic", b"x")
            ankerctl._mqtt.publish(f"/phone/maker/{broker.sn}/notice", b"y")
            end = time.monotonic() + 10
            while f"/phone/maker/{broker.sn}/notice" not in topics and time.monotonic() < end:
                ankerctl.fetch(timeout=0.1)
                printer.fetch(timeout=0.1)
        finally:
            ankerctl.close()
    assert f"/phone/maker/{broker.sn}/notice" in topics
    assert "/elsewhere/topic" not in topics


def test_switching_back_to_cloud_uses_the_cloud_settings_again(broker, local_env, monkeypatch):
    """One setting: the local settings stay in place, only ANKERCTL_MQTT_BROKER changes."""
    local_env.setenv("ANKERCTL_MQTT_BROKER", "cloud")
    seen = []

    def no_network(self, server, port=8789, timeout=60):
        seen.append((server, port))
        raise ConnectionRefusedError("test: no cloud")

    monkeypatch.setattr(AnkerMQTTBaseClient, "connect", no_network)
    with pytest.raises(ConnectionRefusedError):
        cli.mqtt.mqtt_open(_manager(broker.cfg), 0, insecure=False)
    assert seen == [(cli.mqtt.servertable[broker.cfg.account.region], 8789)]


def test_the_compose_health_check_command_verifies_the_broker(broker, tmp_path):
    """The docker-compose_offline.yaml health check: mosquitto_sub with the CA, localhost, and
    the health-check account; a different CA fails it."""
    sub = shutil.which("mosquitto_sub")
    if sub is None:
        pytest.skip("mosquitto_sub is not installed")
    password = broker.accounts["healthcheck"]

    def check(cafile):
        return subprocess.run(
            [sub, "-h", "localhost", "-p", str(broker.port), "--cafile", str(cafile), "-u", "healthcheck",
             "-P", password, "-t", "$SYS/broker/uptime", "-C", "1", "-W", "5"],
            capture_output=True,
            timeout=20,
        ).returncode  # fmt: skip

    assert check(broker.ca) == 0
    other = _make_certs(tmp_path / "other")
    assert check(other / "ca-cert.pem") != 0


def test_setup_certs_makes_private_keys_and_a_renewable_broker_certificate(tmp_path):
    certs = _make_certs(tmp_path / "certs")
    mode = lambda name: os.stat(certs / name).st_mode & 0o777  # noqa: E731
    assert mode("ca-key.pem") == 0o600
    assert mode("server-key.pem") == 0o640
    assert mode("server-cert.pem") == mode("ca-cert.pem") == 0o644

    def x509(*args):
        return _openssl("x509", "-in", str(certs / "server-cert.pem"), "-noout", *args).stdout

    names = x509("-ext", "subjectAltName")
    for name in ("DNS:make-mqtt.ankermake.com", "DNS:make-mqtt-eu.ankermake.com", "DNS:localhost", "127.0.0.1"):
        assert name in names
    not_after = x509("-enddate").strip().split("=", 1)[1]
    lifetime_days = (ssl.cert_time_to_seconds(not_after) - time.time()) / 86400
    assert 800 < lifetime_days <= 825
    assert _setup_certs("--dir", str(certs), "--check").returncode == 0
    assert _setup_certs("--dir", str(certs), "--check", "--warn-days", "900").returncode == 1
    first = x509("-serial")
    assert _setup_certs("--dir", str(certs), "--renew").returncode == 0
    assert x509("-serial") != first
    verify = _openssl("verify", "-CAfile", str(certs / "ca-cert.pem"), str(certs / "server-cert.pem"), check=False)
    assert verify.returncode == 0, "the renewed certificate comes from the same CA"


def test_the_broker_loads_its_accounts_and_acl_without_warnings(broker):
    """T-08.2-09: Mosquitto warns (and says future versions will refuse) when the password file
    or ACL is readable by others or not owned by its own user; the per-printer ACL has no
    pattern lines, so no '%u'/'%c' warning either."""
    log = broker.read_log()
    assert "Opening ipv4 listen socket" in log or "Opening ipv6 listen socket" in log
    assert PERMISSION_WARNING not in log
    assert [line for line in log.splitlines() if "Warning:" in line] == []


def _raw_client(broker, username, received):
    client = paho.Client(paho.CallbackAPIVersion.VERSION2, client_id=f"test-{username}")
    client.tls_set(ca_certs=str(broker.ca))
    client.username_pw_set(username, broker.accounts[username])
    client.on_message = lambda c, u, msg: received.append(msg.topic)
    client.connect("localhost", broker.port, 10)
    client.loop_start()
    return client


def test_a_printer_cannot_reach_another_printers_topics(broker, local_env):
    """T-08.2-09: each printer account is limited to its own serial's trees; ankerctl's account
    reaches every printer's."""
    own, other = broker.sn, OTHER_SN
    seen_by_other, seen_by_ankerctl = [], []
    intruder = _raw_client(broker, broker.other_user, seen_by_other)
    watcher = _raw_client(broker, "ankerctl", seen_by_ankerctl)
    try:
        intruder.subscribe("#")
        watcher.subscribe(f"/device/maker/{other}/#")
        watcher.subscribe(f"/device/maker/{own}/#")
        with _printer(broker) as printer:
            printer.fetch(timeout=0.5)
            time.sleep(0.5)
            # the other printer publishes into this printer's command topic: dropped
            intruder.publish(f"/device/maker/{own}/command", b"x", qos=1).wait_for_publish(5)
            # and into its own: delivered to ankerctl
            intruder.publish(f"/device/maker/{other}/command", b"y", qos=1).wait_for_publish(5)
            # this printer's notice must not reach the other printer
            printer._mqtt.publish(f"/phone/maker/{own}/notice", b"z", qos=1).wait_for_publish(5)
            end = time.monotonic() + 10
            while f"/device/maker/{other}/command" not in seen_by_ankerctl and time.monotonic() < end:
                printer.fetch(timeout=0.1)
            time.sleep(0.5)
    finally:
        for client in (intruder, watcher):
            client.loop_stop()
            client.disconnect()
    assert f"/device/maker/{other}/command" in seen_by_ankerctl
    assert f"/device/maker/{own}/command" not in seen_by_ankerctl
    assert not [topic for topic in seen_by_other if f"/{own}/" in topic]


def test_connection_notices_name_the_account(broker, local_env):
    """The stack's log levels keep one line per client connect with its username."""
    ankerctl = cli.mqtt.mqtt_open(_manager(broker.cfg), 0, insecure=False)
    ankerctl.close()
    end = time.monotonic() + 5
    while "u'ankerctl'" not in broker.read_log() and time.monotonic() < end:
        time.sleep(0.1)
    assert any("New client connected" in line and "u'ankerctl'" in line for line in broker.read_log().splitlines())
