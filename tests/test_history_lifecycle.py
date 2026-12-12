"""Print history state transitions on a real SQLite file shared by several printers (T-06.4-01)."""

import pytest

from web.service.history import PrintHistory


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "history.db")


def _status(history, entry_id):
    entry = history.get_entry(entry_id)
    return entry["status"], entry["printer_index"]


def test_a_printer_claims_a_legacy_row_by_task_id_when_it_finishes(db):
    legacy = PrintHistory(db_path=db)  # rows from before per-printer history have no printer_index
    printer1 = PrintHistory(db_path=db, printer_index=1)
    row = legacy.record_start("old.gcode", task_id="T1")

    printer1.record_finish(task_id="T1", progress=100)

    assert _status(printer1, row) == ("finished", 1)
    assert printer1.get_entry(row)["progress"] == 100


def test_a_printer_claims_a_legacy_row_by_filename_when_it_fails(db):
    row = PrintHistory(db_path=db).record_start("old.gcode")
    printer0 = PrintHistory(db_path=db, printer_index=0)

    printer0.record_fail(filename="old.gcode", reason="nozzle clog")

    assert _status(printer0, row) == ("failed", 0)
    assert printer0.get_entry(row)["failure_reason"] == "nozzle clog"


def test_each_printer_only_ends_its_own_print(db):
    printer0 = PrintHistory(db_path=db, printer_index=0)
    printer1 = PrintHistory(db_path=db, printer_index=1)
    a = printer0.record_start("a.gcode")
    b = printer1.record_start("b.gcode")

    printer1.record_fail(reason="filament runout")

    assert _status(printer0, a) == ("started", 0)
    assert _status(printer1, b) == ("failed", 1)
    assert printer0.has_active_entry(printer_index=0)
    assert not printer0.has_active_entry(printer_index=1)
    assert printer0.has_active_entry()  # any printer
    assert printer1.update_preview_url("https://example.com/p.png") is False
    assert printer0.update_preview_url("https://example.com/p.png", filename="a.gcode") is True
    assert printer0.get_entry(a)["preview_url"] == "https://example.com/p.png"


def test_a_new_start_interrupts_the_previous_print_of_the_same_printer(db):
    history = PrintHistory(db_path=db, printer_index=0)
    first = history.record_start("first.gcode")

    second = history.record_start("second.gcode")

    assert _status(history, first)[0] == "interrupted"
    assert _status(history, second)[0] == "started"


def test_a_repeated_start_for_the_same_task_resumes_or_is_ignored(db):
    history = PrintHistory(db_path=db, printer_index=0)
    row = history.record_start("part.gcode", task_id="T9")

    assert history.record_start("part.gcode", task_id="T9", preview_url="https://example.com/p.png") == row
    assert history.get_entry(row)["preview_url"] == "https://example.com/p.png"

    history.record_finish(task_id="T9")
    # firmware repeats the start after the finish: no second row, the result stays
    assert history.record_start("part.gcode", task_id="T9") == row
    assert _status(history, row)[0] == "finished"
    assert history.get_count() == 1


def test_without_a_printer_scope_the_weakest_match_still_finds_the_active_print(db):
    history = PrintHistory(db_path=db)
    row = history.record_start("x.gcode", task_id="T3")

    history.record_finish(task_id="unknown", filename="unknown.gcode")

    assert _status(history, row) == ("finished", None)


@pytest.mark.parametrize("scope", [None, 0])
def test_ending_or_updating_without_an_active_print_changes_nothing(db, scope):
    history = PrintHistory(db_path=db, printer_index=scope)
    row = history.record_start("done.gcode", task_id="T4")
    history.record_finish(task_id="T4")

    history.record_finish(task_id="T4")
    history.record_fail(reason="late failure")

    assert history.update_preview_url("") is False
    assert history.update_preview_url("https://example.com/p.png") is False
    entry = history.get_entry(row)
    assert (entry["status"], entry["failure_reason"], entry["preview_url"]) == ("finished", None, None)


def test_counts_per_printer_include_legacy_rows(db):
    PrintHistory(db_path=db).record_start("legacy.gcode")
    printer0 = PrintHistory(db_path=db, printer_index=0)
    printer1 = PrintHistory(db_path=db, printer_index=1)
    printer0.record_start("a.gcode")
    printer1.record_start("b.gcode")

    assert printer0.get_count() == 3
    assert printer0.get_count(printer_index=0) == 2
    assert printer0.get_count(printer_index=1) == 2


def test_delete_ignores_ids_that_are_not_positive_integers(db):
    history = PrintHistory(db_path=db)
    keep = history.record_start("keep.gcode")
    gone = history.record_start("gone.gcode")

    assert history.delete_entries(["x", None, -1, 0, str(gone), gone]) == 1
    assert history.delete_entries([]) == 0
    assert history.get_entry(gone) is None
    assert history.get_entry(keep) is not None
    assert history.get_thumbnail_path(gone) is None
    assert history.get_archive_path(gone) is None
