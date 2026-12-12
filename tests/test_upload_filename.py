"""An upload without a usable file name is refused by the route (T-07.6-05).

Before, the route passed the upload on and FileUploadInfo.from_data built the name: a part with
an empty file name went to the printer as a file called "" (or one that sanitizes to nothing,
such as ".."), and a request without a file part failed with werkzeug's HTML 400 page.
"""

import contextlib
import io
from types import SimpleNamespace

import pytest
from test_security_validation import API_KEY, _install_security_state, _restore_security_state

import web
import web.service.filetransfer as filetransfer
from web import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    state = _install_security_state(tmp_path)
    sent = []

    class Transfer:
        def send_file(self, fd, *args, **kwargs):
            sent.append(fd.filename)

    @contextlib.contextmanager
    def borrow(name, *args, **kwargs):
        yield Transfer()

    @contextlib.contextmanager
    def no_mqtt(*args, **kwargs):
        yield None

    app.svc = SimpleNamespace(svcs={}, borrow=borrow)
    monkeypatch.setattr(filetransfer.runtime, "borrow_mqtt", no_mqtt)
    monkeypatch.setattr(web.runtime, "borrow_mqtt", no_mqtt)
    try:
        yield app.test_client(), sent
    finally:
        _restore_security_state(*state)


def _post(client, data):
    return client.post(
        "/api/files/local",
        headers={"X-Api-Key": API_KEY},
        data=data,
        content_type="multipart/form-data",
    )


@pytest.mark.parametrize("filename", ["", "..", "/"])
def test_an_upload_without_a_file_name_is_refused(client, filename):
    client, sent = client

    resp = _post(client, {"file": (io.BytesIO(b"G28\n"), filename), "print": "false"})

    assert resp.status_code == 400
    assert resp.get_json() == {"error": "The upload has no file name"}
    assert sent == []


def test_a_request_without_a_file_is_refused(client):
    client, sent = client

    resp = _post(client, {"print": "false"})

    assert resp.status_code == 400
    assert resp.get_json() == {"error": "The upload has no file"}
    assert sent == []


def test_an_upload_with_a_file_name_is_sent(client):
    client, sent = client

    resp = _post(client, {"file": (io.BytesIO(b"G28\n"), "part.gcode"), "print": "false"})

    assert resp.status_code == 200
    assert sent == ["part.gcode"]
