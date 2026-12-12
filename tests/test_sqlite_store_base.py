"""Connection plumbing shared by the SQLite stores (QUAL-04, T-06.2-02).

``PrintHistory`` and ``FilamentStore`` used to carry two copies of the same connection code,
and a concurrency fix reached only one of them (BUG-06). Both now inherit it from
``web.lib.sqlite_store.SqliteStore``. These tests pin that plumbing for both stores, so the
two cannot drift apart again: WAL and pragmas, the transaction lock, commit and rollback, the
closed-store error, how a half-opened connection is disposed of, and the degraded in-memory
mode (BUG-21).
"""

import logging
import sqlite3
import threading

import pytest

from web.lib.sqlite_store import SqliteStore
from web.service.filament import FilamentStore
from web.service.history import PrintHistory

STORES = [
    pytest.param(lambda p: PrintHistory(db_path=p), "History", "print_history", id="history"),
    pytest.param(lambda p: FilamentStore(p), "Filament store", "filaments", id="filament"),
]


@pytest.mark.parametrize("make, label, table", STORES)
def test_both_stores_share_the_base(tmp_path, make, label, table):
    store = make(tmp_path / "store.db")
    try:
        assert isinstance(store, SqliteStore)
        assert label == store._LABEL
    finally:
        store.close()


@pytest.mark.parametrize("make, label, table", STORES)
def test_connection_uses_wal_and_the_pragmas(tmp_path, make, label, table):
    store = make(tmp_path / "store.db")
    try:
        with store._connect() as conn:
            assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
            assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1  # NORMAL
            assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
            assert conn.row_factory is sqlite3.Row
        assert store.degraded is None
    finally:
        store.close()


@pytest.mark.parametrize("make, label, table", STORES)
def test_connect_commits_on_success_and_rolls_back_on_error(tmp_path, make, label, table):
    store = make(tmp_path / "store.db")
    try:
        with store._connect() as conn:
            conn.execute("CREATE TABLE probe (v TEXT)")
            conn.execute("INSERT INTO probe VALUES ('kept')")
        with pytest.raises(ValueError), store._connect() as conn:
            conn.execute("INSERT INTO probe VALUES ('dropped')")
            raise ValueError("boom")
        other = sqlite3.connect(tmp_path / "store.db")
        try:
            assert [r[0] for r in other.execute("SELECT v FROM probe")] == ["kept"]
        finally:
            other.close()
    finally:
        store.close()


@pytest.mark.parametrize("make, label, table", STORES)
def test_connect_holds_the_store_lock_for_the_transaction(tmp_path, make, label, table):
    store = make(tmp_path / "store.db")
    got = []
    try:
        with store._connect():
            t = threading.Thread(target=lambda: got.append(store._lock.acquire(blocking=False)))
            t.start()
            t.join(5)
        assert got == [False]
    finally:
        store.close()


@pytest.mark.parametrize("make, label, table", STORES)
def test_a_closed_store_raises_with_its_label(tmp_path, make, label, table):
    store = make(tmp_path / "store.db")
    store.close()
    store.close()  # idempotent
    assert store._conn is None
    with pytest.raises(RuntimeError, match=f"^{label}: database connection is closed$"), store._connect():
        pass


class _FakeConn:
    def __init__(self, error):
        self.error = error
        self.closed = False
        self.row_factory = None

    def execute(self, sql):
        raise self.error

    def commit(self):
        pass

    def close(self):
        self.closed = True


@pytest.mark.parametrize("make, label, table", STORES)
def test_a_half_opened_connection_is_closed_on_a_transient_error(tmp_path, monkeypatch, make, label, table):
    store = make(tmp_path / "store.db")
    store.close()
    fake = _FakeConn(sqlite3.OperationalError("database is locked"))
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: fake)
    with pytest.raises(sqlite3.OperationalError):
        store._open_connection()
    assert fake.closed
    assert getattr(store, "_failed_conn", None) is None


@pytest.mark.parametrize("make, label, table", STORES)
def test_a_corrupt_half_opened_connection_is_kept_until_quarantine(tmp_path, monkeypatch, make, label, table):
    store = make(tmp_path / "store.db")
    store.close()
    fake = _FakeConn(sqlite3.DatabaseError("file is not a database"))
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: fake)
    with pytest.raises(sqlite3.DatabaseError):
        store._open_connection()
    assert not fake.closed
    assert store._failed_conn is fake
    store._close_failed_connection()
    assert fake.closed
    assert store._failed_conn is None


@pytest.mark.parametrize("make, label, table", STORES)
def test_a_transient_error_in_recreate_is_reraised_and_closes_the_failed_connection(tmp_path, make, label, table):
    store = make(tmp_path / "store.db")
    try:
        fake = _FakeConn(None)
        store._failed_conn = fake
        error = sqlite3.OperationalError("database is locked")
        with pytest.raises(sqlite3.OperationalError) as info:
            store._recreate_db_after_corruption(error)
        assert info.value is error
        assert fake.closed
        assert store._conn is not None  # the working connection is untouched
    finally:
        store.close()


@pytest.mark.parametrize("make, label, table", STORES)
def test_corruption_at_start_is_quarantined_under_the_store_label(tmp_path, caplog, make, label, table):
    path = tmp_path / "store.db"
    path.write_bytes(b"this is not a sqlite database" * 64)
    with caplog.at_level(logging.WARNING):
        store = make(path)
    try:
        assert store.degraded is None
        assert len(list(tmp_path.glob("store.db.corrupt-*"))) == 1
        assert f"{label}: database at" in caplog.text
        with store._connect() as conn:
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] >= 0  # noqa: S608 -- fixed test table names
    finally:
        store.close()


@pytest.mark.parametrize("make, label, table", STORES)
def test_degraded_mode_keeps_working_in_memory(tmp_path, monkeypatch, make, label, table):
    def refuse(self):
        raise sqlite3.OperationalError("unable to open database file")

    cls = type(make(tmp_path / "probe.db"))
    monkeypatch.setattr(cls, "_open_connection", refuse)
    store = make(tmp_path / "store.db")
    try:
        assert store.degraded == "unable to open database file"
        assert not (tmp_path / "store.db").exists()
        with store._connect() as conn:
            assert conn.execute("PRAGMA database_list").fetchone()[2] == ""  # in-memory
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] >= 0  # noqa: S608 -- fixed test table names
    finally:
        store.close()


@pytest.mark.parametrize("make, label, table", STORES)
def test_reinit_schema_swaps_in_a_new_connection(tmp_path, make, label, table):
    store = make(tmp_path / "store.db")
    try:
        old = store._conn
        store.reinit_schema()
        assert store._conn is not old
        with pytest.raises(sqlite3.ProgrammingError):
            old.execute("SELECT 1")
        store.reinit_schema(migrate=False)
        with store._connect() as conn:
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] >= 0  # noqa: S608 -- fixed test table names
    finally:
        store.close()


def test_the_filament_store_keeps_its_public_db_path(tmp_path):
    store = FilamentStore(tmp_path / "filaments.db")
    try:
        assert store.db_path == tmp_path / "filaments.db"
    finally:
        store.close()
