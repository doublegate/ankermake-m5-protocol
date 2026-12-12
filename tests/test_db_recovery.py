"""Database recovery must never destroy data on a transient error (OPS-01, BUG-06).

Both SQLite stores used to unlink the database and its WAL/SHM files on *any*
``sqlite3.DatabaseError`` during start-up.  ``OperationalError`` is a subclass of
``DatabaseError`` and covers "database is locked", read-only files and a full disk, so a
momentary lock wiped the print history and every filament profile.  These tests pin the
corrected behaviour: transient errors propagate and leave every file untouched; genuine
corruption is quarantined to ``<name>.corrupt-<timestamp>`` (with its WAL/SHM) before a
fresh database is created.
"""

import contextlib
import sqlite3
import threading

import pytest

from web.service.filament import FilamentStore
from web.service.history import PrintHistory

STORES = [
    pytest.param(lambda p: PrintHistory(db_path=p), "history.db", id="history"),
    pytest.param(lambda p: FilamentStore(p), "filaments.db", id="filament"),
]
CLASSES = {"history.db": PrintHistory, "filaments.db": FilamentStore}

TRANSIENT_ERRORS = [
    sqlite3.OperationalError("database is locked"),
    sqlite3.OperationalError("attempt to write a readonly database"),
    sqlite3.OperationalError("database or disk is full"),
    sqlite3.OperationalError("disk I/O error"),
]


def _populate(make, path):
    store = make(path)
    store.close()
    conn = sqlite3.connect(path)
    with conn:
        conn.execute("CREATE TABLE IF NOT EXISTS canary (v TEXT)")
        conn.execute("INSERT INTO canary VALUES ('keep me')")
    conn.close()  # checkpoints the WAL, so the main file holds everything
    return path.read_bytes()


@pytest.mark.parametrize("make, name", STORES)
@pytest.mark.parametrize("error", TRANSIENT_ERRORS, ids=lambda e: str(e).replace(" ", "-"))
def test_transient_error_leaves_database_intact(tmp_path, monkeypatch, make, name, error):
    path = tmp_path / name
    before = _populate(make, path)
    cls = CLASSES[name]

    def failing_open(self):
        raise error

    monkeypatch.setattr(cls, "_open_connection", failing_open)

    # Since BUG-21 the store starts in memory instead of stopping ankerctl; the file on disk
    # stays exactly as it was.
    store = make(path)
    try:
        assert store.degraded
    finally:
        store.close()

    assert path.read_bytes() == before, "a transient error must not touch the database"
    assert not list(tmp_path.glob(f"{name}.corrupt-*")), "a transient error is not corruption"


@pytest.mark.parametrize("make, name", STORES)
def test_corrupt_database_is_quarantined_not_deleted(tmp_path, make, name):
    path = tmp_path / name
    garbage = b"this is not an SQLite database" * 64
    path.write_bytes(garbage)
    (tmp_path / f"{name}-wal").write_bytes(b"wal bytes")
    (tmp_path / f"{name}-shm").write_bytes(b"shm bytes")

    store = make(path)  # recovers and works
    store.close()

    quarantined = sorted(p.name for p in tmp_path.glob(f"{name}.corrupt-*"))
    main = [n for n in quarantined if not n.endswith(("-wal", "-shm"))]
    assert len(main) == 1, quarantined
    assert (tmp_path / main[0]).read_bytes() == garbage, "original bytes must be preserved"
    assert (tmp_path / f"{main[0]}-wal").read_bytes() == b"wal bytes"
    # -shm is SQLite's shared-memory index, rebuilt from the WAL; SQLite rewrites it while
    # opening the damaged file, so only its move (not its bytes) is meaningful.
    assert (tmp_path / f"{main[0]}-shm").exists()
    with contextlib.closing(sqlite3.connect(path)) as conn:  # the replacement is a valid database
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_quarantine_logs_the_backup_path(tmp_path, caplog):
    path = tmp_path / "history.db"
    path.write_bytes(b"not a database" * 64)

    with caplog.at_level("WARNING"):
        PrintHistory(db_path=path).close()

    backup = next(tmp_path.glob("history.db.corrupt-*"))
    assert str(backup) in caplog.text


def test_filament_connect_waits_for_other_lock_holders(tmp_path):
    """FilamentStore._connect() must serialize on the store's lock (BUG-06).

    Same race class as PrintHistory before fork commit 1856632: the shared connection is
    opened with check_same_thread=False, so two threads inside one implicit transaction
    corrupt it.
    """
    store = FilamentStore(tmp_path / "filaments.db")
    holding, release, entered = threading.Event(), threading.Event(), threading.Event()

    def holder():
        with store._lock:
            holding.set()
            release.wait(5)

    def user():
        with store._connect():
            entered.set()

    t_holder = threading.Thread(target=holder)
    t_holder.start()
    assert holding.wait(5)
    t_user = threading.Thread(target=user)
    t_user.start()
    try:
        assert not entered.wait(0.3), "_connect() entered while another thread held the lock"
    finally:
        release.set()
        t_holder.join(5)
        t_user.join(5)
    assert entered.is_set()


@pytest.mark.parametrize(
    "exc, expected",
    [
        (sqlite3.DatabaseError("file is not a database"), True),
        (sqlite3.DatabaseError("database disk image is malformed"), True),
        (sqlite3.OperationalError("database disk image is malformed"), False),  # transient class wins
        (sqlite3.IntegrityError("UNIQUE constraint failed"), False),
        (sqlite3.DatabaseError("something else"), False),
        (ValueError("file is not a database"), False),
    ],
)
def test_is_corruption_message_fallback(exc, expected):
    """Python 3.10 has no ``sqlite_errorcode``; the message fallback must classify correctly."""
    from web.lib.sqlite_recovery import is_corruption

    assert not hasattr(exc, "sqlite_errorcode") or exc.sqlite_errorcode is None
    assert is_corruption(exc) is expected


def test_init_schema_keeps_the_working_connection_when_the_reopen_fails(tmp_path, monkeypatch):
    """A transient error while reopening must not leave the store without a connection."""
    history = PrintHistory(db_path=tmp_path / "history.db")
    history.record_start("cube.gcode", task_id="t1")

    def locked():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(history, "_open_connection", locked)
    with pytest.raises(sqlite3.OperationalError):
        history.init_schema()
    monkeypatch.undo()

    assert [e["filename"] for e in history.get_history()] == ["cube.gcode"]
    history.close()


def test_init_schema_never_restores_a_connection_the_corruption_path_closed(tmp_path, monkeypatch):
    """Corrupt on open, then the replacement fails too: the store must report itself closed.

    The corruption path closes the live connection before it quarantines the files. Putting
    that closed handle back would make later calls fail inside rollback() instead of with the
    clear "connection is closed" error.
    """
    history = PrintHistory(db_path=tmp_path / "history.db")
    calls = []

    def corrupt_then_locked():
        calls.append(1)
        if len(calls) == 1:
            raise sqlite3.DatabaseError("file is not a database")
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(history, "_open_connection", corrupt_then_locked)
    monkeypatch.setattr("web.lib.sqlite_store.quarantine_database", lambda *a, **k: None)
    with pytest.raises(sqlite3.OperationalError):
        history.init_schema()
    monkeypatch.undo()

    assert history._conn is None
    with pytest.raises(RuntimeError, match="closed"):
        history.get_history()
