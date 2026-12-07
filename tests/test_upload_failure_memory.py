"""A failed transfer releases the upload buffer at once (T-05.2-05).

Measured on the Pi with 1.11.2: after a 45 MiB upload that could not reach the printer, the
service kept ~45 MB until the next request. The upload route answered the error from inside
its `except` block, so its frame kept the exception, whose traceback led back to that frame
and on to the frames holding the payload: a reference cycle only the garbage collector breaks.
"""

import contextlib
import gc
import io
import tracemalloc
from types import SimpleNamespace

import pytest
from test_security_validation import API_KEY, _install_security_state, _restore_security_state

import web
import web.service.filetransfer as filetransfer
from web import app
from web.service.filetransfer import FileTransferService

PAYLOAD_MB = 2  # small enough to keep tracemalloc quick, large against the bound below


@pytest.fixture
def client(tmp_path, monkeypatch):
    state = _install_security_state(tmp_path)
    service = object.__new__(FileTransferService)
    service.PROGRESS_INTERVAL = 0.0
    service._notify_upload = lambda payload: None

    @contextlib.contextmanager
    def borrow(name, *args, **kwargs):
        yield service

    @contextlib.contextmanager
    def no_mqtt(*args, **kwargs):
        yield None

    app.svc = SimpleNamespace(svcs={}, borrow=borrow)
    monkeypatch.setattr(filetransfer, "borrow_mqtt", no_mqtt)
    monkeypatch.setattr(web, "borrow_mqtt", no_mqtt)
    monkeypatch.setattr(filetransfer, "reserve_session", lambda index: contextlib.nullcontext())
    monkeypatch.setitem(app.config, "pppp_dump", None)
    try:
        yield app.test_client()
    finally:
        _restore_security_state(*state)


def _offline(*args, **kwargs):
    raise OSError("printer offline")


@pytest.mark.parametrize("fail_in", ["open", "transfer"])
def test_a_failed_upload_keeps_no_copy_of_the_file(client, monkeypatch, fail_in):
    if fail_in == "open":
        monkeypatch.setattr(filetransfer.cli.pppp, "pppp_open", _offline)
    else:
        monkeypatch.setattr(
            filetransfer.cli.pppp, "pppp_open", lambda *a, **k: SimpleNamespace(stop=lambda timeout=None: True)
        )
        monkeypatch.setattr(filetransfer.cli.pppp, "pppp_send_file", _offline)

    body = b"G1 X1 Y1\n" * (PAYLOAD_MB * 1024 * 1024 // 9)
    gc.collect()
    gc.disable()  # the buffer must be freed without the cycle collector
    try:
        tracemalloc.start()
        base = tracemalloc.get_traced_memory()[0]
        resp = client.post(
            "/api/files/local",
            headers={"X-Api-Key": API_KEY},
            data={"file": (io.BytesIO(body), "part.gcode"), "print": "false"},
            content_type="multipart/form-data",
        )
        status = resp.status_code
        text = resp.get_data(as_text=True)
        resp.close()
        del resp, body
        held = tracemalloc.get_traced_memory()[0] - base
    finally:
        tracemalloc.stop()
        gc.enable()
    assert status == 503
    assert "Cannot connect to printer" in text
    assert held < PAYLOAD_MB * 1024 * 1024 / 4, f"{held / 1e6:.1f} MB still held"
