"""Web API backup export and restore (T-03.2-02, T-03.2-03)."""

import contextlib
import io
import logging
from types import SimpleNamespace

import pytest
from test_config_backup import MQTT_KEY, P2P_KEY, PASSPHRASE, _config
from test_security_validation import API_KEY, _install_security_state, _restore_security_state

import cli.backup as backup
from cli.config import AnkerConfigManager
from cli.model import Account, Config, Printer
from web import app

EXPORT = "/api/ankerctl/config/export"
IMPORT = "/api/ankerctl/config/import"


@contextlib.contextmanager
def backup_web(tmp_path):
    """The app with a saved config and the API key set; shared by the backup test modules."""
    state = _install_security_state(tmp_path)
    root = tmp_path / "cfg"
    root.mkdir()
    manager = AnkerConfigManager(SimpleNamespace(user_config_path=root), classes=(Config, Account, Printer))
    manager.save("default", _config())
    app.config["config"] = manager
    try:
        yield SimpleNamespace(manager=manager, root=root, client=app.test_client())
    finally:
        _restore_security_state(*state)


@pytest.fixture
def web(tmp_path):
    with backup_web(tmp_path) as env:
        yield env


def _auth():
    return {"X-Api-Key": API_KEY}


def _secret_free(body):
    return MQTT_KEY.hex().encode() not in body and P2P_KEY.encode() not in body and PASSPHRASE.encode() not in body


def _export(web):
    return web.client.post(EXPORT, data={"passphrase": PASSPHRASE}, headers=_auth())


def test_export_requires_authentication(web):
    assert web.client.post(EXPORT, data={"passphrase": PASSPHRASE}).status_code == 401


def test_export_from_a_foreign_origin_is_refused(web):
    web.client.get(f"/?apikey={API_KEY}")  # browser session
    resp = web.client.post(EXPORT, data={"passphrase": PASSPHRASE}, headers={"Origin": "https://evil.example"})
    assert resp.status_code == 403


def test_export_is_refused_while_no_api_key_is_configured(web):
    app.config["api_key"] = None
    resp = web.client.post(EXPORT, data={"passphrase": PASSPHRASE})
    assert resp.status_code == 403
    assert "API key" in resp.get_json()["error"]


def test_export_requires_a_passphrase(web):
    resp = web.client.post(EXPORT, data={"passphrase": "short"}, headers=_auth())
    assert resp.status_code == 400
    assert web.client.post(EXPORT, data={"passphrase": ""}, headers=_auth()).status_code == 400


def test_export_returns_an_encrypted_attachment(web, caplog):
    with caplog.at_level(logging.DEBUG):
        resp = _export(web)
    assert resp.status_code == 200
    assert "attachment" in resp.headers["Content-Disposition"]
    assert "no-store" in resp.headers["Cache-Control"]
    assert backup.is_encrypted(resp.data)
    assert backup.read_archive(resp.data, PASSPHRASE)["default.json"]
    assert _secret_free(resp.data)
    assert _secret_free(caplog.text.encode())


def _post_import(web, blob, **form):
    data = {"backup_file": (io.BytesIO(blob), "backup.ankerctl"), **form}
    return web.client.post(IMPORT, data=data, headers=_auth(), content_type="multipart/form-data")


def test_import_holds_the_restore_lock_until_the_databases_are_reopened(web, monkeypatch):
    """Another import or manual save must not rewrite the files while they are re-opened."""
    import web as web_module

    seen = []
    monkeypatch.setattr(
        web_module.lifecycle,
        "_reinit_databases",
        lambda: seen.append(web_module.routes.config._backup_crypto_lock.locked()) or [],
    )
    blob = _export(web).data
    resp = _post_import(web, blob, passphrase=PASSPHRASE, confirm_overwrite="1")
    assert resp.status_code == 200, resp.get_json()
    assert seen == [True]
    assert not web_module.routes.config._backup_crypto_lock.locked()


def test_import_requires_authentication(web):
    data = {"backup_file": (io.BytesIO(b"x"), "b")}
    assert web.client.post(IMPORT, data=data, content_type="multipart/form-data").status_code == 401


def test_import_needs_confirmation_then_restores_and_keeps_old_config(web, caplog):
    blob = _export(web).data
    with web.manager.modify() as cfg:
        cfg.printers[0].name = "changed"

    resp = _post_import(web, blob, passphrase=PASSPHRASE)
    assert resp.status_code == 409
    assert resp.get_json()["confirm_required"] is True
    with web.manager.open() as cfg:
        assert cfg.printers[0].name == "changed"

    with caplog.at_level(logging.DEBUG):
        resp = _post_import(web, blob, passphrase=PASSPHRASE, confirm_overwrite="1")
    assert resp.status_code == 200, resp.get_json()
    assert "/api/ankerctl/server/reload" in resp.get_json()["redirect"]
    assert _secret_free(resp.data)
    assert _secret_free(caplog.text.encode())
    with web.manager.open() as cfg:
        assert cfg.printers[0].name == "M5"
    assert len(list((web.root / "backups").iterdir())) == 1


def test_import_wrong_passphrase_is_a_clean_error(web):
    blob = _export(web).data
    resp = _post_import(web, blob, passphrase="not the passphrase", confirm_overwrite="1")
    assert resp.status_code == 400
    assert "passphrase" in resp.get_json()["error"]


def test_import_rejects_missing_file_and_oversized_body(web):
    no_file = web.client.post(IMPORT, data={"passphrase": "x"}, headers=_auth(), content_type="multipart/form-data")
    assert no_file.status_code == 400
    big = b"0" * (backup.MAX_ARCHIVE_BYTES + 128 * 1024)
    assert _post_import(web, big).status_code == 413


def test_setup_tab_has_backup_controls(web):
    web.client.get(f"/?apikey={API_KEY}")
    html = web.client.get("/").get_data(as_text=True)
    assert 'id="config-export-form"' in html
    assert 'id="config-import-form"' in html


def test_concurrent_import_gets_429(web):
    import web as web_module

    blob = _export(web).data
    assert web_module.routes.config._backup_crypto_lock.acquire(blocking=False)
    try:
        resp = _post_import(web, blob, passphrase=PASSPHRASE, confirm_overwrite="1")
        busy_export = _export(web)
    finally:
        web_module.routes.config._backup_crypto_lock.release()
    assert resp.status_code == 429
    assert busy_export.status_code == 429
    assert _post_import(web, blob, passphrase=PASSPHRASE, confirm_overwrite="1").status_code == 200
