"""The backup endpoints never raise the request limit above the operator's UPLOAD_MAX_MB."""

import pytest
from test_web_backup import EXPORT, PASSPHRASE, _auth, _export, _post_import, backup_web

from web import app


@pytest.fixture
def web(tmp_path):
    with backup_web(tmp_path) as env:
        yield env


@pytest.fixture
def low_upload_limit():
    saved = app.config.get("MAX_CONTENT_LENGTH")
    yield lambda value: app.config.__setitem__("MAX_CONTENT_LENGTH", value)
    app.config["MAX_CONTENT_LENGTH"] = saved


def test_import_respects_a_lower_operator_limit(web, low_upload_limit):
    blob = _export(web).data
    assert len(blob) > 1024
    low_upload_limit(1024)
    resp = _post_import(web, blob, passphrase=PASSPHRASE, confirm_overwrite="1")
    assert resp.status_code == 413


def test_small_form_respects_a_lower_operator_limit(web, low_upload_limit):
    low_upload_limit(16)
    resp = web.client.post(EXPORT, data={"passphrase": PASSPHRASE}, headers=_auth())
    assert resp.status_code == 413
