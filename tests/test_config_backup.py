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
        printers=[Printer(
            id="1", sn="AK7ZRM2A12345678", name="M5", model="V8111",
            create_time=datetime(2024, 1, 1), update_time=datetime(2024, 1, 2),
            wifi_mac="aabbccddeeff", ip_addr="192.168.1.20", mqtt_key=MQTT_KEY,
            api_hosts=[], p2p_hosts=[], p2p_duid="EUPRAKM-012345-ABCDE", p2p_key=P2P_KEY,
        )],
    )


def _manager(root):
    return AnkerConfigManager(SimpleNamespace(user_config_path=root), classes=(Config, Account, Printer))


def _make_db(path, rows=3):
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE IF NOT EXISTS t (id INTEGER PRIMARY KEY, v TEXT)")
    conn.executemany("INSERT INTO t (v) VALUES (?)", [(f"row{i}",) for i in range(rows)])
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
    assert conn.execute("SELECT count(*) FROM t").fetchone()[0] == 5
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


def test_export_while_another_thread_writes_is_consistent(root):
    """Each writer transaction inserts a row and bumps a counter; a snapshot must match both."""
    db = root / "history.db"
    conn = sqlite3.connect(db, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
    conn.execute("CREATE TABLE counter (n INTEGER)")
    conn.execute("INSERT INTO counter VALUES (0)")
    conn.commit()
    stop = threading.Event()

    def writer():
        i = 0
        while not stop.is_set():
            with conn:
                conn.execute("INSERT INTO t (v) VALUES (?)", (f"x{i}" * 50,))
                conn.execute("UPDATE counter SET n = n + 1")
            i += 1

    thread = threading.Thread(target=writer)
    thread.start()
    try:
        snapshots = [_members(backup.build_archive(root))["history.db"] for _ in range(5)]
    finally:
        stop.set()
        thread.join()
        conn.close()

    for i, blob in enumerate(snapshots):
        path = root / f"restore{i}.db"
        path.write_bytes(blob)
        check = sqlite3.connect(path)
        assert check.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        rows = check.execute("SELECT count(*) FROM t").fetchone()[0]
        assert rows == check.execute("SELECT n FROM counter").fetchone()[0]
        check.close()
