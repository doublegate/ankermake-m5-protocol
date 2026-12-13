"""The OctoPrint layer's state in backups (ADR 0014; T-09.3, backups).

``octoprint_upnp_uuid`` (Home Assistant's unique ID, not a secret) goes into every archive. The
application-key store, ``octoprint_app_keys.json`` and its HMAC secret ``octoprint_app_keys.secret``,
goes only into encrypted exports and the local pre-import archive: with the secret, anyone holding
the archive could compute each key's webcam token. ``camera_token.key`` and ``flask_secret.key``
stay out of every archive, as before (they are regenerated).
"""

import json
import stat
import uuid

import pytest
from test_config_backup import PASSPHRASE, _config, _manager, _members, _rezip

import cli.backup as backup
import web.appkeys

UUID = "0f8fad5b-d9cb-469f-a165-70867728950e"
KEYS = "octoprint_app_keys.json"
SECRET = "octoprint_app_keys.secret"
CREATED: dict[str, str] = {}  # the plain key the fixture created, for lookups after a restore


@pytest.fixture
def root(tmp_path):
    root = tmp_path / "ankerctl"
    root.mkdir()
    _manager(root).save("default", _config())
    (root / "octoprint_upnp_uuid").write_text(UUID + "\n")
    (root / SECRET).write_text("s" * 43 + "\n")
    store = web.appkeys.AppKeyStore(root / KEYS, "s" * 43)
    _record, key = store.create("Cura", ["read", "files"], "manual")
    (root / "camera_token.key").write_text("camera-secret-value\n")
    (root / "flask_secret.key").write_text("flask-secret-value\n")
    CREATED["key"] = key
    return root


@pytest.fixture
def target(tmp_path):
    path = tmp_path / "target"
    path.mkdir()
    return _manager(path)


def test_plain_export_has_the_uuid_but_no_secrets(root):
    members = _members(backup.export_bytes(root))
    assert members["octoprint_upnp_uuid"].decode().strip() == UUID
    for name in (KEYS, SECRET, "camera_token.key", "flask_secret.key"):
        assert name not in members


def test_encrypted_export_carries_the_app_keys(root):
    members = _members(backup.decrypt(backup.export_bytes(root, PASSPHRASE), PASSPHRASE))
    assert {KEYS, SECRET, "octoprint_upnp_uuid"} <= set(members)
    assert "camera_token.key" not in members and "flask_secret.key" not in members
    assert CREATED["key"].encode() not in members[KEYS]  # only the keyed hash is stored


def test_encrypted_round_trip_keeps_keys_valid(root, target):
    backup.restore(target, backup.export_bytes(root, PASSPHRASE), passphrase=PASSPHRASE)
    restored = target.config_root
    assert (restored / "octoprint_upnp_uuid").read_text().strip() == UUID
    for name in (KEYS, SECRET, "octoprint_upnp_uuid"):
        assert stat.S_IMODE((restored / name).stat().st_mode) == 0o600
    store = web.appkeys.AppKeyStore(restored / KEYS, (restored / SECRET).read_text().strip())
    record = store.lookup(CREATED["key"])
    assert record is not None and record["name"] == "Cura"


def test_plain_restore_leaves_existing_app_keys_alone(root, target):
    (target.config_root / KEYS).write_text('{"version": 1, "keys": []}')
    (target.config_root / SECRET).write_text("t" * 43)
    target.save("default", _config())
    backup.restore(target, backup.export_bytes(root), overwrite=True)
    assert (target.config_root / SECRET).read_text() == "t" * 43
    assert (target.config_root / "octoprint_upnp_uuid").read_text().strip() == UUID


def test_pre_import_archive_keeps_the_replaced_app_keys(root, target):
    (target.config_root / KEYS).write_text('{"version": 1, "keys": []}')
    (target.config_root / SECRET).write_text("t" * 43)
    target.save("default", _config())
    summary = backup.restore(target, backup.export_bytes(root, PASSPHRASE), passphrase=PASSPHRASE, overwrite=True)
    previous = _members(summary["previous_backup"].read_bytes())
    assert previous[SECRET] == b"t" * 43
    assert json.loads(previous[KEYS]) == {"version": 1, "keys": []}
    # Restored by hand (as the error messages suggest), the plain pre-import archive brings back
    # the config and databases; the key store only through ankerctl's own rollback.
    (target.config_root / SECRET).write_text("u" * 43)
    backup.restore(target, summary["previous_backup"].read_bytes(), overwrite=True)
    assert (target.config_root / SECRET).read_text() == "u" * 43


def _tamper(blob, name, data):
    members = _members(blob)
    if data is None:
        members.pop(name)
    else:
        members[name] = data
    manifest = json.loads(members["manifest.json"])
    manifest["files"] = {
        n: __import__("hashlib").sha256(d).hexdigest() for n, d in members.items() if n != "manifest.json"
    }
    members["manifest.json"] = json.dumps(manifest).encode()
    return _rezip(members)


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("octoprint_upnp_uuid", b"not-a-uuid"),
        (KEYS, b"{not json"),
        (KEYS, b'{"keys": "x"}'),
        (SECRET, b""),
        (SECRET, b"x" * 1000),
        (SECRET, b"bad\nsecret"),
        (SECRET, None),  # keys without their secret: useless, refused
    ],
)
def test_bad_octoprint_members_are_refused_and_change_nothing(root, target, name, data):
    plain = backup.decrypt(backup.export_bytes(root, PASSPHRASE), PASSPHRASE)
    with pytest.raises(backup.BackupError):
        backup.restore(target, backup.encrypt(_tamper(plain, name, data), PASSPHRASE), PASSPHRASE)
    assert list(target.config_root.iterdir()) == []


def test_uuid_is_kept_as_written(root, target):
    backup.restore(target, backup.export_bytes(root))
    assert str(uuid.UUID((target.config_root / "octoprint_upnp_uuid").read_text().strip())) == UUID


def test_restore_failure_rolls_the_files_back(root, target, monkeypatch):
    (target.config_root / SECRET).write_text("t" * 43)
    target.save("default", _config())

    def broken_save(name, cfg):
        raise OSError("disk full")

    monkeypatch.setattr(target, "save", broken_save)
    with pytest.raises(backup.BackupError):
        backup.restore(target, backup.export_bytes(root, PASSPHRASE), passphrase=PASSPHRASE, overwrite=True)
    assert (target.config_root / SECRET).read_text() == "t" * 43
    assert not (target.config_root / KEYS).exists()
    assert not (target.config_root / "octoprint_upnp_uuid").exists()


# --- only encrypted archives carry the key store; every record is checked ----------------------------


def _plain_with_secrets(root):
    """A plain archive that carries the key store, as a forged or tampered file could."""
    plain = backup.decrypt(backup.export_bytes(root, PASSPHRASE), PASSPHRASE)
    assert {KEYS, SECRET} <= set(_members(plain))
    return plain


def test_plain_archive_never_installs_the_key_store(root, target, caplog):
    (target.config_root / KEYS).write_text('{"version": 1, "keys": []}')
    (target.config_root / SECRET).write_text("t" * 43)
    target.save("default", _config())
    summary = backup.restore(target, _plain_with_secrets(root), overwrite=True)
    assert (target.config_root / SECRET).read_text() == "t" * 43
    assert json.loads((target.config_root / KEYS).read_text()) == {"version": 1, "keys": []}
    assert set(summary["skipped"]) == {KEYS, SECRET}
    assert "only from an encrypted backup" in caplog.text
    # The UUID is no secret: it still comes along.
    assert (target.config_root / "octoprint_upnp_uuid").read_text().strip() == UUID


def test_plain_archive_into_an_empty_install_installs_no_keys(root, target):
    backup.restore(target, _plain_with_secrets(root))
    assert not (target.config_root / KEYS).exists() and not (target.config_root / SECRET).exists()


def _encrypted_with_store(root, store):
    plain = backup.decrypt(backup.export_bytes(root, PASSPHRASE), PASSPHRASE)
    return backup.encrypt(_tamper(plain, KEYS, json.dumps(store).encode()), PASSPHRASE)


GOOD = {"id": "0a1b2c3d", "name": "Cura", "hash": "ab" * 32, "scopes": ["read", "files"], "source": "manual"}


@pytest.mark.parametrize(
    "bad",
    [
        {**GOOD, "hash": "zz" * 32},
        {**GOOD, "hash": "ab" * 31},
        {**GOOD, "id": "../x"},
        {**GOOD, "id": 7},
        {**GOOD, "scopes": ["read", "admin"]},
        {**GOOD, "scopes": ["files"]},  # read is always granted: a stored set without it was forged
        {**GOOD, "scopes": "read"},
        {**GOOD, "name": ""},
        "not a record",
    ],
)
def test_a_bad_key_record_refuses_the_whole_store(root, target, bad):
    with pytest.raises(backup.BackupError):
        backup.restore(target, _encrypted_with_store(root, {"version": 1, "keys": [GOOD, bad]}), PASSPHRASE)
    assert list(target.config_root.iterdir()) == []


def test_too_many_or_duplicate_keys_are_refused(root, target):
    many = [{**GOOD, "id": f"{i:08x}", "hash": f"{i:064x}"} for i in range(backup.MAX_APP_KEYS + 1)]
    with pytest.raises(backup.BackupError):
        backup.restore(target, _encrypted_with_store(root, {"version": 1, "keys": many}), PASSPHRASE)
    with pytest.raises(backup.BackupError):
        backup.restore(target, _encrypted_with_store(root, {"version": 1, "keys": [GOOD, GOOD]}), PASSPHRASE)
    assert list(target.config_root.iterdir()) == []


def test_good_records_restore(root, target):
    backup.restore(target, _encrypted_with_store(root, {"version": 1, "keys": [GOOD]}), PASSPHRASE)
    assert json.loads((target.config_root / KEYS).read_text())["keys"][0]["id"] == "0a1b2c3d"


def test_backup_rules_match_the_key_store():
    """cli/backup.py checks records without importing the web package; its rules must stay in step."""
    assert backup.APP_KEY_SCOPES == web.appkeys.SCOPES
    assert backup.MAX_APP_KEYS == web.appkeys.MAX_KEYS
    assert backup.MAX_APP_KEY_NAME == web.appkeys.MAX_NAME_LENGTH


# --- a running server takes the restored keys at once -------------------------------------------------


def test_web_restore_reloads_the_running_key_store(tmp_path, monkeypatch):
    """A key revoked in the backup gets 403 right after the restore; a key in it works."""
    import io

    from test_web_backup import IMPORT, _auth, backup_web

    from web import app

    with backup_web(tmp_path) as env:
        (env.root / SECRET).write_text("s" * 43 + "\n")
        live = web.appkeys.AppKeyStore(env.root / KEYS, "s" * 43)
        _kept_record, kept = live.create("Kept", ["read"], "manual")
        blob = backup.export_bytes(env.root, PASSPHRASE)  # the backup: "Kept" only
        _revoked_record, revoked = live.create("Revoked", ["read"], "manual")
        monkeypatch.setattr(app, "appkeys", live, raising=False)
        client = env.client
        assert client.get("/api/currentuser", headers={"X-Api-Key": revoked}).status_code == 200

        resp = client.post(
            IMPORT,
            data={"backup_file": (io.BytesIO(blob), "b.ankerctl"), "passphrase": PASSPHRASE, "confirm_overwrite": "1"},
            headers=_auth(),
            content_type="multipart/form-data",
        )
        assert resp.status_code == 200, resp.get_json()
        assert client.get("/api/currentuser", headers={"X-Api-Key": revoked}).status_code == 403
        assert client.get("/api/currentuser", headers={"X-Api-Key": kept}).status_code == 200
        assert "Restored 1 OctoPrint application key" in resp.get_json()["app_keys_notice"]


def test_restored_keys_are_listed_in_the_log_and_summary(root, target, caplog):
    """Importing trusts the archive's keys; the restore says which ones it installed (no secret)."""
    import logging

    with caplog.at_level(logging.WARNING, logger="cli.backup"):
        summary = backup.restore(target, backup.export_bytes(root, PASSPHRASE), passphrase=PASSPHRASE)
    record = json.loads((root / KEYS).read_text())["keys"][0]
    assert summary["app_keys"] == [{"id": record["id"], "name": "Cura"}]
    assert "Restored 1 OctoPrint application key" in summary["app_keys_notice"]
    assert f"{record['id']} (Cura)" in summary["app_keys_notice"]
    assert "Setup -> OctoPrint Apps" in summary["app_keys_notice"]
    assert summary["app_keys_notice"] in caplog.text
    assert record["hash"] not in caplog.text and "s" * 43 not in caplog.text


def test_no_key_notice_without_keys(root, target):
    summary = backup.restore(target, backup.export_bytes(root))
    assert summary["app_keys"] == [] and summary["app_keys_notice"] is None


def test_a_key_use_during_the_restore_cannot_write_the_old_keys_back(tmp_path, monkeypatch):
    """Codex review: an OctoPrint client's touch() between the file replacement and the reload
    used to persist the old in-memory records over the restored store."""
    import io
    import threading

    from test_web_backup import IMPORT, _auth, backup_web

    from web import app

    with backup_web(tmp_path) as env:
        (env.root / SECRET).write_text("s" * 43 + "\n")
        live = web.appkeys.AppKeyStore(env.root / KEYS, "s" * 43)
        live.create("Kept", ["read"], "manual")
        blob = backup.export_bytes(env.root, PASSPHRASE)
        revoked_record, revoked = live.create("Revoked", ["read"], "manual")
        monkeypatch.setattr(app, "appkeys", live, raising=False)
        real_restore = backup.restore
        racers = []

        def restore_then_race(*args, **kwargs):
            summary = real_restore(*args, **kwargs)
            racer = threading.Thread(target=live.touch, args=(revoked_record["id"], "192.0.2.7"))
            racer.start()
            racer.join(0.3)  # blocked until the reload: the store is held across restore and reload
            racers.append(racer)
            return summary

        monkeypatch.setattr(backup, "restore", restore_then_race)
        resp = env.client.post(
            IMPORT,
            data={"backup_file": (io.BytesIO(blob), "b.ankerctl"), "passphrase": PASSPHRASE, "confirm_overwrite": "1"},
            headers=_auth(),
            content_type="multipart/form-data",
        )
        assert resp.status_code == 200, resp.get_json()
        racers[0].join(5)
        stored = json.loads((env.root / KEYS).read_text())["keys"]
        assert [rec["name"] for rec in stored] == ["Kept"]
        assert env.client.get("/api/currentuser", headers={"X-Api-Key": revoked}).status_code == 403


def test_a_key_created_during_a_reload_uses_the_new_secret(tmp_path):
    """Codex review: create() hashed outside the lock, so a key made while a restore held the store
    could carry the old secret's hash and fail at once."""
    import threading

    (tmp_path / SECRET).write_text("n" * 43)
    store = web.appkeys.AppKeyStore(tmp_path / KEYS, "o" * 43)
    made = {}
    with store.held():
        worker = threading.Thread(target=lambda: made.update(key=store.create("App", ["read"], "manual")[1]))
        worker.start()
        worker.join(0.3)
        store.reload(tmp_path / SECRET)
    worker.join(5)
    assert store.lookup(made["key"]) is not None
