"""A restored database gets its schema and migrations on service reload, not only at start."""

import sqlite3
from types import SimpleNamespace

import cli.backup as backup
import web
from web import app
from web.service.filament import FilamentStore
from web.service.history import PrintHistory

from test_security_validation import API_KEY, _install_security_state, _restore_security_state


def _columns(path, table):
    conn = sqlite3.connect(path)
    try:
        return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    finally:
        conn.close()


def _old_history_db(path):
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE print_history (id INTEGER PRIMARY KEY AUTOINCREMENT, filename TEXT NOT NULL, "
                 "status TEXT NOT NULL DEFAULT 'started', started_at TEXT NOT NULL, finished_at TEXT, "
                 "duration_sec INTEGER, progress INTEGER DEFAULT 0, failure_reason TEXT)")
    conn.execute("INSERT INTO print_history (filename, started_at) VALUES ('old.gcode', '2024-01-01')")
    conn.commit()
    conn.close()


def test_reinit_migrates_a_restored_older_history_schema(tmp_path):
    live = tmp_path / "history.db"
    history = PrintHistory(db_path=str(live))
    old = tmp_path / "old.db"
    _old_history_db(old)
    backup._restore_database(old, live)
    assert "task_id" not in _columns(live, "print_history")

    state = _install_security_state(tmp_path)
    app.filaments = None
    app.svc = SimpleNamespace(svcs={"mqttqueue": SimpleNamespace(_history=history)})
    try:
        web._reinit_databases()
    finally:
        _restore_security_state(*state)
    assert "task_id" in _columns(live, "print_history")
    assert history.get_history(limit=10, offset=0)  # the service's connection reads the restored rows


def test_reinit_seeds_a_restored_empty_filament_store(tmp_path):
    live = tmp_path / "filament.db"
    store = FilamentStore(live)
    empty_src = tmp_path / "empty-src.db"
    FilamentStore(empty_src)
    conn = sqlite3.connect(empty_src)
    conn.execute("DELETE FROM filaments")
    conn.commit()
    conn.close()
    backup._restore_database(empty_src, live)

    state = _install_security_state(tmp_path)
    app.filaments = store
    app.svc = SimpleNamespace(svcs={})
    try:
        web._reinit_databases()
    finally:
        _restore_security_state(*state)
    conn = sqlite3.connect(live)
    assert conn.execute("SELECT count(*) FROM filaments").fetchone()[0] > 0
    conn.close()


class _EmptyConfig:
    def open(self):
        import contextlib
        from cli.model import Config

        @contextlib.contextmanager
        def cm():
            yield Config(account=None, printers=[])
        return cm()


class _FakeServices:
    svcs = {}

    def __contains__(self, name):
        return False

    def __getattr__(self, name):  # register, unregister, restart_all, ...: no-ops
        return lambda *args, **kwargs: None


def test_server_reload_reinitialises_databases(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(web, "_reinit_databases", lambda: calls.append(1))
    state = _install_security_state(tmp_path)
    app.svc = _FakeServices()
    app.config["config"] = _EmptyConfig()  # reload returns before building services
    try:
        client = app.test_client()
        with client.session_transaction() as sess:
            sess["reload_token"] = "tok"
        resp = client.get("/api/ankerctl/server/reload?token=tok", headers={"X-Api-Key": API_KEY})
    finally:
        _restore_security_state(*state)
    assert resp.status_code in (302, 303)
    assert calls == [1]
