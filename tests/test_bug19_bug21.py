"""BUG-19 (filenames) and BUG-21 (degraded startup, request guards, /ws/ctrl, camera URLs).

Both were left open at the 1.12.0 release; each case here failed before its fix.
"""

import json
import os
import sqlite3
from types import SimpleNamespace

import pytest
from test_timelapse_service import FakeConfigManager
from test_websockets_and_debug import FakeServices, FakeSock, _install_app_state, _restore_app_state, _ws_handler

import web
from web.lib.filenames import safe_name

# --- BUG-19: one filename sanitizer -----------------------------------------------------------


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("part..v2.gcode", "part.v2.gcode"),  # ".." made timelapses un-downloadable and un-deletable
        ("a...b", "a.b"),
        (r"C:\Users\alice\benchy.gcode", "benchy.gcode"),  # a Windows path is not a basename on Linux
        ("/home/x/cube.gcode", "cube.gcode"),
        ("..", "print"),
        ("", "print"),
        (None, "print"),
        ("my part (v2).gcode", "my_part__v2_.gcode"),
    ],
)
def test_safe_name(raw, expected):
    assert safe_name(raw) == expected


@pytest.mark.parametrize("raw", ["Ж" * 200, "猫" * 200, "a" * 400, "é" * 150 + ".gcode"])
def test_safe_name_stays_short_enough_in_utf8(raw):
    """A long or non-ASCII name crashed with ENAMETOOLONG (255-byte name limit)."""
    out = safe_name(raw)
    assert 0 < len(out.encode("utf-8")) <= 120
    out.encode("utf-8").decode("utf-8")  # never a split character


def test_timelapse_names_use_the_sanitizer(tmp_path):
    from web.service.timelapse import TimelapseService

    svc = TimelapseService(FakeConfigManager(tmp_path), captures_dir=tmp_path)
    name = svc._safe_media_name("猫" * 200 + "..gcode")
    assert ".." not in name and len(name.encode("utf-8")) <= 120


def test_list_videos_newest_first_by_modification_time(tmp_path):
    from web.service.timelapse import TimelapseService

    svc = TimelapseService(FakeConfigManager(tmp_path), captures_dir=tmp_path)
    scope = svc._printer_scope
    old = tmp_path / f"{scope}_zebra.gcode_20260101_000000.mp4"
    new = tmp_path / f"{scope}_apple.gcode_20261128_120000.mp4"
    old.write_bytes(b"x")
    new.write_bytes(b"x")
    os.utime(old, (1_700_000_000, 1_700_000_000))
    os.utime(new, (1_800_000_000, 1_800_000_000))
    assert [v["filename"] for v in svc.list_videos()] == [new.name, old.name]


@pytest.mark.parametrize(
    "raw, expected",
    [
        (r"C:\slicer\out\benchy.gcode", "benchy.gcode"),
        ("x" * 400 + ".gcode", "x" * 114 + ".gcode"),
    ],
)
def test_history_archive_names(raw, expected):
    from web.service.history import PrintHistory

    assert PrintHistory._sanitize_archive_filename(raw) == expected


# --- BUG-21: a store that cannot open runs in memory instead of stopping ankerctl -------------


@pytest.mark.parametrize("error", [sqlite3.OperationalError("disk I/O error"), OSError(30, "Read-only file system")])
def test_history_runs_in_memory_when_its_file_cannot_open(tmp_path, monkeypatch, error, caplog):
    from web.service.history import PrintHistory

    db = tmp_path / "history.db"
    db.write_bytes(b"keep me")

    def refuse(self):
        raise error

    monkeypatch.setattr(PrintHistory, "_open_connection", refuse)
    hist = PrintHistory(db_path=str(db), printer_index=0)
    try:
        assert hist.degraded
        hist.record_start("cube.gcode", task_id="t1")
        assert hist.get_count() == 1
    finally:
        hist.close()
    assert db.read_bytes() == b"keep me"  # the file on disk is never touched
    assert "not being saved" in caplog.text


def test_history_runs_in_memory_after_a_second_failure(tmp_path, monkeypatch):
    from web.service.history import PrintHistory

    calls = []
    real = PrintHistory._open_connection

    def corrupt_then_readonly(self):
        calls.append(1)
        if len(calls) == 1:
            raise sqlite3.DatabaseError("file is not a database")
        if len(calls) == 2:
            raise OSError(30, "Read-only file system")
        return real(self)

    monkeypatch.setattr(PrintHistory, "_open_connection", corrupt_then_readonly)
    monkeypatch.setattr(PrintHistory, "_recreate_db_after_corruption", lambda self, exc: None)
    hist = PrintHistory(db_path=str(tmp_path / "history.db"), printer_index=0)
    try:
        assert hist.degraded
    finally:
        hist.close()


def test_filament_store_runs_in_memory_when_its_file_cannot_open(tmp_path, monkeypatch):
    from web.service.filament import FilamentStore

    def refuse(self):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(FilamentStore, "_open_connection", refuse)
    store = FilamentStore(db_path=str(tmp_path / "filament.db"))
    try:
        assert store.degraded
        assert store.list_all()  # the default profiles are there
    finally:
        store.close()


def test_a_healthy_store_is_not_degraded(tmp_path):
    from web.service.history import PrintHistory

    hist = PrintHistory(db_path=str(tmp_path / "history.db"), printer_index=0)
    try:
        assert not hist.degraded
    finally:
        hist.close()


# --- BUG-21: requests without an MQTT service answer 503, never 500 ---------------------------


def test_a_request_without_an_mqtt_service_is_a_503():
    class NoMqtt:
        def __init__(self):
            self.svcs = {}

        def borrow(self, name, timeout=None):
            raise KeyError(name)

    old = (web.app.svc, web.app.config.get("login"), web.app.config.get("api_key"))
    web.app.config.update(login=True, api_key=None)
    web.app.svc = NoMqtt()
    try:
        with web.app.test_request_context(), pytest.raises(web.ServiceUnavailableError), web.runtime.borrow_mqtt(0):
            pass
    finally:
        web.app.svc = old[0]
        web.app.config.update(login=old[1], api_key=old[2])


def test_background_callers_still_get_none_without_a_service():
    from contextlib import contextmanager

    class Empty:
        def __init__(self):
            self.svcs = {}

        @contextmanager
        def borrow(self, name, timeout=None):
            yield None

    old = web.app.svc
    web.app.svc = Empty()
    try:
        with web.runtime.borrow_mqtt(0) as mqtt:
            assert mqtt is None
    finally:
        web.app.svc = old


# --- BUG-21: /ws/ctrl ignores JSON that is not an object ---------------------------------------


@pytest.mark.parametrize("payload", ["123", "null", "true", '"light"', "[1, 2]"])
def test_ctrl_ignores_non_object_messages(payload):
    light = []
    pppp = SimpleNamespace(name="pppp", connected=True, api_command=lambda *a, **k: light.append(a))
    services = FakeServices(svcs={"pppp": pppp}, refs={"pppp": 0})
    old_values, old_svc = _install_app_state(web, svc=services)
    try:
        sock = FakeSock(receives=[payload, json.dumps({"light": True}), None])
        _ws_handler(web, "ctrl")(sock)  # must not raise on the primitive
    finally:
        _restore_app_state(web, old_values, old_svc)
    assert light  # the valid message after it was still handled


# --- BUG-21: camera integration URLs for a printer camera plus an external one -----------------


def test_integration_lists_both_sources_when_an_external_camera_is_configured():
    integration = {}
    camera_config = {"printer_supported": True, "external": {"configured": True}}
    web.routes.settings._add_camera_source_urls(integration, camera_config, "https://pi.example", "?printer_index=0")
    assert integration["printer_stream_url"].endswith("&source=printer")
    assert integration["external_stream_url"].endswith("&source=external")
