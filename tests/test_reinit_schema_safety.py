"""Database re-init after a restore: safe swap, reported failures, right time (round-2 review)."""

import atexit
import logging
import sqlite3
from types import SimpleNamespace
from typing import ClassVar

import pytest
from test_security_validation import _install_security_state, _restore_security_state
from test_web_backup import PASSPHRASE, _export, _post_import, backup_web

import web
from web import app
from web.lib.service import ServiceManager
from web.service.filament import FilamentStore
from web.service.history import PrintHistory


@pytest.fixture
def web_client(tmp_path):
    with backup_web(tmp_path) as env:
        yield env


@pytest.fixture(params=["history", "filament"])
def store(request, tmp_path):
    if request.param == "history":
        return PrintHistory(db_path=str(tmp_path / "history.db"))
    return FilamentStore(tmp_path / "filament.db")


def _works(store):
    if isinstance(store, PrintHistory):
        store.get_history(limit=1, offset=0)
    else:
        with store._connect() as conn:
            conn.execute("SELECT count(*) FROM filaments").fetchone()


def test_failed_open_keeps_the_old_connection_and_raises(store, monkeypatch):
    def locked():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(store, "_open_connection", locked)
    with pytest.raises(sqlite3.OperationalError):
        store.reinit_schema()
    _works(store)


def test_failed_init_closes_the_new_connection_and_keeps_the_old(store, monkeypatch):
    opened = []
    real_open = store._open_connection

    def tracking_open():
        conn = real_open()
        opened.append(conn)
        return conn

    def broken_migration(conn):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(store, "_open_connection", tracking_open)
    monkeypatch.setattr(store, "_migrate_schema", broken_migration)
    with pytest.raises(sqlite3.OperationalError):
        store.reinit_schema()
    assert opened
    with pytest.raises(sqlite3.ProgrammingError):
        opened[0].execute("SELECT 1")  # closed
    _works(store)


class _Store:
    def __init__(self, path, events, fail=False):
        self._db_path = path
        self.events = events
        self.fail = fail

    def reinit_schema(self, migrate=True):
        self.events.append((self._db_path, migrate))
        if self.fail:
            raise sqlite3.OperationalError("database is locked")


def _with_services(tmp_path, filaments, histories):
    state = _install_security_state(tmp_path)
    app.filaments = filaments
    manager = ServiceManager()
    atexit.unregister(manager.atexit)  # its exit-time dump expects real services
    manager.svcs = {f"mqttqueue:{i}": SimpleNamespace(_history=h) for i, h in enumerate(histories)}
    app.svc = manager
    return state


def test_shared_history_db_is_migrated_once_and_siblings_reconnect(tmp_path):
    events = []
    state = _with_services(
        tmp_path, _Store("f.db", events), [_Store("h.db", events), _Store("h.db", events), _Store("h.db", events)]
    )
    try:
        assert web.lifecycle._reinit_databases() == []
    finally:
        _restore_security_state(*state)
    assert events == [("f.db", True), ("h.db", True), ("h.db", False), ("h.db", False)]


def test_reinit_failures_are_returned_and_logged(tmp_path, caplog):
    events = []
    state = _with_services(tmp_path, _Store("f.db", events, fail=True), [_Store("h.db", events)])
    try:
        with caplog.at_level(logging.ERROR):
            failures = web.lifecycle._reinit_databases()
    finally:
        _restore_security_state(*state)
    assert (len(failures) == 1 and "filament" in failures[0].lower()) or "f.db" in failures[0]
    assert ("h.db", True) in events  # one failure does not stop the others
    assert "Re-initialising" in caplog.text


def test_services_are_snapshotted_before_iterating(tmp_path):
    events = []

    class Growing(_Store):
        def reinit_schema(self, migrate=True):
            app.svc.svcs["late"] = SimpleNamespace(_history=None)  # registered meanwhile
            super().reinit_schema(migrate)

    state = _with_services(tmp_path, None, [Growing("h.db", events), _Store("h2.db", events)])
    try:
        assert web.lifecycle._reinit_databases() == []
    finally:
        _restore_security_state(*state)


def test_restart_all_runs_the_hook_after_stopping_and_before_starting():
    order = []

    class Svc:
        wanted = True

        def __init__(self, name):
            self.name = name

        def stop(self):
            order.append(f"stop:{self.name}")

        def await_stopped(self):
            order.append(f"stopped:{self.name}")

        def start(self):
            order.append(f"start:{self.name}")

    manager = ServiceManager()
    atexit.unregister(manager.atexit)  # its exit-time dump expects real services
    manager.svcs = {"a": Svc("a"), "b": Svc("b")}
    manager.restart_all(await_ready=False, before_start=lambda: order.append("hook"))
    assert order == ["stop:a", "stop:b", "stopped:a", "stopped:b", "hook", "start:a", "start:b"]


def test_reload_re_inits_between_stop_and_start(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(web.lifecycle, "register_services", lambda app_: None)
    monkeypatch.setattr(web.lifecycle, "_reinit_databases", lambda: calls.append("reinit") or [])
    state = _install_security_state(tmp_path)

    class Svc:
        svcs: ClassVar[dict] = {}

        def __contains__(self, name):
            return False

        def restart_all(self, await_ready=True, before_start=None):
            calls.append("stopped")
            before_start()
            calls.append("started")

        def __getattr__(self, name):
            return lambda *a, **k: None

    app.svc = Svc()
    try:
        client = app.test_client()
        with client.session_transaction() as sess:
            sess["reload_token"] = "tok"
        resp = client.get("/api/ankerctl/server/reload?token=tok", headers={"X-Api-Key": "secret-key-123456"})
    finally:
        _restore_security_state(*state)
    assert resp.status_code in (302, 303)
    assert calls == ["stopped", "reinit", "started"]


def test_import_re_inits_right_after_the_restore(web_client, monkeypatch):
    blob = _export(web_client).data
    seen = []
    monkeypatch.setattr(
        web.lifecycle,
        "_reinit_databases",
        lambda: seen.append(web_client.manager.config_path("default").exists()) or [],
    )
    resp = _post_import(web_client, blob, passphrase=PASSPHRASE, confirm_overwrite="1")
    assert resp.status_code == 200
    assert seen == [True]
    assert "warning" not in resp.get_json()


def test_import_reports_a_failed_re_init(web_client, monkeypatch):
    blob = _export(web_client).data
    monkeypatch.setattr(web.lifecycle, "_reinit_databases", lambda: ["history.db: OperationalError"])
    resp = _post_import(web_client, blob, passphrase=PASSPHRASE, confirm_overwrite="1")
    assert resp.status_code == 200
    assert "history.db" in resp.get_json()["warning"]
