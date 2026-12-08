"""Config backup archive: export (FEAT-12, OPS-18, T-03.2-01)."""

import io
import json
import sqlite3
import stat
import threading
import zipfile
from datetime import datetime
from types import SimpleNamespace

import pytest

import cli.backup as backup
from cli.config import AnkerConfigManager
from cli.model import Account, Config, Printer

MQTT_KEY = bytes(range(32))
P2P_KEY = "dsk-key-value-for-tests"
PASSPHRASE = "correct horse battery staple"


def _config():
    return Config(
        account=Account(auth_token="tok", region="eu", user_id="uid-1", email="me@example.com"),
        printers=[
            Printer(
                id="1",
                sn="AK7ZRM2A12345678",
                name="M5",
                model="V8111",
                create_time=datetime(2024, 1, 1),
                update_time=datetime(2024, 1, 2),
                wifi_mac="aabbccddeeff",
                ip_addr="192.168.1.20",
                mqtt_key=MQTT_KEY,
                api_hosts=[],
                p2p_hosts=[],
                p2p_duid="EUPRAKM-012345-ABCDE",
                p2p_key=P2P_KEY,
            )
        ],
    )


def _manager(root):
    return AnkerConfigManager(SimpleNamespace(user_config_path=root), classes=(Config, Account, Printer))


# The table each database must hold, as in web/service/history.py and web/service/filament.py.
TABLES = {"history.db": "print_history", "filament.db": "filaments"}


def _make_db(path, rows=3, table=None):
    table = table or TABLES.get(path.name, "t")
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(f"CREATE TABLE IF NOT EXISTS {table} (id INTEGER PRIMARY KEY, v TEXT)")
    conn.executemany(f"INSERT INTO {table} (v) VALUES (?)", [(f"row{i}",) for i in range(rows)])  # noqa: S608 -- fixed test table names
    conn.commit()
    return conn


@pytest.fixture
def root(tmp_path):
    root = tmp_path / "ankerctl"
    root.mkdir()
    _manager(root).save("default", _config())
    return root


def _members(blob):
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def test_export_without_config_is_refused(tmp_path):
    with pytest.raises(backup.BackupError):
        backup.build_archive(tmp_path)


def test_plain_archive_holds_config_databases_and_manifest(root):
    live = _make_db(root / "history.db", rows=5)  # stays open: WAL holds uncheckpointed rows
    _make_db(root / "filament.db", rows=2).close()

    members = _members(backup.build_archive(root))
    live.close()

    assert set(members) == {"manifest.json", "default.json", "history.db", "filament.db"}
    manifest = json.loads(members["manifest.json"])
    assert manifest["format"] == backup.FORMAT_NAME
    assert manifest["version"] == backup.FORMAT_VERSION
    assert set(manifest["files"]) == {"default.json", "history.db", "filament.db"}
    assert json.loads(members["default.json"])["printers"][0]["sn"] == "AK7ZRM2A12345678"

    snap = root / "snap.db"
    snap.write_bytes(members["history.db"])
    conn = sqlite3.connect(snap)
    assert conn.execute("SELECT count(*) FROM print_history").fetchone()[0] == 5
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"  # self-contained file
    conn.close()


def test_missing_databases_are_skipped(root):
    assert set(_members(backup.build_archive(root))) == {"manifest.json", "default.json"}


def test_encrypted_archive_hides_secrets_and_round_trips(root):
    blob = backup.encrypt(backup.build_archive(root), PASSPHRASE)
    assert blob.startswith(backup.MAGIC)
    assert MQTT_KEY.hex().encode() not in blob
    assert P2P_KEY.encode() not in blob
    assert b"default.json" not in blob
    assert "default.json" in _members(backup.decrypt(blob, PASSPHRASE))


def test_wrong_passphrase_and_tampering_are_detected(root):
    blob = backup.encrypt(backup.build_archive(root), PASSPHRASE)
    with pytest.raises(backup.BackupError):
        backup.decrypt(blob, "wrong passphrase!!")
    tampered = bytearray(blob)
    tampered[-20] ^= 1
    with pytest.raises(backup.BackupError):
        backup.decrypt(bytes(tampered), PASSPHRASE)
    header = bytearray(blob)
    header[len(backup.MAGIC) + 1] = 30  # absurd scrypt cost must be refused, not computed
    with pytest.raises(backup.BackupError):
        backup.decrypt(bytes(header), PASSPHRASE)


def test_short_passphrase_is_refused(root):
    with pytest.raises(backup.BackupError):
        backup.encrypt(b"data", "short")


def test_export_file_is_private_and_never_overwritten(root, tmp_path):
    out = tmp_path / "backup.ankerctl"
    summary = backup.export_backup(root, out, passphrase=PASSPHRASE)
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    assert summary["encrypted"] is True
    assert summary["files"] == ["default.json"]
    with pytest.raises(backup.BackupError):
        backup.export_backup(root, out)
    assert out.read_bytes().startswith(backup.MAGIC)  # untouched
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]


def test_export_while_another_thread_writes_is_consistent(root, tmp_path):
    """Each writer transaction inserts a row and bumps a counter; every snapshot, and every
    restore of it, must match both."""
    db = root / "history.db"
    conn = sqlite3.connect(db, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE print_history (id INTEGER PRIMARY KEY, v TEXT)")
    conn.execute("CREATE TABLE counter (n INTEGER)")
    conn.execute("INSERT INTO counter VALUES (0)")
    conn.commit()
    stop = threading.Event()
    first_commit = threading.Event()

    def writer():
        i = 0
        while not stop.is_set():
            with conn:
                conn.execute("INSERT INTO print_history (v) VALUES (?)", (f"x{i}" * 50,))
                conn.execute("UPDATE counter SET n = n + 1")
            first_commit.set()
            i += 1

    thread = threading.Thread(target=writer)
    thread.start()
    try:
        assert first_commit.wait(5)
        archives = [backup.build_archive(root) for _ in range(5)]
    finally:
        stop.set()
        thread.join()
        conn.close()

    counts = []
    for i, blob in enumerate(archives):
        target = _manager(tmp_path / f"restore{i}")
        backup.restore(target, blob)
        check = sqlite3.connect(target.config_root / "history.db")
        assert check.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        rows = check.execute("SELECT count(*) FROM print_history").fetchone()[0]
        assert rows > 0
        assert rows == check.execute("SELECT n FROM counter").fetchone()[0]
        counts.append(rows)
        check.close()
    assert counts == sorted(counts)  # later snapshots never go back in time


# --- restore (T-03.2-02) -------------------------------------------------------------------


@pytest.fixture
def archive(root):
    _make_db(root / "history.db", rows=4).close()
    _make_db(root / "filament.db", rows=1).close()
    return backup.build_archive(root)


@pytest.fixture
def target(tmp_path):
    path = tmp_path / "target"
    path.mkdir()
    return _manager(path)


def test_restore_into_empty_install_needs_no_confirmation(archive, target):
    summary = backup.restore(target, archive)
    assert summary["printers"] == 1
    assert summary["previous_backup"] is None
    with target.open() as cfg:
        assert cfg.printers[0].mqtt_key == MQTT_KEY
        assert cfg.printers[0].p2p_key == P2P_KEY
    conn = sqlite3.connect(target.config_root / "history.db")
    assert conn.execute("SELECT count(*) FROM print_history").fetchone()[0] == 4
    conn.close()
    assert stat.S_IMODE(target.config_path("default").stat().st_mode) == 0o600


def test_restore_refuses_to_overwrite_without_confirmation(archive, target):
    other = _config()
    other.printers[0].name = "keep me"
    target.save("default", other)
    with pytest.raises(backup.ConfirmationRequired):
        backup.restore(target, archive)
    with target.open() as cfg:
        assert cfg.printers[0].name == "keep me"


def test_confirmed_restore_keeps_the_old_state_as_a_private_backup(archive, target):
    old = _config()
    old.printers[0].name = "old printer"
    target.save("default", old)
    _make_db(target.config_root / "history.db", rows=9).close()

    summary = backup.restore(target, archive, overwrite=True)

    saved = summary["previous_backup"]
    assert saved is not None and saved.parent == target.config_root / "backups"
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600
    assert stat.S_IMODE(saved.parent.stat().st_mode) == 0o700
    previous = _members(saved.read_bytes())
    assert json.loads(previous["default.json"])["printers"][0]["name"] == "old printer"
    with target.open() as cfg:
        assert cfg.printers[0].name == "M5"


def test_restore_reaches_a_database_a_service_holds_open(archive, target):
    live = _make_db(target.config_root / "history.db", rows=9)  # like PrintHistory's connection
    target.save("default", _config())
    backup.restore(target, archive, overwrite=True)
    assert live.execute("SELECT count(*) FROM print_history").fetchone()[0] == 4
    assert live.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    live.close()


def test_restore_of_encrypted_archive_needs_the_passphrase(archive, target):
    blob = backup.encrypt(archive, PASSPHRASE)
    with pytest.raises(backup.BackupError):
        backup.restore(target, blob)
    with pytest.raises(backup.BackupError):
        backup.restore(target, blob, passphrase="not the passphrase")
    assert not target.config_path("default").exists()
    assert backup.restore(target, blob, passphrase=PASSPHRASE)["printers"] == 1


def _rezip(members):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


@pytest.mark.parametrize("damage", ["checksum", "extra_member", "no_manifest", "bad_config", "bad_db", "not_zip"])
def test_damaged_archives_are_refused_and_change_nothing(archive, target, damage):
    members = _members(archive)
    if damage == "checksum":
        members["default.json"] = members["default.json"].replace(b"M5", b"M6")
    elif damage == "extra_member":
        members["../evil.json"] = b"{}"
    elif damage == "no_manifest":
        del members["manifest.json"]
    elif damage in ("bad_config", "bad_db"):
        name = "default.json" if damage == "bad_config" else "history.db"
        members[name] = b'{"printers": 1}' if damage == "bad_config" else b"not sqlite" * 100
        manifest = json.loads(members["manifest.json"])
        manifest["files"][name] = __import__("hashlib").sha256(members[name]).hexdigest()
        members["manifest.json"] = json.dumps(manifest).encode()
    blob = b"garbage" if damage == "not_zip" else _rezip(members)
    with pytest.raises(backup.BackupError) as err:
        backup.restore(target, blob)
    assert MQTT_KEY.hex() not in str(err.value) and P2P_KEY not in str(err.value)
    assert list(target.config_root.iterdir()) == []


# --- hostile archives (security review) --------------------------------------------------


def _envelope(log2_n, r, p, body=b"\x00" * 64):
    header = backup._HEADER.pack(backup.MAGIC, backup.ENVELOPE_VERSION, log2_n, r, p, b"s" * 16, b"n" * 12)
    return header + body + b"t" * 16


@pytest.mark.parametrize(
    "log2_n, r, p",
    [
        (17, 8, 1),  # N above 65536
        (20, 8, 1),
        (15, 9, 1),  # r above 8
        (15, 16, 1),
        (15, 8, 2),  # p must be 1
        (15, 8, 4),
        (9, 8, 1),  # far below what the exporter writes
    ],
)
def test_unsupported_kdf_parameters_are_refused_before_deriving(monkeypatch, log2_n, r, p):
    monkeypatch.setattr(backup, "scrypt", lambda *a, **k: pytest.fail("key derivation must not run"))
    with pytest.raises(backup.BackupError, match="nsupported archive parameters"):
        backup.decrypt(_envelope(log2_n, r, p), PASSPHRASE)


def test_exporter_parameters_are_inside_the_accepted_range():
    assert backup._kdf_parameters_ok(backup.SCRYPT_LOG2_N, backup.SCRYPT_R, backup.SCRYPT_P)
    assert 128 * backup.SCRYPT_R * (1 << backup.SCRYPT_LOG2_N) * backup.SCRYPT_P <= 64 * 1024 * 1024


def test_decompression_bomb_is_refused_before_reading(monkeypatch, archive):
    monkeypatch.setattr(backup, "MAX_UNPACKED_BYTES", 1024 * 1024)
    members = _members(archive)
    members["history.db"] = b"\x00" * (2 * 1024 * 1024)  # compresses to a few kB
    manifest = json.loads(members["manifest.json"])
    manifest["files"]["history.db"] = __import__("hashlib").sha256(members["history.db"]).hexdigest()
    members["manifest.json"] = json.dumps(manifest).encode()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    assert len(buf.getvalue()) < 1024 * 1024
    with pytest.raises(backup.BackupError, match="too large"):
        backup.read_archive(buf.getvalue())


@pytest.mark.parametrize("name", ["../default.json", "/etc/default.json", "sub/default.json", "default.json"])
def test_path_traversal_and_duplicate_members_are_refused(archive, name):
    members = _members(archive)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for member, data in members.items():
            zf.writestr(member, data)
        with pytest.warns(UserWarning) if name == "default.json" else __import__("contextlib").nullcontext():
            zf.writestr(name, b"{}")  # an extra entry, or a second "default.json"
    with pytest.raises(backup.BackupError, match="unexpected contents"):
        backup.read_archive(buf.getvalue())
