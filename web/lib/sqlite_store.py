"""Connection plumbing shared by the SQLite stores (QUAL-04).

``PrintHistory`` and ``FilamentStore`` each keep one persistent connection, opened with
``check_same_thread=False`` and shared by every thread. They used to carry two copies of the
code below, and a concurrency fix (fork commit ``1856632``) reached only one of them (BUG-06).
Both now inherit it from :class:`SqliteStore`:

- the connection: WAL, ``synchronous=NORMAL``, foreign keys, ``sqlite3.Row`` rows;
- ``_connect()``: holds the store's lock for the whole transaction, commits on success and
  rolls back on any exception;
- recovery: transient errors (locked, read-only, full, I/O) are re-raised and the files left
  alone; only genuine corruption is quarantined (``web.lib.sqlite_recovery``);
- ``reinit_schema()``: after a backup restore, a new connection is prepared before the old
  one is closed, so a failure leaves the old one working;
- degraded mode (BUG-21): a database that cannot be opened at start-up is replaced by an
  in-memory one, so the web server keeps running.

A subclass sets ``_LABEL`` (the prefix of its log and error messages), ``_DEGRADED_MESSAGE``
(the log line for degraded mode) and implements ``_db_file()`` and ``_prepare(conn)``.
"""

import contextlib
import os
import sqlite3
import threading

from web.lib.sqlite_recovery import is_corruption, quarantine_database


class SqliteStore:
    """Base class for a thread-safe store on one persistent SQLite connection."""

    #: Prefix of the store's log and error messages, e.g. ``"History"``.
    _LABEL = "SQLite store"
    #: Logged when the store falls back to memory: ``%s`` is the path, then the error.
    _DEGRADED_MESSAGE = "%s cannot be opened (%s): changes are not being saved"

    def _init_store(self, log):
        """Set up the lock and the connection; call from ``__init__`` after the path is set.

        Degraded mode is entered only here, at construction: a running store keeps its
        working connection when a later reopen fails.
        """
        self._log = log
        # RLock: callers that already hold it can enter _connect() and the helpers.
        self._lock = threading.RLock()
        self._conn = None
        self.degraded = None
        try:
            self._init_db()
        except (sqlite3.Error, OSError) as exc:
            self._run_in_memory(exc)

    def _db_file(self):
        """The database path as given to the store (``str``, ``PathLike`` or ``:memory:``)."""
        raise NotImplementedError

    def _prepare(self, conn):
        """Create the schema, run the migrations and seed data on ``conn``, then commit."""
        raise NotImplementedError

    def _open_connection(self):
        """Open (or reopen) the persistent SQLite connection."""
        conn = sqlite3.connect(
            os.fspath(self._db_file()),
            check_same_thread=False,
            timeout=10,  # wait up to 10 s for the write lock (covers background writers)
        )
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.commit()
        except BaseException as exc:
            # A half-opened connection must not leak on a transient error ("database is
            # locked"). On corruption, close it only after the files are quarantined: closing
            # it first lets SQLite delete the -wal file the quarantine must keep (see
            # _recreate_db_after_corruption).
            if isinstance(exc, sqlite3.DatabaseError) and is_corruption(exc):
                self._failed_conn = conn
            else:
                conn.close()
            raise
        return conn

    def _close_failed_connection(self):
        conn = getattr(self, "_failed_conn", None)
        self._failed_conn = None
        if conn is not None:
            with contextlib.suppress(sqlite3.Error):
                conn.close()

    def _recreate_db_after_corruption(self, exc):
        """Replace the database only for genuine corruption, keeping the old files.

        Transient errors (locked, read-only, disk full, I/O) are re-raised untouched: the data
        on disk is intact, and deleting it is the one unrecoverable response.
        """
        db_path = os.fspath(self._db_file())
        if db_path == ":memory:" or not is_corruption(exc):
            self._close_failed_connection()
            raise exc
        if self._conn is not None:
            with contextlib.suppress(sqlite3.Error):
                self._conn.close()
            self._conn = None
        quarantine_database(db_path, self._LABEL)
        self._close_failed_connection()

    def _init_db(self):
        with self._lock:
            try:
                self._conn = self._open_connection()
                self._prepare(self._conn)
            except sqlite3.DatabaseError as exc:
                self._recreate_db_after_corruption(exc)
                self._conn = self._open_connection()
                self._prepare(self._conn)

    def _run_in_memory(self, exc):
        """Keep ankerctl running when the database cannot be opened (BUG-21).

        A read-only or full disk used to stop the service at start-up. The store is kept in
        memory instead, and the file is left untouched.
        """
        with self._lock:
            self._close_failed_connection()
            if self._conn is not None:
                with contextlib.suppress(sqlite3.Error):
                    self._conn.close()
            self.degraded = str(exc)
            self._log.error(self._DEGRADED_MESSAGE, os.fspath(self._db_file()), exc)
            conn = sqlite3.connect(":memory:", check_same_thread=False)
            conn.row_factory = sqlite3.Row
            self._prepare(conn)
            self._conn = conn

    def reinit_schema(self, migrate: bool = True) -> None:
        """Re-run schema creation and migrations on a fresh connection, then swap it in.

        A backup restore can replace the database contents (possibly an older schema) under
        the running service. The new connection is opened and initialised first; only then is
        the old one closed, so a failure (raised to the caller) leaves the old one working.
        ``migrate=False`` only reconnects: for a second store on an already migrated file.
        """
        with self._lock:
            new = self._open_connection()
            try:
                if migrate:
                    self._prepare(new)
            except BaseException:
                new.close()
                raise
            old, self._conn = self._conn, new
            if old is not None:
                with contextlib.suppress(sqlite3.Error):
                    old.close()

    @contextlib.contextmanager
    def _connect(self):
        """Yield the persistent connection; auto-commits on clean exit, rolls back on exception.

        Holds ``self._lock`` for the whole transaction. The connection is shared across
        threads (``check_same_thread=False``), so two threads inside one implicit transaction
        corrupt it ("cannot start a transaction within a transaction", "cannot commit - no
        transaction is active"). Taking the lock here, instead of trusting every caller to,
        closes that race for background threads too. It is an RLock, so callers that already
        hold it are unaffected.
        """
        with self._lock:
            conn = self._conn
            if conn is None:
                raise RuntimeError(f"{self._LABEL}: database connection is closed")
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    def close(self) -> None:
        """Close the persistent connection. Call from worker_stop / teardown."""
        with self._lock:
            if self._conn is not None:
                with contextlib.suppress(sqlite3.Error):
                    self._conn.close()
                self._conn = None
