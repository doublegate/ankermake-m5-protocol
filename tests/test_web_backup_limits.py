"""Web backup/manual endpoints: lock before parsing, body limits, no session for key clients."""

import io

import pytest
import werkzeug.wrappers.request
from test_web_backup import EXPORT, IMPORT, PASSPHRASE, _auth, _export, _post_import, backup_web
from test_web_manual_config import FORM, MANUAL

import cli.backup as backup
import web as web_module


@pytest.fixture
def web(tmp_path):
    with backup_web(tmp_path) as env:
        yield env


PAD = "x" * (70 * 1024)


def test_import_takes_the_lock_before_parsing_the_upload(web, monkeypatch):
    blob = _export(web).data
    monkeypatch.setattr(
        werkzeug.wrappers.request.Request,
        "files",
        property(lambda self: pytest.fail("request.files parsed while busy")),
    )
    assert web_module.routes.config._backup_crypto_lock.acquire(blocking=False)
    try:
        resp = _post_import(web, blob, passphrase=PASSPHRASE, confirm_overwrite="1")
    finally:
        web_module.routes.config._backup_crypto_lock.release()
    assert resp.status_code == 429


def test_import_just_above_the_archive_limit_is_413(web, monkeypatch):
    monkeypatch.setattr(backup, "MAX_ARCHIVE_BYTES", 1024)
    resp = _post_import(web, b"0" * 2048)  # under limit + 64 KiB multipart allowance
    assert resp.status_code == 413


def test_export_body_above_64k_is_413(web):
    resp = web.client.post(EXPORT, data={"passphrase": PASSPHRASE, "pad": PAD}, headers=_auth())
    assert resp.status_code == 413


def test_manual_body_above_64k_is_413(web):
    resp = web.client.post(MANUAL, data={**FORM, "pad": PAD}, headers=_auth())
    assert resp.status_code == 413


def test_manual_is_serialised_with_the_backup_lock(web):
    assert web_module.routes.config._backup_crypto_lock.acquire(blocking=False)
    try:
        resp = web.client.post(MANUAL, data={**FORM, "confirm_overwrite": "1"}, headers=_auth())
    finally:
        web_module.routes.config._backup_crypto_lock.release()
    assert resp.status_code == 429


def _session_is_authenticated(client):
    # A key-less write must fail unless a session was minted.
    return client.post(EXPORT, data={"passphrase": PASSPHRASE}).status_code != 401


def test_import_with_x_api_key_mints_no_session(web):
    blob = _export(web).data
    assert _post_import(web, blob, passphrase=PASSPHRASE, confirm_overwrite="1").status_code == 200
    assert not _session_is_authenticated(web.client)


def test_import_with_url_key_mints_no_session(web):
    blob = _export(web).data
    data = {"backup_file": (io.BytesIO(blob), "b"), "passphrase": PASSPHRASE, "confirm_overwrite": "1"}
    resp = web.client.post(
        f"{IMPORT}?apikey={web_module.app.config['api_key']}", data=data, content_type="multipart/form-data"
    )
    assert resp.status_code == 200
    assert not _session_is_authenticated(web.client)


def test_manual_with_x_api_key_mints_no_session(web):
    resp = web.client.post(MANUAL, data={**FORM, "confirm_overwrite": "1"}, headers=_auth())
    assert resp.status_code == 200
    assert not _session_is_authenticated(web.client)


def test_browser_session_still_works_for_import(web):
    blob = _export(web).data
    web.client.get(f"/?apikey={web_module.app.config['api_key']}")  # browser sign-in
    data = {"backup_file": (io.BytesIO(blob), "b"), "passphrase": PASSPHRASE, "confirm_overwrite": "1"}
    resp = web.client.post(IMPORT, data=data, content_type="multipart/form-data")
    assert resp.status_code == 200
    assert _session_is_authenticated(web.client)
