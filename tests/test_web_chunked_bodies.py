"""Chunked bodies (no Content-Length) cannot bypass the backup endpoints' size limits."""

import io

import pytest
import werkzeug.wrappers.request
from test_web_backup import EXPORT, IMPORT, _auth, backup_web
from test_web_manual_config import MANUAL


@pytest.fixture
def web(tmp_path):
    with backup_web(tmp_path) as env:
        yield env


def _chunked(client, url, body, content_type):
    return client.post(
        url,
        input_stream=io.BytesIO(body),
        headers={**_auth(), "Content-Type": content_type, "Transfer-Encoding": "chunked"},
    )


@pytest.fixture
def no_parsing(monkeypatch):
    for attr in ("form", "files"):
        monkeypatch.setattr(werkzeug.wrappers.request.Request, attr, property(lambda self: pytest.fail("body parsed")))


@pytest.mark.parametrize("url", [EXPORT, MANUAL])
def test_chunked_small_form_is_refused_unparsed(web, no_parsing, url):
    body = b"passphrase=" + b"x" * (200 * 1024)
    resp = _chunked(web.client, url, body, "application/x-www-form-urlencoded")
    assert resp.status_code == 413


def test_chunked_import_is_refused_unparsed(web, no_parsing):
    resp = _chunked(web.client, IMPORT, b"--b\r\n" + b"x" * 1024, "multipart/form-data; boundary=b")
    assert resp.status_code == 413


def test_request_limit_is_set_before_the_form_is_read(web, monkeypatch):
    """Defense in depth: Werkzeug itself enforces the per-request limit while reading."""
    import web as web_module

    seen = {}
    real = web_module.routes.config._small_form_too_large

    def spy():
        result = real()
        from flask import request

        seen["limit"] = request.max_content_length
        return result

    monkeypatch.setattr(web_module.routes.config, "_small_form_too_large", spy)
    web.client.post(EXPORT, data={"passphrase": "x" * 12}, headers=_auth())
    assert seen["limit"] == web_module.routes.config._SMALL_FORM_MAX_BYTES
