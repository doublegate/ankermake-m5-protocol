"""Every upload is archived and kept as a file (T-09.3-03, ADR 0013), printed or not."""

from types import SimpleNamespace

import pytest

from web import app
from web.service.filetransfer import FileTransferService
from web.service.history import PrintHistory

GCODE = b";TIME:600\nG28\nG1 X10\n"


class _NullCtx:
    def __enter__(self):
        return None

    def __exit__(self, *exc):
        return False


@pytest.fixture
def svc(monkeypatch, tmp_path):
    history = PrintHistory(db_path=str(tmp_path / "history.db"), printer_index=0)
    pending = []
    mqtt = SimpleNamespace(
        history=history,
        set_gcode_layer_count=lambda n: None,
        set_gcode_filament_info=lambda **k: None,
        mark_pending_print_start=lambda name, archive_info=None: pending.append((name, archive_info)),
    )

    class _Borrow:
        def __enter__(self):
            return mqtt

        def __exit__(self, *exc):
            return False

    sent = []
    service = object.__new__(FileTransferService)
    service.PROGRESS_INTERVAL = 0.0
    service._notify_upload = lambda payload: None
    service._notify_apprise_upload = lambda *a, **k: None
    service.fail = False

    def fake_send(api, fui, payload, **kwargs):
        if service.fail:
            raise ConnectionError("transfer broke")
        sent.append(fui.name)

    monkeypatch.setattr("web.runtime.borrow_mqtt", lambda idx=None: _Borrow())
    monkeypatch.setattr(
        "web.service.filetransfer.cli.pppp.pppp_open",
        lambda *a, **k: SimpleNamespace(aabb_request=lambda *a, **k: None, stop=lambda timeout=None: True),
    )
    monkeypatch.setattr("web.service.filetransfer.cli.pppp.pppp_send_file", fake_send)
    monkeypatch.setitem(app.config, "config", SimpleNamespace(open=lambda: _NullCtx()))
    monkeypatch.setitem(app.config, "pppp_dump", None)
    monkeypatch.setitem(app.config, "printer_index", 0)
    yield SimpleNamespace(service=service, history=history, sent=sent, pending=pending)
    history.close()


def test_upload_only_is_archived_and_listed(svc):
    info = svc.service.send_bytes(GCODE, "cube.gcode", "t", start_print=False, printer_index=0)
    assert info and info["archive_size"] == len(GCODE)
    items = svc.history.list_archived_files(printer_index=0)
    assert [(i["relpath"], i["filename"]) for i in items] == [(info["archive_relpath"], "cube.gcode")]
    assert svc.pending == []


def test_printed_upload_is_archived_once_and_marked_pending(svc):
    info = svc.service.send_bytes(GCODE, "cube.gcode", "t", start_print=True, printer_index=0)
    assert svc.pending == [("cube.gcode", info)]
    assert [i["relpath"] for i in svc.history.list_archived_files(printer_index=0)] == [info["archive_relpath"]]


def test_reprint_is_not_archived_again(svc):
    first = svc.service.send_bytes(GCODE, "cube.gcode", "t", start_print=False, printer_index=0)
    again = svc.service.send_bytes(GCODE, "cube.gcode", "t", start_print=True, printer_index=0, archive_info=first)
    assert again == first
    assert len(svc.history.list_archived_files(printer_index=0)) == 1


def test_failed_transfer_is_not_listed(svc):
    svc.service.fail = True
    with pytest.raises(ConnectionError):
        svc.service.send_bytes(GCODE, "cube.gcode", "t", start_print=False, printer_index=0)
    assert svc.history.list_archived_files(printer_index=0) == []


def test_upload_still_goes_out_when_archiving_fails(svc, monkeypatch):
    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(svc.history, "archive_upload", full)
    assert svc.service.send_bytes(GCODE, "cube.gcode", "t", start_print=False, printer_index=0) is None
    assert svc.sent == ["cube.gcode"]


def test_printed_upload_is_marked_print_requested(svc, tmp_path):
    import sqlite3

    svc.service.send_bytes(GCODE, "a.gcode", "t", start_print=False, printer_index=0)
    svc.service.send_bytes(GCODE, "b.gcode", "t", start_print=True, printer_index=0)
    with sqlite3.connect(tmp_path / "history.db") as conn:
        rows = dict(conn.execute("SELECT filename, print_requested_at IS NOT NULL FROM archived_uploads").fetchall())
    assert rows == {"a.gcode": 0, "b.gcode": 1}


def test_starting_an_archived_file_marks_it_pending(svc):
    first = svc.service.send_bytes(GCODE, "cube.gcode", "t", start_print=False, printer_index=0)
    svc.service.send_bytes(GCODE, "cube.gcode", "t", start_print=True, printer_index=0, archive_info=first)
    assert svc.history.delete_archived_file(first["archive_relpath"], printer_index=0) == "busy"


@pytest.mark.parametrize("fail_in", ["open", "send"])
def test_a_start_that_never_reached_the_printer_is_not_pending(svc, monkeypatch, fail_in):
    first = svc.service.send_bytes(GCODE, "cube.gcode", "t", start_print=False, printer_index=0)
    if fail_in == "open":

        def offline(*args, **kwargs):
            raise OSError("printer offline")

        monkeypatch.setattr("web.service.filetransfer.cli.pppp.pppp_open", offline)
    else:
        svc.service.fail = True
    with pytest.raises(ConnectionError):
        svc.service.send_bytes(GCODE, "cube.gcode", "t", start_print=True, printer_index=0, archive_info=first)
    assert svc.history.delete_archived_file(first["archive_relpath"], printer_index=0) == "deleted"
