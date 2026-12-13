"""scripts/mqtt_broker_tool.py: broker accounts and the printer probe of sprint 8.1."""

import importlib.util
import shutil
import socket
import ssl
import stat
import subprocess
import threading
from pathlib import Path

import paho.mqtt.client as paho
import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location("mqtt_broker_tool", ROOT / "scripts" / "mqtt_broker_tool.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tool = _load()


# --- password file ---


def test_hash_round_trip_and_format():
    hashed = tool.hash_password("pw-1")
    kind, iterations = hashed.split("$")[1:3]
    assert (kind, iterations) == ("7", str(tool.PBKDF2_ITERATIONS))
    assert tool.verify_password("pw-1", hashed)
    assert not tool.verify_password("pw-2", hashed)
    assert not tool.verify_password("pw-1", "garbage")
    assert tool.hash_password("pw-1") != hashed  # a fresh salt each time


def test_hashes_match_mosquitto_passwd(tmp_path):
    binary = shutil.which("mosquitto_passwd")
    if binary is None:
        pytest.skip("mosquitto_passwd is not installed")
    passwd = tmp_path / "passwd"
    subprocess.run([binary, "-c", "-b", str(passwd), "user", "their-password"], check=True, capture_output=True)
    hashed = passwd.read_text().strip().split(":", 1)[1]
    assert tool.verify_password("their-password", hashed)


def test_set_password_entry_replaces_one_account_and_keeps_the_file_private(tmp_path):
    passwd = tmp_path / "passwd"
    tool.set_password_entry(str(passwd), "ankerctl", "one")
    tool.set_password_entry(str(passwd), "printer", "two")
    tool.set_password_entry(str(passwd), "ankerctl", "three")
    lines = dict(line.split(":", 1) for line in passwd.read_text().splitlines())
    assert sorted(lines) == ["ankerctl", "printer"]
    assert tool.verify_password("three", lines["ankerctl"])
    assert tool.verify_password("two", lines["printer"])
    assert stat.S_IMODE(passwd.stat().st_mode) == 0o600
    assert "three" not in passwd.read_text()
    assert not list(tmp_path.glob("*.tmp-*"))


@pytest.mark.parametrize("name", ["", "a:b", "a b", "a\tb"])
def test_unusable_usernames_and_empty_passwords_are_refused(tmp_path, name):
    with pytest.raises(ValueError):
        tool.set_password_entry(str(tmp_path / "passwd"), name, "pw")
    with pytest.raises(ValueError, match="empty password"):
        tool.set_password_entry(str(tmp_path / "passwd"), "user", "")


def test_generate_password_file_is_private_and_never_overwrites(tmp_path):
    path = tmp_path / "pw"
    password = tool.generate_password_file(str(path))
    assert len(password) >= 40
    assert path.read_text() == password + "\n"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    with pytest.raises(FileExistsError):
        tool.generate_password_file(str(path))


def test_passwd_command_never_prints_the_password(tmp_path, capsys):
    out = tmp_path / "ankerctl.password"
    assert tool.main(["passwd", str(tmp_path / "passwd"), "ankerctl", "--generate", str(out)]) == 0
    password = out.read_text().strip()
    printed = capsys.readouterr()
    assert password not in printed.out + printed.err
    source = tmp_path / "given"
    source.write_text("given-pw\n")
    assert tool.main(["passwd", str(tmp_path / "passwd"), "printer", "--password-file", str(source)]) == 0
    assert tool.main(["passwd", str(tmp_path / "passwd"), "x", "--password-file", str(tmp_path / "none")]) == 1


# --- CONNECT parsing ---


def _connect_packet(level, client_id, username=None, password=None, will=None):
    def s(text):
        data = text if isinstance(text, bytes) else text.encode()
        return len(data).to_bytes(2, "big") + data

    flags = 0x02
    payload = s(client_id)
    props = b"\x00" if level == 5 else b""
    if will:
        flags |= 0x04
        payload += props + s(will[0]) + s(will[1])
    if username is not None:
        flags |= 0x80
        payload += s(username)
    if password is not None:
        flags |= 0x40
        payload += s(password)
    name = "MQTT" if level >= 4 else "MQIsdp"
    return s(name) + bytes([level, flags]) + (40).to_bytes(2, "big") + props + payload


@pytest.mark.parametrize("level", [3, 4, 5])
def test_parse_connect(level):
    info = tool.parse_connect(_connect_packet(level, "dev_1", "eufy_fdm_X", b"pw", will=("w/t", b"bye")))
    assert (info.protocol_level, info.client_id, info.keepalive) == (level, "dev_1", 40)
    assert (info.username, info.password, info.will_topic) == ("eufy_fdm_X", b"pw", "w/t")
    bare = tool.parse_connect(_connect_packet(level, "c"))
    assert bare.username is None and bare.password is None


def test_parse_connect_rejects_garbage():
    with pytest.raises(tool.ProtocolError):
        tool.parse_connect(_connect_packet(4, "c", "u", b"p")[:-2])
    with pytest.raises(tool.ProtocolError, match="not an MQTT CONNECT"):
        tool.parse_connect(b"\x00\x04HTTP\x04\x02\x00\x00\x00\x00")


# --- the probe ---


@pytest.fixture(scope="module")
def certs(tmp_path_factory):
    if shutil.which("openssl") is None:
        pytest.skip("openssl is not installed")
    base = tmp_path_factory.mktemp("probe")
    for name in ("ours", "other"):
        subprocess.run(
            [shutil.which("bash") or "/bin/bash", str(ROOT / "offline" / "setup-certs.sh"), "--dir", str(base / name)],
            check=True,
            capture_output=True,
        )
    return base


def _probe(certs, ca_name, username, password, passwd=None, **store):
    context = tool._server_context(str(certs / "ours" / "server-cert.pem"), str(certs / "ours" / "server-key.pem"))
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    results = []
    thread = threading.Thread(target=lambda: results.append(tool.probe_once(listener, context, 10, passwd, **store)))
    thread.start()
    connected = []
    client = paho.Client(paho.CallbackAPIVersion.VERSION2, client_id="device_probe_test")
    client.tls_set(ca_certs=str(certs / ca_name / "ca-cert.pem"))
    client.username_pw_set(username, password)
    client.on_connect = lambda c, u, f, reason_code, p=None: connected.append(reason_code)
    try:
        client.connect("localhost", port, 40)
        while thread.is_alive():
            client.loop(timeout=0.1)
    except (ssl.SSLError, OSError):
        pass
    finally:
        thread.join(15)
        listener.close()
        client.reinitialise()
    return results[0], connected


def test_probe_reports_handshake_sni_and_connect_and_stores_a_hash(certs, tmp_path):
    passwd = tmp_path / "passwd"
    result, connected = _probe(
        certs, "ours", "eufy_fdm_TEST", "printer-secret", str(passwd), expected_user="eufy_fdm_TEST"
    )
    assert result.handshake == "ok"
    assert result.sni == "localhost"
    assert result.tls_version in ("TLSv1.2", "TLSv1.3")
    assert result.connect.client_id == "device_probe_test"
    assert result.connect.username == "eufy_fdm_TEST"
    assert result.stored_password_for == "eufy_fdm_TEST"
    user, hashed = passwd.read_text().strip().split(":", 1)
    assert user == "eufy_fdm_TEST" and tool.verify_password("printer-secret", hashed)
    assert all(code.is_failure for code in connected), "the probe never accepts the client"
    text = tool.describe(result)
    assert "printer-secret" not in text
    assert "Password: sent, 14 bytes (not shown)" in text
    assert "TLS handshake: completed" in text


def test_probe_reports_a_client_that_rejects_the_certificate(certs):
    result, _ = _probe(certs, "other", "u", "p")
    assert result.handshake != "ok"
    assert result.connect is None
    assert "TLS handshake: FAILED" in tool.describe(result)


# --- storing the printer's account is limited to the expected printer (security review) ---


def _bare_probe(certs, passwd, **store):
    """probe_once() with no client: option checks must fail before it waits for one."""
    context = tool._server_context(str(certs / "ours" / "server-cert.pem"), str(certs / "ours" / "server-key.pem"))
    with socket.create_server(("127.0.0.1", 0)) as listener:
        return tool.probe_once(listener, context, 0.5, passwd, **store)


def test_probe_stores_nothing_without_an_expected_user(certs, tmp_path):
    passwd = tmp_path / "passwd"
    with pytest.raises(ValueError, match="expected_user"):
        _bare_probe(certs, str(passwd))
    assert not passwd.exists()


def test_probe_refuses_a_username_other_than_the_printers(certs, tmp_path):
    passwd = tmp_path / "passwd"
    result, _ = _probe(certs, "ours", "eufy_fdm_OTHER", "pw", str(passwd), expected_user="eufy_fdm_TEST")
    assert result.stored_password_for is None
    assert "not the expected printer account" in result.error
    assert not passwd.exists()


@pytest.mark.parametrize("name", sorted(tool.RESERVED_ACCOUNTS))
def test_probe_never_stores_a_reserved_account(certs, tmp_path, name):
    passwd = tmp_path / "passwd"
    with pytest.raises(ValueError, match="reserved"):
        _bare_probe(certs, str(passwd), expected_user=name)
    assert not passwd.exists()


def test_probe_does_not_replace_an_existing_entry_without_the_flag(certs, tmp_path):
    passwd = tmp_path / "passwd"
    tool.set_password_entry(str(passwd), "eufy_fdm_TEST", "original")
    result, _ = _probe(certs, "ours", "eufy_fdm_TEST", "attacker", str(passwd), expected_user="eufy_fdm_TEST")
    assert result.stored_password_for is None and "already has" in result.error
    assert tool.verify_password("original", passwd.read_text().strip().split(":", 1)[1])
    result, _ = _probe(certs, "ours", "eufy_fdm_TEST", "new", str(passwd), expected_user="eufy_fdm_TEST", replace=True)
    assert result.stored_password_for == "eufy_fdm_TEST"
    assert tool.verify_password("new", passwd.read_text().strip().split(":", 1)[1])


def test_probe_ignores_clients_from_other_addresses(certs, tmp_path):
    passwd = tmp_path / "passwd"
    result, _ = _probe(
        certs, "ours", "eufy_fdm_TEST", "pw", str(passwd), expected_user="eufy_fdm_TEST", allow_ip="192.0.2.7"
    )
    assert result.connect is None and "not the allowed address" in result.error
    assert not passwd.exists()


def test_set_password_entry_can_refuse_to_replace(tmp_path):
    passwd = tmp_path / "passwd"
    tool.set_password_entry(str(passwd), "user", "one")
    with pytest.raises(ValueError, match="already has"):
        tool.set_password_entry(str(passwd), "user", "two", replace=False)


def test_probe_command_needs_an_explicit_bind_address_and_printer_for_storing(tmp_path):
    with pytest.raises(SystemExit):
        tool.main(["probe", "--cert", "c", "--key", "k"])  # no --bind
    with pytest.raises(SystemExit):
        tool.main(["probe", "--cert", "c", "--key", "k", "--bind", "127.0.0.1", "--passwd", str(tmp_path / "p")])


def test_replacing_an_entry_keeps_the_files_group_and_mode(tmp_path):
    """Codex on #102: setup-users.sh gives the file to Mosquitto's group (0640); adding the
    printer's account later must not hand it back to the caller's default group."""
    import os

    others = [gid for gid in os.getgroups() if gid != os.getegid()]
    if not others:
        pytest.skip("needs a supplementary group to change the file's group to")
    passwd = tmp_path / "passwd"
    tool.set_password_entry(str(passwd), "ankerctl", "one")
    os.chown(passwd, -1, others[0])
    passwd.chmod(0o640)
    tool.set_password_entry(str(passwd), "eufy_fdm_TEST", "two")
    assert passwd.stat().st_gid == others[0]
    assert stat.S_IMODE(passwd.stat().st_mode) == 0o640


def test_setup_users_hands_ankerctls_password_to_the_container_user():
    """Codex on #102: the ankerctl container (UID 1000) must be able to read its password."""
    script = (ROOT / "offline" / "setup-users.sh").read_text(encoding="utf-8")
    assert 'chown "$ANKERCTL_UID' in script
    assert "ANKERCTL_UID=${ANKERCTL_UID:-1000}" in script


# --- per-printer ACL (T-08.2-09, OPS-19) ---

PRINTER_TREES = ("/phone/maker", "/device/maker", "/smart/maker", "/server/maker")


def _acl_rules(text):
    """{user: [(access, topic), ...]} from an ACL; rules before any ``user`` line go under None."""
    rules, user = {None: []}, None
    for line in text.splitlines():
        words = line.split()
        if not words or words[0].startswith("#"):
            continue
        if words[0] == "user":
            user = words[1]
            rules.setdefault(user, [])
        else:
            rules[user].append(tuple(words))
    return rules


@pytest.mark.parametrize("serial", ["AK7ZB1234567890", "abc123", "0" * 64])
def test_printer_serials_are_alphanumeric(serial):
    assert tool.check_printer_sn(serial) == serial


@pytest.mark.parametrize(
    "serial", ["", "AK7/1", "AK7+", "AK7#", "AK7 1", "AK7\n user ankerctl", "AK7%u", "..", "Ä1", "0" * 65, "AK7_1"]
)
def test_printer_serials_with_anything_else_are_refused(serial):
    with pytest.raises(ValueError, match="serial"):
        tool.check_printer_sn(serial)


def test_acl_gives_each_printer_its_own_trees_and_ankerctl_every_printers():
    rules = _acl_rules(tool.render_acl(["BBB222", "AAA111"]))
    assert rules[None] == [], "no rule may apply to every account"
    for serial in ("AAA111", "BBB222"):
        assert rules[f"eufy_fdm_{serial}"] == [("topic", "readwrite", f"{tree}/{serial}/#") for tree in PRINTER_TREES]
    assert rules["ankerctl"] == [
        ("topic", "readwrite", f"{tree}/{serial}/#") for serial in ("AAA111", "BBB222") for tree in PRINTER_TREES
    ]
    assert rules["healthcheck"] == [("topic", "read", "$SYS/broker/uptime")]
    assert set(rules) == {None, "eufy_fdm_AAA111", "eufy_fdm_BBB222", "ankerctl", "healthcheck"}
    assert "pattern" not in tool.render_acl(["AAA111"])


def test_acl_refuses_a_bad_serial_and_names_the_client():
    with pytest.raises(ValueError, match="serial"):
        tool.render_acl(["AAA111", "BAD/#"])
    rules = _acl_rules(tool.render_acl(["AAA111"], client="octoprint"))
    assert "ankerctl" not in rules and len(rules["octoprint"]) == 4
    with pytest.raises(ValueError):
        tool.render_acl(["AAA111"], client="eufy_fdm_AAA111")


def test_printer_serials_come_from_the_password_file(tmp_path):
    passwd = tmp_path / "passwd"
    for name in ("ankerctl", "eufy_fdm_BBB222", "healthcheck", "eufy_fdm_AAA111"):
        tool.set_password_entry(str(passwd), name, "pw")
    assert tool.printer_serials(str(passwd)) == ["AAA111", "BBB222"]
    with open(passwd, "a", encoding="utf-8") as fd:
        fd.write("eufy_fdm_BAD/#:$7$1000$c2FsdA==$aGFzaA==\n")
    with pytest.raises(ValueError, match="serial"):
        tool.printer_serials(str(passwd))


def test_acl_command_writes_a_private_acl_from_the_password_file(tmp_path, capsys):
    passwd, acl = tmp_path / "passwd", tmp_path / "acl.generated"
    for name in ("ankerctl", "healthcheck", "eufy_fdm_AAA111"):
        tool.set_password_entry(str(passwd), name, "pw")
    acl.write_text("old\n")
    acl.chmod(0o644)
    assert tool.main(["acl", str(passwd), str(acl)]) == 0
    assert stat.S_IMODE(acl.stat().st_mode) == 0o600, "Mosquitto warns about (and will refuse) readable ACLs"
    rules = _acl_rules(acl.read_text())
    assert ("topic", "readwrite", "/phone/maker/AAA111/#") in rules["eufy_fdm_AAA111"]
    assert ("topic", "readwrite", "/phone/maker/AAA111/#") in rules["ankerctl"]
    assert "1 printer" in capsys.readouterr().out
    assert not list(tmp_path.glob("*.tmp-*"))


def test_acl_command_fails_without_writing_on_a_bad_entry(tmp_path):
    passwd, acl = tmp_path / "passwd", tmp_path / "acl.generated"
    passwd.write_text("eufy_fdm_A+B:$7$1000$c2FsdA==$aGFzaA==\n")
    assert tool.main(["acl", str(passwd), str(acl)]) == 1
    assert not acl.exists()


def test_probe_refuses_a_printer_serial_that_is_not_alphanumeric(tmp_path):
    with pytest.raises(SystemExit):
        tool.main(
            ["probe", "--cert", "c", "--key", "k", "--bind", "127.0.0.1", "--passwd", str(tmp_path / "p"),
             "--printer-sn", "A/#"]
        )  # fmt: skip


def test_setup_users_writes_private_accounts_and_a_per_printer_acl(tmp_path):
    """T-08.2-09: offline/setup-users.sh leaves the password file and the generated ACL 0600
    (Mosquitto warns about anything wider) and regenerates the ACL from the printer accounts."""
    import os

    bash, python3 = shutil.which("bash"), shutil.which("python3")
    if bash is None or python3 is None:
        pytest.skip("needs bash and python3")
    offline = tmp_path / "offline"
    shutil.copytree(ROOT / "offline", offline, ignore=shutil.ignore_patterns("secrets", "passwd", "acl.generated"))
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts" / "mqtt_broker_tool.py", tmp_path / "scripts")
    env = {"PATH": os.pathsep.join([os.path.dirname(python3), "/usr/bin", "/bin"]), "ANKERCTL_UID": str(os.getuid())}

    def run():
        result = subprocess.run(
            [bash, str(offline / "setup-users.sh")], capture_output=True, text=True, env=env, timeout=60
        )
        assert result.returncode == 0, result.stderr
        return result.stdout

    out = run()
    passwd, acl = offline / "mosquitto" / "config" / "passwd", offline / "mosquitto" / "config" / "acl.generated"
    assert "NOTE" not in out and "sudo" not in out
    for path in (passwd, acl):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert "/maker/" not in acl.read_text(), "no printer account yet: no printer topics"

    tool.set_password_entry(str(passwd), "eufy_fdm_AAA111", "pw")  # what the probe adds
    run()
    rules = _acl_rules(acl.read_text())
    assert ("topic", "readwrite", "/device/maker/AAA111/#") in rules["eufy_fdm_AAA111"]
    assert ("topic", "readwrite", "/device/maker/AAA111/#") in rules["ankerctl"]
    assert stat.S_IMODE(passwd.stat().st_mode) == 0o600
