"""Paths through build_archive, read_archive and the config check that other backup tests miss.

Pinned before those functions are split (T-07.6-02): each refusal keeps its message.
"""

import json

import pytest
from test_backup_hardening import FILAMENT_SCHEMA, HISTORY_SCHEMA, _real_db, _rezip
from test_config_backup import _config, _manager, _members

import cli.backup as backup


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


# --- build_archive ---------------------------------------------------------------------------


def test_an_unreadable_database_aborts_a_normal_export(src):
    (src / "history.db").write_bytes(b"this is not a database at all, just some bytes" * 100)
    with pytest.raises(backup.BackupError, match=r"^Could not read history\.db: "):
        backup.build_archive(src)


def test_an_unreadable_database_is_kept_raw_in_a_best_effort_copy(src):
    raw = b"this is not a database at all, just some bytes" * 100
    (src / "history.db").write_bytes(raw)
    members = _members(backup.build_archive(src, best_effort=True))
    assert members["history.db"] == raw
    assert set(members) == {"manifest.json", "default.json", "history.db", "filament.db"}


def test_an_export_without_config_is_allowed_when_not_required(tmp_path):
    root = tmp_path / "empty"
    root.mkdir()
    _real_db(root / "history.db", HISTORY_SCHEMA).close()
    members = _members(backup.build_archive(root, require_config=False))
    assert set(members) == {"manifest.json", "history.db"}


def test_the_manifest_counts_against_the_size_limit(src, monkeypatch):
    sizes = sum(len(v) for k, v in _members(backup.build_archive(src)).items() if k != "manifest.json")
    monkeypatch.setattr(backup, "MAX_UNPACKED_BYTES", sizes + 10)
    with pytest.raises(backup.BackupError, match=r"^The backup is too large to back up"):
        backup.build_archive(src)


# --- read_archive ----------------------------------------------------------------------------


def test_an_oversized_upload_is_refused_before_unpacking(archive, monkeypatch):
    monkeypatch.setattr(backup, "MAX_ARCHIVE_BYTES", len(archive) - 1)
    with pytest.raises(backup.BackupError, match="larger than"):
        backup.read_archive(archive)
    assert set(backup.read_archive(archive, capped=False)) == {"default.json", "history.db", "filament.db"}


@pytest.mark.parametrize(
    "change, message",
    [
        (lambda m: m.update(format="something-else"), "invalid manifest"),
        (lambda m: m.update(files=["default.json"]), "invalid manifest"),
        (lambda m: m.update(version=99), "Unsupported backup format version"),
        (lambda m: m["files"].pop("history.db"), "incomplete"),
    ],
)
def test_a_bad_manifest_is_refused(archive, change, message):
    members = _members(archive)
    manifest = json.loads(members["manifest.json"])
    change(manifest)
    members["manifest.json"] = json.dumps(manifest).encode()
    with pytest.raises(backup.BackupError, match=message):
        backup.read_archive(_rezip(members))


def test_a_backup_without_config_needs_it_only_when_required(archive):
    members = _members(archive)
    del members["default.json"]
    manifest = json.loads(members["manifest.json"])
    del manifest["files"]["default.json"]
    members["manifest.json"] = json.dumps(manifest).encode()
    blob = _rezip(members)
    with pytest.raises(backup.BackupError, match="incomplete"):
        backup.read_archive(blob)
    assert set(backup.read_archive(blob, require_config=False)) == {"history.db", "filament.db"}


def test_a_damaged_member_is_named(archive):
    members = _members(archive)
    members["history.db"] = bytes([members["history.db"][0] ^ 0xFF]) + members["history.db"][1:]
    with pytest.raises(backup.BackupError, match=r"history\.db in the backup is damaged"):
        backup.read_archive(_rezip(members))


@pytest.mark.parametrize(
    "extra",
    [{"other.txt": b"x"}, {"../default.json": b"x"}],
)
def test_unexpected_members_are_refused(archive, extra):
    members = _members(archive)
    members.update(extra)
    with pytest.raises(backup.BackupError, match="unexpected contents"):
        backup.read_archive(_rezip(members))


def test_a_backup_without_manifest_is_refused(archive):
    members = _members(archive)
    del members["manifest.json"]
    with pytest.raises(backup.BackupError, match="unexpected contents"):
        backup.read_archive(_rezip(members))


# --- the restored config must be well formed --------------------------------------------------


def _set(path, value):
    def mutate(cfg):
        obj = cfg
        *parents, name = path.split(".")
        for part in parents:
            obj = obj[int(part)] if part.isdigit() else getattr(obj, part)
        setattr(obj, name, value)

    return mutate


@pytest.mark.parametrize(
    "mutate",
    [
        _set("account", "oops"),
        _set("account.region", "cn"),
        _set("account.email", 5),
        _set("account.auth_token", None),
        _set("printers", "nope"),
        _set("printers", ["not-a-printer"]),
        _set("printers.0.mqtt_key", "0102"),
        _set("printers.0.mqtt_key", b"short"),
        _set("printers.0.sn", ""),
        _set("printers.0.wifi_mac", 5),
        _set("printers.0.api_hosts", "host"),
        _set("printers.0.p2p_hosts", None),
        _set("notifications", []),
        _set("camera", "on"),
        _set("active_printer_index", True),
        _set("upload_rate_mbps", 2.5),
    ],
)
def test_a_malformed_config_is_not_well_formed(mutate):
    cfg = _config()
    assert backup._config_is_well_formed(cfg)
    mutate(cfg)
    assert not backup._config_is_well_formed(cfg)


def test_a_config_without_account_is_well_formed():
    cfg = _config()
    cfg.account = None
    assert backup._config_is_well_formed(cfg)
    assert not backup._config_is_well_formed({"printers": []})
