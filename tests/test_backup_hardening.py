"""Backup archive hardening from the v1.13.0 review (restore validation, atomicity, export)."""

import errno
import hashlib
import io
import json
import os
import sqlite3
import stat
import struct
import zipfile

import pytest
from test_config_backup import MQTT_KEY, PASSPHRASE, _config, _make_db, _manager, _members

import cli.backup as backup
from cli.config import BaseConfigManager

HISTORY_SCHEMA = "CREATE TABLE print_history (id INTEGER PRIMARY KEY, filename TEXT)"
FILAMENT_SCHEMA = "CREATE TABLE filaments (id INTEGER PRIMARY KEY, name TEXT)"


def _real_db(path, schema, rows=2):
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(schema)
    table = schema.split()[2]
    conn.executemany(f"INSERT INTO {table} (id) VALUES (?)", [(i,) for i in range(1, rows + 1)])  # noqa: S608 -- fixed test table names
    conn.commit()
    return conn


def _count(path, table):
    conn = sqlite3.connect(path)
    try:
        return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]  # noqa: S608 -- fixed test table names
    finally:
        conn.close()


@pytest.fixture
def src(tmp_path):
    root = tmp_path / "src"
    root.mkdir()
    _manager(root).save("default", _config())
    _real_db(root / "history.db", HISTORY_SCHEMA, rows=3).close()
    _real_db(root / "filament.db", FILAMENT_SCHEMA, rows=1).close()
    return root


@pytest.fixture
def archive(src):
    return backup.build_archive(src)


@pytest.fixture
def target(tmp_path):
    path = tmp_path / "target"
    path.mkdir()
    return _manager(path)


def _rezip(members, compression=zipfile.ZIP_STORED):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=compression) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _with_member(archive, name, data):
    members = _members(archive)
    members[name] = data
    manifest = json.loads(members["manifest.json"])
    manifest["files"][name] = hashlib.sha256(data).hexdigest()
    members["manifest.json"] = json.dumps(manifest).encode()
    return members


def _patch_entry(blob, name, local_offset, central_offset, fmt, value):
    """Rewrite one field of ``name``'s local and central ZIP headers."""
    blob = bytearray(blob)
    with zipfile.ZipFile(io.BytesIO(bytes(blob))) as zf:
        info = zf.getinfo(name)
    struct.pack_into(fmt, blob, info.header_offset + local_offset, value)
    pos = 0
    while (pos := blob.find(b"PK\x01\x02", pos)) != -1:
        name_len = struct.unpack_from("<H", blob, pos + 28)[0]
        if bytes(blob[pos + 46 : pos + 46 + name_len]) == name.encode():
            struct.pack_into(fmt, blob, pos + central_offset, value)
        pos += 4
    return bytes(blob)


# --- B1: database members must be real ankerctl databases -----------------------------------


@pytest.mark.parametrize(
    "name, data",
    [
        ("history.db", b""),
        ("filament.db", b""),
    ],
)
def test_empty_database_member_is_refused(archive, target, name, data):
    with pytest.raises(backup.BackupError, match=name):
        backup.restore(target, _rezip(_with_member(archive, name, data)))
    assert list(target.config_root.iterdir()) == []


@pytest.mark.parametrize("name", ["history.db", "filament.db"])
def test_database_without_the_expected_table_is_refused(archive, target, tmp_path, name):
    other = tmp_path / "other.db"
    _make_db(other).close()  # a valid SQLite file, but table "t" only
    conn = sqlite3.connect(other)
    conn.execute("PRAGMA journal_mode=DELETE")
    conn.close()
    with pytest.raises(backup.BackupError, match=name):
        backup.restore(target, _rezip(_with_member(archive, name, other.read_bytes())))
    assert list(target.config_root.iterdir()) == []


# --- B2: the config must be a well-formed Config ---------------------------------------------


def _config_dict():
    return json.loads(json.dumps(_config(), default=BaseConfigManager._save_json))


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(account="oops"),
        lambda d: d.update(printers=["not-a-printer"]),
        lambda d: d.update(printers="nope"),
        lambda d: d["account"].update(region="cn"),
        lambda d: d["printers"][0].update(mqtt_key="0102"),
        lambda d: d["printers"][0].update(sn=""),
        lambda d: d["printers"][0].update(p2p_duid=5),
        lambda d: d.update(upload_rate_mbps="fast"),
    ],
)
def test_malformed_config_never_reaches_default_json(archive, target, mutate):
    target.save("default", _config())
    before = target.config_path("default").read_bytes()
    data = _config_dict()
    mutate(data)
    blob = _rezip(_with_member(archive, "default.json", json.dumps(data).encode()))
    with pytest.raises(backup.BackupError, match="configuration"):
        backup.restore(target, blob, overwrite=True)
    assert target.config_path("default").read_bytes() == before


def test_config_without_account_is_accepted(archive, target):
    data = _config_dict()
    data["account"] = None
    blob = _rezip(_with_member(archive, "default.json", json.dumps(data).encode()))
    assert backup.restore(target, blob)["printers"] == 1


# --- B3: every malformed archive is a BackupError, never a traceback --------------------------


def test_manifest_without_version_is_a_backup_error(archive):
    members = _members(archive)
    manifest = json.loads(members["manifest.json"])
    del manifest["version"]
    members["manifest.json"] = json.dumps(manifest).encode()
    with pytest.raises(backup.BackupError):
        backup.read_archive(_rezip(members))


def test_corrupt_deflate_stream_is_a_backup_error(archive):
    blob = bytearray(_rezip(_members(archive), compression=zipfile.ZIP_DEFLATED))
    with zipfile.ZipFile(io.BytesIO(bytes(blob))) as zf:
        info = zf.getinfo("default.json")
    start = info.header_offset + 30 + len(info.filename.encode()) + len(info.extra)
    blob[start : start + info.compress_size] = b"\xff" * info.compress_size  # invalid block type
    with pytest.raises(backup.BackupError):
        backup.read_archive(bytes(blob))


def test_zip_encrypted_member_is_a_backup_error(archive):
    blob = _patch_entry(_rezip(_members(archive)), "default.json", 6, 8, "<H", 0x1)
    with pytest.raises(backup.BackupError):
        backup.read_archive(blob)


def test_unsupported_compression_method_is_a_backup_error(archive):
    blob = _patch_entry(_rezip(_members(archive)), "default.json", 8, 10, "<H", 9)  # Deflate64
    with pytest.raises(backup.BackupError):
        backup.read_archive(blob)


# --- S7: a header that understates the unpacked size -----------------------------------------


def test_bomb_with_understated_file_size_is_refused(monkeypatch, archive):
    monkeypatch.setattr(backup, "MAX_UNPACKED_BYTES", 1024 * 1024)
    members = _with_member(archive, "history.db", b"\x00" * (4 * 1024 * 1024))
    blob = _rezip(members, compression=zipfile.ZIP_DEFLATED)
    blob = _patch_entry(blob, "history.db", 22, 24, "<I", 1000)  # claims 1000 bytes
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        assert sum(i.file_size for i in zf.infolist()) < backup.MAX_UNPACKED_BYTES  # passes the pre-check
    with pytest.raises(backup.BackupError):
        backup.read_archive(blob)


# --- B4: an unreadable live database must not block a restore ---------------------------------


def test_restore_over_a_corrupt_live_database(archive, target, caplog):
    target.save("default", _config())
    garbage = b"this is not a database " * 200
    (target.config_root / "history.db").write_bytes(garbage)
    summary = backup.restore(target, archive, overwrite=True)
    assert _count(target.config_root / "history.db", "print_history") == 3
    previous = _members(summary["previous_backup"].read_bytes())
    assert previous["history.db"] == garbage  # kept raw for manual recovery
    assert "history.db" in caplog.text


# --- B5: all or nothing ----------------------------------------------------------------------


def test_failed_restore_rolls_back_and_names_the_previous_archive(archive, target, monkeypatch):
    old = _config()
    old.printers[0].name = "old"
    target.save("default", old)
    _real_db(target.config_root / "history.db", HISTORY_SCHEMA, rows=7).close()
    _real_db(target.config_root / "filament.db", FILAMENT_SCHEMA, rows=5).close()

    real = backup._restore_database
    calls = []

    def flaky(snapshot, live):
        calls.append(os.path.basename(live))
        if os.path.basename(live) == "filament.db" and calls.count("filament.db") == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(snapshot, live)

    monkeypatch.setattr(backup, "_restore_database", flaky)
    with pytest.raises(backup.BackupError) as err:
        backup.restore(target, archive, overwrite=True)

    saved = list((target.config_root / "backups").iterdir())
    assert len(saved) == 1 and str(saved[0]) in str(err.value)
    assert _count(target.config_root / "history.db", "print_history") == 7  # rolled back
    assert _count(target.config_root / "filament.db", "filaments") == 5
    with target.open() as cfg:
        assert cfg.printers[0].name == "old"


# --- S1: unique pre-import names under a race ------------------------------------------------


def test_previous_state_name_taken_meanwhile_gets_a_suffix(src, monkeypatch):
    real = backup.write_private_file
    raced = []

    def racing(path, data):
        if not raced:
            raced.append(path)
            path.write_bytes(b"another request got here first")
        return real(path, data)

    monkeypatch.setattr(backup, "write_private_file", racing)
    saved = backup.save_previous_state(src)
    assert saved != raced[0] and saved.exists()
    assert raced[0].read_bytes() == b"another request got here first"


# --- S2: export checks cheap things first ---------------------------------------------------


def test_short_passphrase_fails_before_any_snapshot(src, monkeypatch):
    monkeypatch.setattr(backup, "_snapshot_database", lambda *a: pytest.fail("snapshot taken"))
    with pytest.raises(backup.BackupError, match="passphrase"):
        backup.export_bytes(src, passphrase="short")


def test_oversized_database_is_refused_before_reading(src, monkeypatch):
    monkeypatch.setattr(backup, "MAX_UNPACKED_BYTES", 1024)
    monkeypatch.setattr(backup, "_snapshot_database", lambda *a: pytest.fail("snapshot taken"))
    with pytest.raises(backup.BackupError, match="too large"):
        backup.build_archive(src)


def test_oversized_plain_archive_is_refused_before_encrypting(src, monkeypatch):
    monkeypatch.setattr(backup, "MAX_ARCHIVE_BYTES", 1024)
    monkeypatch.setattr(backup, "encrypt", lambda *a: pytest.fail("encrypted"))
    with pytest.raises(backup.BackupError, match="larger than"):
        backup.export_bytes(src, passphrase=PASSPHRASE)


# --- S6: write_private_file ------------------------------------------------------------------


def test_missing_directory_is_a_backup_error(tmp_path):
    with pytest.raises(backup.BackupError):
        backup.write_private_file(tmp_path / "nope" / "b.zip", b"data")


def test_filesystem_without_hard_links_falls_back_to_exclusive_create(tmp_path, monkeypatch):
    def no_links(src, dst):
        raise OSError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(backup.os, "link", no_links)
    out = tmp_path / "b.zip"
    backup.write_private_file(out, b"data")
    assert out.read_bytes() == b"data"
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    assert [p.name for p in tmp_path.iterdir()] == ["b.zip"]
    with pytest.raises(backup.BackupError, match="exists"):
        backup.write_private_file(out, b"other")
    assert out.read_bytes() == b"data"


def test_fallback_does_not_follow_a_symlink(tmp_path, monkeypatch):
    monkeypatch.setattr(backup.os, "link", lambda s, d: (_ for _ in ()).throw(OSError(errno.ENOTSUP, "no")))
    victim = tmp_path / "victim"
    victim.write_bytes(b"keep")
    (tmp_path / "b.zip").symlink_to(victim)
    with pytest.raises(backup.BackupError):
        backup.write_private_file(tmp_path / "b.zip", b"data")
    assert victim.read_bytes() == b"keep"


def test_mqtt_key_is_bytes_after_restore(archive, target):
    backup.restore(target, archive)
    with target.open() as cfg:
        assert cfg.printers[0].mqtt_key == MQTT_KEY
