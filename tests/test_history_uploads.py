"""Uploads in the print archive without a print (T-09.3-03, ADR 0013: every upload is archived)."""

import os
import sqlite3
import time
from datetime import UTC, datetime, timedelta

import pytest

from web.service.history import PrintHistory

GCODE = b";TIME:60\nG28\n"


@pytest.fixture
def history(tmp_path, monkeypatch):
    monkeypatch.delenv("PRINT_HISTORY_MAX_ARCHIVE_MB", raising=False)
    h = PrintHistory(db_path=str(tmp_path / "history.db"), printer_index=0)
    yield h
    h.close()


def upload(h, name, data=GCODE):
    info = h.archive_upload(name, data)
    h.record_upload(name, **info)
    return info["archive_relpath"]


def age(path, seconds):
    old = time.time() - seconds
    os.utime(path, (old, old))


def test_upload_without_print_is_listed(history):
    relpath = upload(history, "cube.gcode")
    items = history.list_archived_files(printer_index=0)
    assert [(i["relpath"], i["filename"], i["size"]) for i in items] == [(relpath, "cube.gcode", len(GCODE))]
    assert items[0]["started_at"]
    assert history.archived_file(relpath, printer_index=0)["filename"] == "cube.gcode"
    # Not a print: the history page stays empty.
    assert history.get_history(printer_index=0) == []


def test_upload_listed_once_after_it_prints(history):
    relpath = upload(history, "cube.gcode")
    history.record_start("cube.gcode", task_id="t1", archive_relpath=relpath, archive_size=len(GCODE))
    assert [i["relpath"] for i in history.list_archived_files(printer_index=0)] == [relpath]


def test_uploads_are_scoped_to_their_printer(tmp_path, history):
    other = PrintHistory(db_path=str(tmp_path / "history.db"), printer_index=1)
    try:
        mine, theirs = upload(history, "a.gcode"), upload(other, "b.gcode")
        assert [i["relpath"] for i in history.list_archived_files(printer_index=0)] == [mine]
        assert [i["relpath"] for i in history.list_archived_files(printer_index=1)] == [theirs]
        assert history.archived_file(theirs, printer_index=0) is None
    finally:
        other.close()


def test_upload_survives_the_unreferenced_sweep(history):
    relpath = upload(history, "cube.gcode")
    age(history.archived_file_path(relpath), 2 * 3600)
    history.record_start("other.gcode", task_id="t2")  # any print start runs the sweep
    history._prune_locked()
    assert history.archived_file_path(relpath)


def test_quota_evicts_the_oldest_upload_first(tmp_path, monkeypatch):
    monkeypatch.setenv("PRINT_HISTORY_MAX_ARCHIVE_MB", "1")
    h = PrintHistory(db_path=str(tmp_path / "history.db"), printer_index=0)
    try:
        chunk = b";" + b"x" * (400 * 1024)
        first = upload(h, "first.gcode", chunk)
        time.sleep(0.01)
        second = upload(h, "second.gcode", chunk)
        time.sleep(0.01)
        third = upload(h, "third.gcode", chunk)
        h._prune_locked()
        listed = [i["relpath"] for i in h.list_archived_files(printer_index=0)]
        assert listed == [third, second]
        assert h.archived_file_path(first) is None
        assert not os.path.exists(os.path.join(h.archive_dir, first))
    finally:
        h.close()


def test_quota_keeps_the_archive_of_a_running_print(tmp_path, monkeypatch):
    monkeypatch.setenv("PRINT_HISTORY_MAX_ARCHIVE_MB", "1")
    h = PrintHistory(db_path=str(tmp_path / "history.db"), printer_index=0)
    try:
        chunk = b";" + b"x" * (600 * 1024)
        printing = upload(h, "printing.gcode", chunk)
        h.record_start("printing.gcode", task_id="t1", archive_relpath=printing, archive_size=len(chunk))
        time.sleep(0.01)
        newer = upload(h, "newer.gcode", chunk)
        h._prune_locked()
        assert h.archived_file_path(printing)
        assert h.archived_file_path(newer) is None
    finally:
        h.close()


def test_retention_drops_old_uploads(tmp_path, monkeypatch):
    monkeypatch.setenv("PRINT_HISTORY_RETENTION_DAYS", "1")
    h = PrintHistory(db_path=str(tmp_path / "history.db"), printer_index=0)
    try:
        old = upload(h, "old.gcode")
        fresh = upload(h, "fresh.gcode")
        stale = (datetime.now(UTC).replace(tzinfo=None) - timedelta(days=3)).isoformat()
        with sqlite3.connect(tmp_path / "history.db") as conn:
            conn.execute("UPDATE archived_uploads SET uploaded_at=? WHERE archive_relpath=?", (stale, old))
        age(os.path.join(h.archive_dir, old), 2 * 3600)
        h._prune_locked()
        assert [i["relpath"] for i in h.list_archived_files(printer_index=0)] == [fresh]
        assert not os.path.exists(os.path.join(h.archive_dir, old))
    finally:
        h.close()


def test_max_entries_bounds_uploads(tmp_path, monkeypatch):
    monkeypatch.setenv("PRINT_HISTORY_MAX_ENTRIES", "2")
    h = PrintHistory(db_path=str(tmp_path / "history.db"), printer_index=0)
    try:
        names = [upload(h, f"{n}.gcode") for n in range(4)]
        h._prune_locked()
        assert {i["relpath"] for i in h.list_archived_files(printer_index=0)} == set(names[2:])
    finally:
        h.close()


def test_delete_an_upload(history):
    relpath = upload(history, "cube.gcode")
    assert history.delete_archived_file(relpath, printer_index=0) == "deleted"
    assert history.list_archived_files(printer_index=0) == []
    assert not os.path.exists(os.path.join(history.archive_dir, relpath))
    assert history.delete_archived_file(relpath, printer_index=0) == "missing"


def test_delete_a_printed_file_keeps_the_history_row(history):
    relpath = upload(history, "cube.gcode")
    entry_id = history.record_start("cube.gcode", task_id="t1", archive_relpath=relpath, archive_size=5)
    history.record_finish("cube.gcode", task_id="t1")
    assert history.delete_archived_file(relpath, printer_index=0) == "deleted"
    entry = history.get_entry(entry_id)
    assert entry is not None and not entry["archive_available"]
    assert not os.path.exists(os.path.join(history.archive_dir, relpath))


def test_delete_refuses_the_file_of_a_running_print(history):
    relpath = upload(history, "cube.gcode")
    history.record_start("cube.gcode", task_id="t1", archive_relpath=relpath, archive_size=5)
    assert history.delete_archived_file(relpath, printer_index=0) == "busy"
    assert history.archived_file_path(relpath)


def test_delete_is_scoped_and_refuses_odd_names(tmp_path, history):
    other = PrintHistory(db_path=str(tmp_path / "history.db"), printer_index=1)
    try:
        theirs = upload(other, "b.gcode")
        assert history.delete_archived_file(theirs, printer_index=0) == "missing"
        assert other.archived_file_path(theirs)
    finally:
        other.close()
    for name in ("../history.db", "/etc/passwd", "", ".hidden"):
        assert history.delete_archived_file(name, printer_index=0) == "missing"


def test_deleting_history_keeps_an_uploaded_file(history):
    relpath = upload(history, "cube.gcode")
    entry_id = history.record_start("cube.gcode", task_id="t1", archive_relpath=relpath, archive_size=5)
    history.record_finish("cube.gcode", task_id="t1")
    assert history.delete_entries([entry_id]) == 1
    assert history.archived_file_path(relpath)


def test_clearing_history_keeps_uploads(history):
    relpath = upload(history, "cube.gcode")
    printed = upload(history, "printed.gcode")
    history.record_start("printed.gcode", task_id="t1", archive_relpath=printed, archive_size=5)
    history.record_finish("printed.gcode", task_id="t1")
    history.clear()
    assert history.get_history() == []
    assert history.archived_file_path(relpath)
    assert history.archived_file_path(printed)  # it was uploaded too, so it stays a file


def test_clearing_history_without_uploads_still_empties_the_archive(history):
    info = history.archive_upload("cube.gcode", GCODE)
    history.record_start("cube.gcode", task_id="t1", **info)
    history.record_finish("cube.gcode", task_id="t1")
    history.clear()
    assert not os.path.isdir(history.archive_dir) or os.listdir(history.archive_dir) == []


def test_quota_keeps_the_file_of_a_print_that_is_starting(tmp_path, monkeypatch):
    """An upload with print=true has no history row until the printer reports the start; its
    archive must survive a prune in between (the upload row is marked as print-requested)."""
    monkeypatch.setenv("PRINT_HISTORY_MAX_ARCHIVE_MB", "1")
    h = PrintHistory(db_path=str(tmp_path / "history.db"), printer_index=0)
    try:
        chunk = b";" + b"x" * (1200 * 1024)
        info = h.archive_upload("big.gcode", chunk)
        h.record_upload("big.gcode", print_requested=True, **info)
        h._prune_locked()
        assert h.archived_file_path(info["archive_relpath"])
        # Once that window has passed without a start, the quota applies again.
        stale = (datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=2)).isoformat()
        with sqlite3.connect(tmp_path / "history.db") as conn:
            conn.execute("UPDATE archived_uploads SET uploaded_at=?", (stale,))
        h._prune_locked()
        assert h.archived_file_path(info["archive_relpath"]) is None
    finally:
        h.close()
