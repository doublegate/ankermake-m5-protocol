"""Print history service backed by SQLite."""

import contextlib
import errno
import logging
import os
import re
import shutil
import sqlite3
import stat
import threading
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

import cli.util
from cli.env import env_int
from web.lib import storage
from web.lib.sqlite_store import SqliteStore

log = logging.getLogger("history")

# The archived name gets a timestamp prefix; stay well inside the 255-byte name limit.
_ARCHIVE_NAME_MAX = 120


_DEFAULT_RETENTION_DAYS = 90
_DEFAULT_MAX_ENTRIES = 500
_PENDING_ARCHIVE_GRACE_SECONDS = 60 * 60

_PLACEHOLDER_NAMES = frozenset({"unknown", "unknown.gcode", ""})

# M-6: Schema version — bump when adding columns or indexes.
# Migration path: version 0 → current via _migrate_schema().
_CURRENT_SCHEMA_VERSION = 3

_SCHEMA = """
CREATE TABLE IF NOT EXISTS print_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    filename    TEXT NOT NULL,
    printer_index INTEGER,
    status      TEXT NOT NULL DEFAULT 'started',
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    duration_sec INTEGER,
    progress    INTEGER DEFAULT 0,
    failure_reason TEXT,
    task_id     TEXT,
    archive_relpath TEXT,
    archive_size INTEGER,
    preview_url TEXT
);
-- Uploads kept in the archive without a print (T-09.3-03): what OctoPrint clients list, select
-- and delete. A file printed later is referenced by both tables.
CREATE TABLE IF NOT EXISTS archived_uploads (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    archive_relpath TEXT NOT NULL UNIQUE,
    filename        TEXT NOT NULL,
    printer_index   INTEGER,
    archive_size    INTEGER,
    uploaded_at     TEXT NOT NULL,
    -- When a print of this file was requested (an upload with print=true, a job start, a
    -- reprint): kept from the quota and DELETE until the print's history row protects it.
    print_requested_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_archived_uploads_printer ON archived_uploads(printer_index, uploaded_at);
"""

# Explicit column list used in SELECT statements (M-3).
_HISTORY_COLUMNS = (
    "id",
    "filename",
    "printer_index",
    "status",
    "started_at",
    "finished_at",
    "duration_sec",
    "progress",
    "failure_reason",
    "task_id",
    "archive_relpath",
    "archive_size",
    "preview_url",
)
_HISTORY_SELECT = ", ".join(_HISTORY_COLUMNS)


def _elapsed_seconds(started_at, now):
    """Whole seconds from a stored ``started_at`` to naive-UTC ``now``, never negative.

    Rows are written as naive UTC; one carrying an explicit offset (or ``Z``)
    is converted instead of raising, and a backward wall-clock step (NTP on an
    RTC-less Pi) yields 0 rather than a negative duration.
    """
    started = datetime.fromisoformat(str(started_at).replace("Z", "+00:00"))
    if started.tzinfo is not None:
        started = started.astimezone(UTC).replace(tzinfo=None)
    return max(0, int((now - started).total_seconds()))


def _is_open(conn):
    """True for a usable connection; False for None or one that has been closed."""
    if conn is None:
        return False
    try:
        return conn.total_changes >= 0  # raises ProgrammingError once the connection is closed
    except sqlite3.ProgrammingError:
        return False


# An archived file whose print was requested within the grace period (see _pending_cutoff()).
_PENDING = "print_requested_at IS NOT NULL AND print_requested_at >= ?"


class ArchiveQuotaError(OSError):
    """A file cannot be archived: with what running and starting prints keep, it would exceed
    ``PRINT_HISTORY_MAX_ARCHIVE_MB`` even after the older files were pruned."""


class PrintHistory(SqliteStore):
    """Thread-safe SQLite print history store."""

    _LABEL = "History"
    _DEGRADED_MESSAGE = (
        "Print history %s cannot be opened (%s): history is not being saved until ankerctl "
        "restarts with a working database"
    )

    def __init__(
        self,
        db_path: str | os.PathLike[str] | None = None,
        retention_days: int | None = None,
        max_entries: int | None = None,
        printer_index: int | None = None,
    ) -> None:
        self._db_path = db_path or os.path.expanduser("~/.config/ankerctl/history.db")
        self._archive_dir = self._default_archive_dir()
        self._retention_days = env_int("PRINT_HISTORY_RETENTION_DAYS", retention_days or _DEFAULT_RETENTION_DAYS)
        self._max_entries = env_int("PRINT_HISTORY_MAX_ENTRIES", max_entries or _DEFAULT_MAX_ENTRIES)
        # Bytes of archived G-code kept (T-07.2-01); 0: no quota, only the entry limits above.
        self._max_archive_bytes = storage.archive_quota_bytes()
        self._printer_index = self._normalize_printer_index(printer_index)
        self._prune_running = threading.Lock()
        # K-1: one persistent connection behind an RLock (web.lib.sqlite_store). Degraded mode
        # only at construction: a running store keeps its working connection when a later
        # reopen fails (init_schema() restores it).
        self._init_store(log)

    @staticmethod
    def _normalize_printer_index(printer_index):
        if printer_index is None:
            return None
        try:
            return int(printer_index)
        except (TypeError, ValueError):
            return None

    def _db_file(self):
        return self._db_path

    def _prepare(self, conn):
        conn.executescript(_SCHEMA)
        self._migrate_schema(conn)
        conn.commit()

    def _default_archive_dir(self):
        db_path = os.fspath(self._db_path)
        if db_path == ":memory:":
            return None
        return os.path.join(os.path.dirname(os.path.abspath(db_path)), "gcode_archive")

    @contextlib.contextmanager
    def _read_snapshot(self, conn):
        """Make the statements inside one read transaction, so they all see the same snapshot.

        Every printer has its own PrintHistory (and lock) on the shared database; without this,
        another printer could commit between a page's statements and shift its rows. In WAL
        mode the snapshot is taken at the first read and never blocks a writer.
        """
        began = False
        if not conn.in_transaction:
            conn.execute("BEGIN")
            began = True
        try:
            yield
        finally:
            if began and conn.in_transaction:
                conn.commit()

    def _migrate_schema(self, conn):
        """Upgrade schema using PRAGMA user_version as the version counter (M-6)."""
        try:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version >= _CURRENT_SCHEMA_VERSION:
                return

            # Version 0 → 1: add optional columns that may be missing from old installs.
            if version < 1:
                cursor = conn.execute("PRAGMA table_info(print_history)")
                columns = {row[1] for row in cursor.fetchall()}
                if "printer_index" not in columns:
                    log.info("History: migrating schema, adding printer_index column")
                    conn.execute("ALTER TABLE print_history ADD COLUMN printer_index INTEGER")
                if "task_id" not in columns:
                    log.info("History: migrating schema, adding task_id column")
                    conn.execute("ALTER TABLE print_history ADD COLUMN task_id TEXT")
                if "archive_relpath" not in columns:
                    log.info("History: migrating schema, adding archive_relpath column")
                    conn.execute("ALTER TABLE print_history ADD COLUMN archive_relpath TEXT")
                if "archive_size" not in columns:
                    log.info("History: migrating schema, adding archive_size column")
                    conn.execute("ALTER TABLE print_history ADD COLUMN archive_size INTEGER")
                if "preview_url" not in columns:
                    log.info("History: migrating schema, adding preview_url column")
                    conn.execute("ALTER TABLE print_history ADD COLUMN preview_url TEXT")

            # Version 1 → 2: ensure indexes exist.
            if version < 2:
                conn.execute("CREATE INDEX IF NOT EXISTS idx_task_id ON print_history(task_id)")
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_print_history_printer_status "
                    "ON print_history(printer_index, status)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_print_history_task_printer ON print_history(task_id, printer_index)"
                )

            # Version 2 -> 3 (T-05.3-02): pages read in order from (printer_index, id) instead of
            # sorting every matching row; idx_task_id goes, as idx_print_history_task_printer
            # leads with task_id. One index in, one out: no extra writes per print on the SD card.
            if version < 3:
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_print_history_printer_id ON print_history(printer_index, id)"
                )
                conn.execute("DROP INDEX IF EXISTS idx_task_id")

            conn.execute(f"PRAGMA user_version = {_CURRENT_SCHEMA_VERSION}")
        except Exception as e:
            log.warning(f"History: schema migration failed: {e}")

    def _select_existing_task_row(self, conn, task_id):
        if not task_id:
            return None
        # M-3: explicit columns instead of SELECT *
        cols = "id, status, archive_relpath, archive_size, preview_url, printer_index"
        if self._printer_index is None:
            return conn.execute(
                f"SELECT {cols} FROM print_history WHERE task_id=? ORDER BY id DESC LIMIT 1",  # noqa: S608 -- fixed column lists and placeholders; values are bound
                (task_id,),
            ).fetchone()
        return conn.execute(
            f"SELECT {cols} FROM print_history "  # noqa: S608 -- fixed column lists and placeholders; values are bound
            "WHERE task_id=? AND (printer_index=? OR printer_index IS NULL) "
            "ORDER BY CASE WHEN printer_index IS NULL THEN 1 ELSE 0 END, id DESC LIMIT 1",
            (task_id, self._printer_index),
        ).fetchone()

    def _update_row_printer_scope(self, conn, row_id):
        if self._printer_index is None:
            return
        conn.execute(
            "UPDATE print_history SET printer_index=COALESCE(printer_index, ?) WHERE id=?",
            (self._printer_index, row_id),
        )

    def _prune(self):
        """Remove old entries beyond retention and max count. Thread-safe; safe to call from any thread.

        Every print start runs this in a thread; if a prune is already running, this one is
        skipped rather than queued behind it (T-05.3-02): the next start prunes again.
        """
        if not self._prune_running.acquire(blocking=False):
            return
        try:
            self._prune_locked()
        finally:
            self._prune_running.release()

    def _prune_locked(self):
        evicted = []
        with self._lock, self._connect() as conn:
            if self._retention_days > 0:
                cutoff = (datetime.now(UTC).replace(tzinfo=None) - timedelta(days=self._retention_days)).isoformat()
                # status filter: the shared DB means another printer's long-running
                # print may exceed retention age while still active — never prune it.
                conn.execute("DELETE FROM print_history WHERE started_at < ? AND status != 'started'", (cutoff,))

            if self._max_entries > 0:
                # Keep the newest max_entries rows: everything below the max_entries-th
                # newest id goes (one index seek; NOT IN over a subquery scanned the table).
                # Fewer rows than that: the subquery is NULL and nothing is deleted.
                conn.execute(
                    """
                        DELETE FROM print_history WHERE status != 'started' AND id < (
                            SELECT id FROM print_history ORDER BY id DESC LIMIT 1 OFFSET ?
                        )
                    """,
                    (self._max_entries - 1,),
                )
            dropped = self._prune_uploads(conn)
            if self._max_archive_bytes > 0:
                evicted = self._evict_archives_over_quota(conn)
            evicted += [relpath for relpath in dropped if relpath not in self._referenced(conn, dropped)]
            # The evicted files are unreferenced inside this transaction only: leave them to the
            # post-commit deletion, so a failed commit cannot orphan rows from their files.
            self._delete_unreferenced_archives(conn, spare=evicted)
        # After the commit: a failed transaction must not leave rows pointing at deleted files.
        self._delete_archive_relpaths(evicted)

    @staticmethod
    def _pending_cutoff():
        """Uploads sent with print=true after this time count as active: the printer has not yet
        reported the start that gives them a history row (the unreferenced sweep's grace)."""
        return (datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=_PENDING_ARCHIVE_GRACE_SECONDS)).isoformat()

    def _check_quota_room(self, size, print_requested=False):
        """Refuse a file that cannot fit beside what pruning may not remove: running prints and
        starting ones (this printer's own starting print only stays when the new file is no print,
        as a new print request supersedes it)."""
        if self._max_archive_bytes <= 0:
            return
        with self._lock, self._connect() as conn, self._read_snapshot(conn):
            rows = conn.execute(
                "SELECT DISTINCT archive_relpath FROM print_history WHERE status = 'started' "  # noqa: S608 -- fixed SQL fragments; values are bound
                "AND archive_relpath IS NOT NULL AND archive_relpath != '' "
                f"UNION SELECT archive_relpath FROM archived_uploads WHERE {_PENDING} "
                f"AND NOT (printer_index IS ? AND ?)",
                (self._pending_cutoff(), self._printer_index, 1 if print_requested else 0),
            ).fetchall()
        kept = sum(self._archive_bytes(row[0]) for row in rows)
        if kept + size > self._max_archive_bytes:
            raise ArchiveQuotaError(
                errno.ENOSPC,
                f"Not archiving {size} bytes: running or starting prints keep {kept} bytes of the "
                f"{self._max_archive_bytes // storage.MB} MB archive quota (PRINT_HISTORY_MAX_ARCHIVE_MB)",
            )

    def _prune_uploads(self, conn):
        """Apply the history's retention and entry limits to the upload rows; returns their files."""
        dropped = []
        if self._retention_days > 0:
            cutoff = (datetime.now(UTC).replace(tzinfo=None) - timedelta(days=self._retention_days)).isoformat()
            dropped += [
                row[0]
                for row in conn.execute(
                    f"SELECT archive_relpath FROM archived_uploads WHERE uploaded_at < ? AND NOT ({_PENDING})",  # noqa: S608 -- fixed SQL fragments; values are bound
                    (cutoff, self._pending_cutoff()),
                ).fetchall()
            ]
            conn.execute(
                f"DELETE FROM archived_uploads WHERE uploaded_at < ? AND NOT ({_PENDING})",  # noqa: S608 -- fixed SQL fragments; values are bound
                (cutoff, self._pending_cutoff()),
            )
        if self._max_entries > 0:
            excess = conn.execute(
                f"SELECT archive_relpath FROM archived_uploads WHERE NOT ({_PENDING}) "  # noqa: S608 -- fixed SQL fragments; values are bound
                "ORDER BY uploaded_at DESC, id DESC LIMIT -1 OFFSET ?",
                (self._pending_cutoff(), self._max_entries),
            ).fetchall()
            for row in excess:
                dropped.append(row[0])
                conn.execute("DELETE FROM archived_uploads WHERE archive_relpath=?", (row[0],))
        return dropped

    @staticmethod
    def _referenced(conn, relpaths):
        """The relpaths among ``relpaths`` a history row or an upload row still uses."""
        relpaths = [r for r in relpaths if r]
        if not relpaths:
            return set()
        marks = ",".join("?" for _ in relpaths)
        found = set()
        for table in ("print_history", "archived_uploads"):
            found |= {
                row[0]
                for row in conn.execute(
                    f"SELECT DISTINCT archive_relpath FROM {table} WHERE archive_relpath IN ({marks})",  # noqa: S608 -- fixed table names and placeholders; values are bound
                    tuple(relpaths),
                ).fetchall()
            }
        return found

    def _archive_bytes(self, relpath):
        """Bytes on disk for one archived upload and its thumbnail (0 when missing)."""
        total = 0
        for name in (relpath, self._thumbnail_relpath(relpath)):
            path = self._archive_abspath(name)
            if path:
                total += storage.tree_size(path)
        return total

    def _evict_archives_over_quota(self, conn):
        """Drop the stored G-code of the oldest prints until the archive fits its quota.

        The history rows stay; only their archive goes (no reprint from history). An archive
        that a running print uses (any printer) is never removed and counts against the quota
        first; the rest are kept newest first. Returns the evicted relpaths, to delete after
        the commit.
        """
        # Newest use first: a print's start or an upload's time, whichever is later.
        rows = conn.execute(
            "SELECT archive_relpath, MAX(newest) AS newest, MAX(active) AS active FROM ("  # noqa: S608 -- fixed SQL fragments; values are bound
            "SELECT archive_relpath, started_at AS newest, "
            "CASE WHEN status = 'started' THEN 1 ELSE 0 END AS active "
            "FROM print_history WHERE archive_relpath IS NOT NULL AND archive_relpath != '' "
            "UNION ALL SELECT archive_relpath, uploaded_at, "
            f"CASE WHEN {_PENDING} THEN 1 ELSE 0 END FROM archived_uploads"
            ") GROUP BY archive_relpath ORDER BY newest DESC",
            (self._pending_cutoff(),),
        ).fetchall()
        sizes = {row["archive_relpath"]: self._archive_bytes(row["archive_relpath"]) for row in rows}
        total = sum(sizes[row["archive_relpath"]] for row in rows if row["active"])
        evicted = []
        for row in rows:
            relpath = row["archive_relpath"]
            if row["active"]:
                continue
            if total + sizes[relpath] <= self._max_archive_bytes:
                total += sizes[relpath]
                continue
            evicted.append(relpath)
        for relpath in evicted:
            conn.execute(
                "UPDATE print_history SET archive_relpath=NULL, archive_size=NULL WHERE archive_relpath=?",
                (relpath,),
            )
            conn.execute("DELETE FROM archived_uploads WHERE archive_relpath=?", (relpath,))
        if evicted:
            log.info(
                "History: removed the stored G-code of %d older print(s) to stay within "
                "PRINT_HISTORY_MAX_ARCHIVE_MB=%d (the history entries are kept)",
                len(evicted),
                self._max_archive_bytes // storage.MB,
            )
        return evicted

    def _ensure_archive_dir(self):
        if not self._archive_dir:
            return None
        os.makedirs(self._archive_dir, exist_ok=True)
        return self._archive_dir

    @staticmethod
    def _sanitize_archive_filename(filename):
        # Either separator: a Windows path is not a basename on Linux (BUG-19).
        base = re.split(r"[\\/]", str(filename or "").strip())[-1] or "upload.gcode"
        safe = re.sub(r"[^A-Za-z0-9._ -]", "_", base).strip(" .")
        if len(safe) > _ARCHIVE_NAME_MAX:
            stem, ext = os.path.splitext(safe)
            ext = ext[:16]
            safe = stem[: _ARCHIVE_NAME_MAX - len(ext)].rstrip(" .") + ext
        return safe or "upload.gcode"

    def archive_upload(self, filename: str | None, data: bytes, print_requested: bool = False) -> dict[str, Any] | None:
        archive_dir = self._ensure_archive_dir()
        if not archive_dir:
            return None
        # Write the caller's buffer as-is: bytes(data) used to copy the whole upload again.
        if not data:
            raise ValueError("Cannot archive an empty GCode upload")
        size = len(data)
        if not storage.has_room(archive_dir, size):
            raise OSError(
                errno.ENOSPC,
                f"Not archiving {size} bytes: {storage.free_bytes(archive_dir)} bytes free in {archive_dir}, "
                f"keeping at least {storage.min_free_bytes()} in reserve (ANKERCTL_MIN_FREE_MB)",
            )

        # The quota counts the extracted thumbnail too, so the admission does.
        thumbnail_bytes = cli.util.extract_gcode_thumbnail(data)
        self._check_quota_room(size + len(thumbnail_bytes or b""), print_requested)
        safe_name = self._sanitize_archive_filename(filename)
        stored_name = f"{datetime.now(UTC).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}_{safe_name}"
        archive_path = os.path.join(archive_dir, stored_name)
        try:
            with open(archive_path, "wb") as fh:
                fh.write(data)
        except OSError:
            with contextlib.suppress(OSError):
                os.unlink(archive_path)  # never leave a truncated archive behind
            raise
        if thumbnail_bytes:
            thumbnail_path = self._thumbnail_abspath(self._thumbnail_relpath(stored_name))
            if thumbnail_path:
                with open(thumbnail_path, "wb") as fh:
                    fh.write(thumbnail_bytes)
        return {
            "archive_relpath": stored_name,
            "archive_size": size,
        }

    def _archive_abspath(self, archive_relpath):
        archive_dir = self._archive_dir
        if not archive_dir or not archive_relpath:
            return None
        archive_dir = os.path.realpath(archive_dir)
        archive_path = os.path.realpath(os.path.join(archive_dir, str(archive_relpath)))
        if not archive_path.startswith(archive_dir + os.sep):
            return None
        return archive_path

    @staticmethod
    def _thumbnail_relpath(archive_relpath):
        if not archive_relpath:
            return None
        return f"{archive_relpath}.thumbnail.png"

    def _thumbnail_abspath(self, thumbnail_relpath):
        return self._archive_abspath(thumbnail_relpath)

    def _regular_file_in_archive(self, name):
        """Whether `name` is a regular file directly in the archive folder (T-05.3-01).

        One lstat() for a bare file name, instead of realpath() on the folder and the file (each
        several syscalls) plus exists(): that was most of /api/history's time. lstat() does not
        follow symlinks, so nothing outside the folder can count as an archive.
        """
        try:
            return stat.S_ISREG(os.lstat(os.path.join(self._archive_dir, name)).st_mode)
        except OSError:
            return False

    @staticmethod
    def _plain_archive_name(relpath):
        """True for a bare file name, as archive_upload() stores: no directory part, no dot names."""
        if not isinstance(relpath, str) or relpath in ("", ".", ".."):
            return False
        if os.sep in relpath or (os.altsep and os.altsep in relpath):
            return False
        return os.path.basename(relpath) == relpath

    def _batch_archive_fallbacks(self, conn, entries):
        """K-5: Single query to find archive fallbacks for a batch of entries.

        Returns a dict mapping task_id → (archive_relpath, archive_size) for
        entries that lack an archive_relpath but have a matching row elsewhere.
        """

        # Collect task_ids of entries that need a fallback.
        # Works with both sqlite3.Row (index access) and plain dicts (.get).
        def _row_get(row, key, default=None):
            try:
                return row[key]
            except (KeyError, IndexError):
                return default

        needs_fallback = {}
        for e in entries:
            if _row_get(e, "archive_relpath"):
                continue
            task_id = str(_row_get(e, "task_id") or "").strip()
            if task_id and task_id not in needs_fallback:
                needs_fallback[task_id] = _row_get(e, "printer_index")

        if not needs_fallback:
            return {}

        placeholders = ",".join("?" * len(needs_fallback))
        rows = conn.execute(
            "SELECT task_id, archive_relpath, archive_size, printer_index "  # noqa: S608 -- fixed column lists and placeholders; values are bound
            f"FROM print_history WHERE task_id IN ({placeholders}) "
            "AND archive_relpath IS NOT NULL AND archive_relpath != '' "
            "ORDER BY CASE WHEN printer_index IS NULL THEN 1 ELSE 0 END, id DESC",
            tuple(needs_fallback.keys()),
        ).fetchall()

        result = {}
        for row in rows:
            tid = row["task_id"]
            if tid in result:
                continue  # already have the best match (first row wins due to ORDER BY)
            result[tid] = row
        return result

    def _find_archive_fallback(self, conn, entry):
        # Single-entry path kept for backward compatibility with callers that
        # don't use the batch variant.
        fallbacks = self._batch_archive_fallbacks(conn, [entry])
        task_id = str(entry.get("task_id") or "").strip()
        return fallbacks.get(task_id)

    def _decorate_entry(self, row, conn=None, _archive_fallbacks=None):
        entry = dict(row)
        if conn is not None and not entry.get("archive_relpath"):
            # Use pre-built fallback dict when available (batch path), else single lookup.
            if _archive_fallbacks is not None:
                task_id = str(entry.get("task_id") or "").strip()
                fallback = _archive_fallbacks.get(task_id) if task_id else None
            else:
                fallback = self._find_archive_fallback(conn, entry)
            if fallback:
                entry["archive_relpath"] = fallback["archive_relpath"]
                if entry.get("archive_size") is None:
                    entry["archive_size"] = fallback["archive_size"]
        relpath = entry.get("archive_relpath")
        if self._archive_dir and self._plain_archive_name(relpath):
            archive_on_disk = self._regular_file_in_archive(relpath)
            thumbnail_on_disk = self._regular_file_in_archive(self._thumbnail_relpath(relpath))
        else:
            archive_path = self._archive_abspath(relpath)
            thumbnail_path = self._thumbnail_abspath(self._thumbnail_relpath(relpath))
            archive_on_disk = bool(archive_path and os.path.isfile(archive_path))
            thumbnail_on_disk = bool(thumbnail_path and os.path.isfile(thumbnail_path))
        entry["archive_available"] = archive_on_disk
        entry["can_reprint"] = entry["archive_available"]
        entry["thumbnail_available"] = bool(thumbnail_on_disk or entry.get("preview_url"))
        return entry

    def _delete_unreferenced_archives(self, conn, spare=()):
        archive_dir = self._archive_dir
        if not archive_dir or not os.path.isdir(archive_dir):
            return
        now_ts = datetime.now(UTC).timestamp()
        keep = {
            row[0]
            for row in conn.execute(
                "SELECT DISTINCT archive_relpath FROM print_history "
                "WHERE archive_relpath IS NOT NULL AND archive_relpath != ''"
            ).fetchall()
            if row[0]
        }
        keep |= {row[0] for row in conn.execute("SELECT archive_relpath FROM archived_uploads").fetchall()}
        keep |= set(spare)
        keep |= {self._thumbnail_relpath(name) for name in keep if self._thumbnail_relpath(name)}
        for name in os.listdir(archive_dir):
            if name in keep:
                continue
            path = os.path.join(archive_dir, name)
            try:
                if os.path.isfile(path):
                    age_seconds = max(0.0, now_ts - os.path.getmtime(path))
                    if age_seconds < _PENDING_ARCHIVE_GRACE_SECONDS:
                        continue
                    os.unlink(path)
            except FileNotFoundError:
                continue
            except Exception as exc:
                log.warning(f"History: could not delete unreferenced archive {path}: {exc}")

    def _delete_archive_relpaths(self, archive_relpaths):
        for archive_relpath in archive_relpaths or ():
            if not archive_relpath:
                continue
            for relpath in (archive_relpath, self._thumbnail_relpath(archive_relpath)):
                path = self._archive_abspath(relpath)
                if not path:
                    continue
                try:
                    os.unlink(path)
                except FileNotFoundError:
                    continue
                except Exception as exc:
                    log.warning(f"History: could not delete archive file {path}: {exc}")

    def record_start(
        self,
        filename: str | None,
        task_id: str | int | None = None,
        archive_relpath: str | None = None,
        archive_size: int | None = None,
        preview_url: str | None = None,
    ) -> int | None:
        """Record a print start. Returns the row id.

        If an open 'started' entry exists with the same task_id, it is resumed.
        If a completed entry already exists with the same task_id, it is reused instead of
        creating a duplicate row for stale post-finish firmware updates. Otherwise, any
        existing open entries are closed (orphaned) and a new one is created.

        Returns None immediately if *filename* is a placeholder (empty, 'unknown', etc.)
        to avoid polluting history with uninformative entries.
        """
        if not filename or filename.strip().lower() in _PLACEHOLDER_NAMES:
            log.debug(f"History: skipping placeholder filename {filename!r}")
            return None

        with self._lock, self._connect() as conn:
            # The printer started something: a pending upload's protection ends (its history row,
            # if it is this file, protects it from here on).
            conn.execute(
                "UPDATE archived_uploads SET print_requested_at=NULL "
                "WHERE print_requested_at IS NOT NULL AND printer_index IS ?",
                (self._printer_index,),
            )
            # 1. Reuse existing entry for the same task_id. The printer can emit
            # late duplicate updates for an already-finished job; task_id is the
            # safest stable identity we have for deduplicating those.
            if task_id:
                existing = self._select_existing_task_row(conn, task_id)
                if existing:
                    self._update_row_printer_scope(conn, existing["id"])
                    if archive_relpath or archive_size is not None or preview_url:
                        if self._printer_index is None:
                            conn.execute(
                                "UPDATE print_history "
                                "SET archive_relpath=COALESCE(archive_relpath, ?), "
                                "    archive_size=COALESCE(archive_size, ?), "
                                "    preview_url=COALESCE(preview_url, ?) "
                                "WHERE id=?",
                                (archive_relpath, archive_size, preview_url, existing["id"]),
                            )
                        else:
                            conn.execute(
                                "UPDATE print_history "
                                "SET archive_relpath=COALESCE(archive_relpath, ?), "
                                "    archive_size=COALESCE(archive_size, ?), "
                                "    preview_url=COALESCE(preview_url, ?), "
                                "    printer_index=COALESCE(printer_index, ?) "
                                "WHERE id=?",
                                (archive_relpath, archive_size, preview_url, self._printer_index, existing["id"]),
                            )
                    if existing["status"] == "started":
                        log.info(f"History: resuming entry id={existing['id']} for task_id={task_id}")
                    else:
                        log.info(
                            "History: ignoring duplicate start for completed task_id=%s (existing id=%s status=%s)",
                            task_id,
                            existing["id"],
                            existing["status"],
                        )
                    return existing["id"]

            # Fallback: Resume via filename if no task_id or legacy (only if same filename)
            # This is risky if job restarts, but we prefer task_id now.
            # If we have task_id, we trust it above filename.

            # 2. Close any *other* open entries (orphans)
            # If we reached here, we are starting a NEW print session.
            orp_sql = "SELECT id, started_at FROM print_history WHERE status='started'"
            orp_params: tuple[int, ...] = ()
            if self._printer_index is not None:
                orp_sql += " AND printer_index=?"
                orp_params = (self._printer_index,)
            orphans = conn.execute(orp_sql, orp_params).fetchall()

            if orphans:
                now = datetime.now(UTC).replace(tzinfo=None)
                for row in orphans:
                    # Optional: If we match via filename here? No, let's strictly rely on task_id for resume
                    # if possible.
                    # If task_id was NOT provided, maybe we fall back to filename matching?
                    # But caller (mqtt) usually provides task_id now.

                    duration = _elapsed_seconds(row["started_at"], now)
                    conn.execute(
                        "UPDATE print_history SET status='interrupted', finished_at=?, duration_sec=? WHERE id=?",
                        (now.isoformat(), duration, row["id"]),
                    )
                log.info(f"History: marked {len(orphans)} orphaned entries as 'interrupted' before new print")

            # 3. Create new entry
            cur = conn.execute(
                "INSERT INTO print_history "
                "(filename, printer_index, status, started_at, task_id, archive_relpath, archive_size, preview_url) "
                "VALUES (?, ?, 'started', ?, ?, ?, ?, ?)",
                (
                    filename,
                    self._printer_index,
                    datetime.now(UTC).replace(tzinfo=None).isoformat(),
                    task_id,
                    archive_relpath,
                    archive_size,
                    preview_url,
                ),
            )
            row_id = cur.lastrowid
        # M-4: start prune AFTER the transaction commits to avoid write-lock contention
        threading.Thread(target=self._prune, daemon=True, name="history-prune").start()
        return row_id

    def record_finish(
        self, filename: str | None = None, progress: int | float = 100, task_id: str | int | None = None
    ) -> None:
        """Mark the most recent matching print as finished."""
        with self._lock, self._connect() as conn:
            row = self._find_active(conn, filename, task_id)
            if not row:
                log.debug("No active print to finish")
                return
            now = datetime.now(UTC).replace(tzinfo=None)
            duration = _elapsed_seconds(row["started_at"], now)
            if self._printer_index is None:
                conn.execute(
                    "UPDATE print_history SET status='finished', finished_at=?, duration_sec=?, progress=? WHERE id=?",
                    (now.isoformat(), duration, progress, row["id"]),
                )
            else:
                conn.execute(
                    "UPDATE print_history "
                    "SET status='finished', finished_at=?, duration_sec=?, progress=?, "
                    "printer_index=COALESCE(printer_index, ?) WHERE id=?",
                    (now.isoformat(), duration, progress, self._printer_index, row["id"]),
                )

    def record_fail(
        self, filename: str | None = None, reason: str | None = None, task_id: str | int | None = None
    ) -> None:
        """Mark the most recent matching print as failed."""
        with self._lock, self._connect() as conn:
            row = self._find_active(conn, filename, task_id)
            if not row:
                log.debug("No active print to fail")
                return
            now = datetime.now(UTC).replace(tzinfo=None)
            duration = _elapsed_seconds(row["started_at"], now)
            if self._printer_index is None:
                conn.execute(
                    "UPDATE print_history SET status='failed', finished_at=?, duration_sec=?, failure_reason=? "
                    "WHERE id=?",
                    (now.isoformat(), duration, reason, row["id"]),
                )
            else:
                conn.execute(
                    "UPDATE print_history "
                    "SET status='failed', finished_at=?, duration_sec=?, failure_reason=?, "
                    "printer_index=COALESCE(printer_index, ?) WHERE id=?",
                    (now.isoformat(), duration, reason, self._printer_index, row["id"]),
                )

    def _find_active(self, conn, filename=None, task_id=None):
        """Find the most recent active print, optionally matching task_id or filename."""
        if self._printer_index is not None:
            # 1. Try task_id exact printer match.
            if task_id:
                row = conn.execute(
                    "SELECT * FROM print_history WHERE status='started' AND task_id=? AND printer_index=? "
                    "ORDER BY id DESC LIMIT 1",
                    (task_id, self._printer_index),
                ).fetchone()
                if row:
                    return row

                # Legacy migration fallback: allow a matching unscoped row to be claimed.
                row = conn.execute(
                    "SELECT * FROM print_history WHERE status='started' AND task_id=? AND printer_index IS NULL "
                    "ORDER BY id DESC LIMIT 1",
                    (task_id,),
                ).fetchone()
                if row:
                    return row

            # 2. Try filename exact printer match, then legacy fallback.
            if filename:
                row = conn.execute(
                    "SELECT * FROM print_history WHERE status='started' AND filename=? AND printer_index=? "
                    "ORDER BY id DESC LIMIT 1",
                    (filename, self._printer_index),
                ).fetchone()
                if row:
                    return row

                row = conn.execute(
                    "SELECT * FROM print_history WHERE status='started' AND filename=? AND printer_index IS NULL "
                    "ORDER BY id DESC LIMIT 1",
                    (filename,),
                ).fetchone()
                if row:
                    return row

            # 3. Fallback: only active rows for this printer.
            return conn.execute(
                "SELECT * FROM print_history WHERE status='started' AND printer_index=? ORDER BY id DESC LIMIT 1",
                (self._printer_index,),
            ).fetchone()

        # 1. Try task_id match (strongest)
        if task_id:
            row = conn.execute(
                "SELECT * FROM print_history WHERE status='started' AND task_id=?", (task_id,)
            ).fetchone()
            if row:
                return row

        # 2. Try filename match (legacy/fallback)
        if filename:
            row = conn.execute(
                "SELECT * FROM print_history WHERE status='started' AND filename=? ORDER BY id DESC LIMIT 1",
                (filename,),
            ).fetchone()
            if row:
                return row

        # 3. Fallback: Any active print (weakest)
        return conn.execute("SELECT * FROM print_history WHERE status='started' ORDER BY id DESC LIMIT 1").fetchone()

    def init_schema(self) -> None:
        """Backward-compatible alias used by older tests and callers.

        _init_db() opens a new connection. The old one is closed only once the new one is set
        up; if that fails (for example "database is locked"), the old one stays in use and the
        half-opened new one is closed, so nothing is left to garbage collection. The one
        exception: when the file turned out corrupt, the corruption path has already closed
        the old connection to quarantine the files, and a closed handle is never put back.
        """
        with self._lock:
            old = self._conn
            try:
                self._init_db()
            except BaseException:
                new = self._conn
                self._conn = old if _is_open(old) else None
                if new is not None and new is not old:
                    new.close()
                raise
            if old is not None and old is not self._conn:
                old.close()

    def get_history(self, limit: int = 50, offset: int = 0, printer_index: int | None = None) -> list[dict[str, Any]]:
        """Return recent print history as list of dicts.

        Pass printer_index to restrict to one printer while still including
        legacy rows that predate the printer_index column. None returns all.
        """
        with self._lock, self._connect() as conn, self._read_snapshot(conn):
            if printer_index is None:
                rows = conn.execute(
                    f"SELECT {_HISTORY_SELECT} FROM print_history ORDER BY id DESC LIMIT ? OFFSET ?",  # noqa: S608
                    (limit, offset),
                ).fetchall()
            else:
                rows = self._scoped_page(conn, int(printer_index), limit, offset)
            # K-5: one batch query for archive fallbacks instead of N+1 per row
            fallbacks = self._batch_archive_fallbacks(conn, rows)
            return [self._decorate_entry(r, conn=conn, _archive_fallbacks=fallbacks) for r in rows]

    # _HISTORY_SELECT is a fixed column list; every value is a bound parameter.
    _SCOPED_PAGE = (
        f"SELECT {_HISTORY_SELECT} FROM print_history "  # noqa: S608
        "WHERE printer_index=? ORDER BY id DESC LIMIT ? OFFSET ?"
    )
    _LEGACY_PAGE = (
        f"SELECT {_HISTORY_SELECT} FROM print_history "  # noqa: S608
        "WHERE printer_index IS NULL ORDER BY id DESC LIMIT ? OFFSET ?"
    )
    _SCOPED_COUNT = "SELECT COUNT(*) FROM print_history WHERE printer_index=?"
    _LEGACY_COUNT = "SELECT COUNT(*) FROM print_history WHERE printer_index IS NULL"

    def _scoped_page_queries(self, printer_index, limit=50, offset=0):
        """The statements a scoped page runs, for tests to check their query plans."""
        return [
            (self._SCOPED_PAGE, (printer_index, limit, offset)),
            (self._LEGACY_PAGE, (limit, 0)),
            (self._SCOPED_COUNT, (printer_index,)),
        ]

    def _scoped_page(self, conn, printer_index, limit, offset):
        """One printer's rows newest first, then the legacy rows without a printer (T-05.3-02).

        Same rows and order as one query with `ORDER BY CASE WHEN printer_index IS NULL ...`,
        but each part reads idx_print_history_printer_id in order instead of sorting every
        matching row for every page.
        """
        rows = conn.execute(self._SCOPED_PAGE, (printer_index, limit, offset)).fetchall()
        if len(rows) < limit:
            scoped_total = conn.execute(self._SCOPED_COUNT, (printer_index,)).fetchone()[0]
            legacy_offset = max(0, offset - scoped_total)
            rows += conn.execute(self._LEGACY_PAGE, (limit - len(rows), legacy_offset)).fetchall()
        return rows

    # Rows of one printer plus the legacy rows without one, as get_history() scopes them.
    # Upload rows (T-09.3-03) count too; their upload time stands in for a print's start.
    _ARCHIVE_ROWS = (
        "SELECT filename, archive_relpath, archive_size, started_at FROM print_history "
        "WHERE archive_relpath IS NOT NULL AND archive_relpath != ''"
    )
    _UPLOAD_ROWS = (
        "SELECT filename, archive_relpath, archive_size, uploaded_at AS started_at FROM archived_uploads WHERE 1=1"
    )
    _ARCHIVE_SCOPE = " AND (printer_index=? OR printer_index IS NULL)"

    def _archive_rows(self, printer_index, relpath=None):
        parts, args = [], []
        for base in (self._ARCHIVE_ROWS, self._UPLOAD_ROWS):
            sql = base
            if printer_index is not None:
                sql += self._ARCHIVE_SCOPE
                args.append(int(printer_index))
            if relpath is not None:
                sql += " AND archive_relpath=?"
                args.append(relpath)
            parts.append(sql)
        sql = " UNION ALL ".join(parts) + " ORDER BY started_at DESC"
        with self._lock, self._connect() as conn, self._read_snapshot(conn):
            return conn.execute(sql, tuple(args)).fetchall()

    def _archived_items(self, rows):
        seen: set[str] = set()
        files = []
        for row in rows:
            relpath = row["archive_relpath"]
            if relpath in seen or not self._plain_archive_name(relpath) or not self._regular_file_in_archive(relpath):
                continue
            seen.add(relpath)
            files.append(
                {
                    "relpath": relpath,
                    "filename": row["filename"] or relpath,
                    "size": row["archive_size"],
                    "started_at": row["started_at"],
                }
            )
        return files

    def list_archived_files(self, printer_index: int | None = None) -> list[dict[str, Any]]:
        """The archived G-code files, newest first, one per stored file (OctoPrint file list).

        Each item: ``relpath`` (the stored, unique name), ``filename`` (as uploaded), ``size``,
        ``started_at``. Only files still on disk are listed. With ``printer_index``, the rows of
        that printer and the legacy rows without one, as ``get_history()`` scopes them. Every
        retained row is read: the history's own limits bound them.
        """
        if not self._archive_dir:
            return []
        return self._archived_items(self._archive_rows(printer_index))

    def archived_file(self, relpath: str, printer_index: int | None = None) -> dict[str, Any] | None:
        """One archived file by its stored name (same scoping as ``list_archived_files``), or None."""
        if not self._archive_dir or not self._plain_archive_name(relpath):
            return None
        items = self._archived_items(self._archive_rows(printer_index, relpath=relpath))
        return items[0] if items else None

    def archived_file_path(self, relpath: str) -> str | None:
        """The absolute path of an archived file by its stored name, or None (never outside the archive)."""
        if not self._archive_dir or not self._plain_archive_name(relpath):
            return None
        if not self._regular_file_in_archive(relpath):
            return None
        return os.path.join(self._archive_dir, relpath)

    def record_upload(
        self,
        filename: str | None,
        archive_relpath: str,
        archive_size: int | None = None,
        print_requested: bool = False,
    ) -> None:
        """List an archived upload as a file (T-09.3-03), within the archive's limits.

        ``print_requested``: the upload also starts a print; its file is kept from the quota for
        the grace period, until the start's history row protects it.
        """
        now = datetime.now(UTC).replace(tzinfo=None).isoformat()
        with self._lock, self._connect() as conn:
            if print_requested:
                self._supersede_pending(conn)
            conn.execute(
                "INSERT OR REPLACE INTO archived_uploads "
                "(archive_relpath, filename, printer_index, archive_size, uploaded_at, print_requested_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    archive_relpath,
                    filename or archive_relpath,
                    self._printer_index,
                    archive_size,
                    now,
                    now if print_requested else None,
                ),
            )
        threading.Thread(target=self._prune, daemon=True, name="history-prune").start()

    def _supersede_pending(self, conn):
        """One starting print per printer: a newer print request ends the older one's protection."""
        conn.execute(
            "UPDATE archived_uploads SET print_requested_at=NULL WHERE printer_index IS ?", (self._printer_index,)
        )

    def mark_print_requested(self, archive_relpath: str, filename: str | None, archive_size: int | None) -> None:
        """A print of a file already in the archive was requested (job start, select+print, reprint):
        protect it like a fresh print upload until the printer reports the start."""
        now = datetime.now(UTC).replace(tzinfo=None).isoformat()
        with self._lock, self._connect() as conn:
            self._supersede_pending(conn)
            updated = conn.execute(
                "UPDATE archived_uploads SET print_requested_at=? WHERE archive_relpath=?", (now, archive_relpath)
            ).rowcount
            if not updated:
                conn.execute(
                    "INSERT INTO archived_uploads "
                    "(archive_relpath, filename, printer_index, archive_size, uploaded_at, print_requested_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (archive_relpath, filename or archive_relpath, self._printer_index, archive_size, now, now),
                )

    def clear_print_requested(self, archive_relpath: str) -> None:
        """The requested print never reached the printer: the file is an ordinary archive again."""
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE archived_uploads SET print_requested_at=NULL WHERE archive_relpath=?", (archive_relpath,)
            )

    def delete_archived_file(self, relpath: str, printer_index: int | None = None) -> str:
        """Remove one archived file (OctoPrint's DELETE): ``deleted``, ``missing`` or ``busy``.

        Same scoping as ``archived_file()``. History rows that printed it stay, without their
        archive (as the quota's eviction leaves them); the file of a running print is ``busy``.
        """
        if not self._archive_dir or not self._plain_archive_name(relpath):
            return "missing"
        scope, args = "", [relpath]
        if printer_index is not None:
            scope = self._ARCHIVE_SCOPE
            args.append(str(int(printer_index)))
        with self._lock, self._connect() as conn:
            found = conn.execute(
                f"SELECT 1 FROM print_history WHERE archive_relpath=?{scope} "  # noqa: S608 -- fixed SQL fragments; values are bound
                f"UNION ALL SELECT 1 FROM archived_uploads WHERE archive_relpath=?{scope} LIMIT 1",
                tuple(args + args),
            ).fetchone()
            if found is None or not self._regular_file_in_archive(relpath):
                return "missing"
            if conn.execute(
                "SELECT 1 FROM print_history WHERE archive_relpath=? AND status='started' "  # noqa: S608 -- fixed SQL fragments; values are bound
                f"UNION ALL SELECT 1 FROM archived_uploads WHERE archive_relpath=? AND {_PENDING} LIMIT 1",
                (relpath, relpath, self._pending_cutoff()),
            ).fetchone():
                return "busy"
            conn.execute(
                "UPDATE print_history SET archive_relpath=NULL, archive_size=NULL WHERE archive_relpath=?", (relpath,)
            )
            conn.execute("DELETE FROM archived_uploads WHERE archive_relpath=?", (relpath,))
        self._delete_archive_relpaths([relpath])
        log.info("History: deleted archived file %s", relpath)
        return "deleted"

    @property
    def archive_dir(self) -> str | None:
        return self._archive_dir

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                f"SELECT {_HISTORY_SELECT} FROM print_history WHERE id=?",  # noqa: S608 -- fixed column lists and placeholders; values are bound
                (int(entry_id),),
            ).fetchone()
            if not row:
                return None
            return self._decorate_entry(row, conn=conn)

    def get_archive_path(self, entry_id: int) -> str | None:
        entry = self.get_entry(entry_id)
        if not entry:
            return None
        archive_path = self._archive_abspath(entry.get("archive_relpath"))
        if not archive_path or not os.path.exists(archive_path):
            return None
        return archive_path

    def get_thumbnail_path(self, entry_id: int) -> str | None:
        entry = self.get_entry(entry_id)
        if not entry:
            return None
        thumbnail_path = self._thumbnail_abspath(self._thumbnail_relpath(entry.get("archive_relpath")))
        if not thumbnail_path or not os.path.exists(thumbnail_path):
            return None
        return thumbnail_path

    def update_preview_url(
        self, preview_url: str | None, filename: str | None = None, task_id: str | int | None = None
    ) -> bool:
        if not preview_url:
            return False
        with self._lock, self._connect() as conn:
            row = self._find_active(conn, filename, task_id)
            if not row:
                return False
            if self._printer_index is None:
                conn.execute(
                    "UPDATE print_history SET preview_url=? WHERE id=?",
                    (preview_url, row["id"]),
                )
            else:
                conn.execute(
                    "UPDATE print_history SET preview_url=?, printer_index=COALESCE(printer_index, ?) WHERE id=?",
                    (preview_url, self._printer_index, row["id"]),
                )
            return True

    def list_entries(self, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
        """Backward-compatible alias for get_history()."""
        return self.get_history(limit=limit, offset=offset)

    def get_count(self, printer_index: int | None = None) -> int:
        """Return total number of entries.

        Pass printer_index to filter by printer while still counting legacy
        rows that have no printer_index.
        """
        with self._lock, self._connect() as conn, self._read_snapshot(conn):
            if printer_index is None:
                return conn.execute("SELECT COUNT(*) FROM print_history").fetchone()[0]
            # Two index counts instead of an OR across the index.
            scoped = conn.execute(self._SCOPED_COUNT, (int(printer_index),)).fetchone()[0]
            legacy = conn.execute(self._LEGACY_COUNT).fetchone()[0]
            return scoped + legacy

    def delete_entries(self, entry_ids: Iterable[Any] | None) -> int:
        ids = []
        for entry_id in entry_ids or []:
            try:
                normalized = int(entry_id)
            except (TypeError, ValueError):
                continue
            if normalized > 0 and normalized not in ids:
                ids.append(normalized)

        if not ids:
            return 0

        placeholders = ",".join("?" for _ in ids)
        with self._lock, self._connect() as conn:
            archive_relpaths = [
                row[0]
                for row in conn.execute(
                    f"SELECT DISTINCT archive_relpath FROM print_history "  # noqa: S608 -- fixed column lists and placeholders; values are bound
                    f"WHERE id IN ({placeholders}) AND archive_relpath IS NOT NULL AND archive_relpath != ''",
                    tuple(ids),
                ).fetchall()
                if row[0]
            ]
            cursor = conn.execute(
                f"DELETE FROM print_history WHERE id IN ({placeholders})",  # noqa: S608 -- fixed column lists and placeholders; values are bound
                tuple(ids),
            )
            deleted = cursor.rowcount or 0
            if archive_relpaths:
                still_referenced = self._referenced(conn, archive_relpaths)
                self._delete_archive_relpaths(
                    [relpath for relpath in archive_relpaths if relpath not in still_referenced]
                )
            self._delete_unreferenced_archives(conn)
            if deleted:
                log.info("History: deleted %d selected entr%s", deleted, "y" if deleted == 1 else "ies")
            return deleted

    def _has_active_entry_locked(self, conn, printer_index=None):
        sql = "SELECT 1 FROM print_history WHERE status='started'"
        params = ()
        if printer_index is not None:
            sql += " AND printer_index=?"
            params = (int(printer_index),)
        return conn.execute(sql + " LIMIT 1", params).fetchone() is not None

    def has_active_entry(self, printer_index: int | None = None) -> bool:
        """Return True if an in-progress (status='started') entry exists.

        When printer_index is provided, only that printer's rows are checked.
        """
        with self._lock, self._connect() as conn:
            return self._has_active_entry_locked(conn, printer_index)

    def clear(self, printer_index: int | None = None) -> None:
        """Delete history entries.

        When printer_index is provided, only rows for that printer are removed.
        Legacy rows with NULL printer_index are preserved. In-progress entries
        (status='started') and their archived files are never deleted.
        """
        with self._lock, self._connect() as conn:
            delete_archive_dir = False
            # Fast path: nothing is printing anywhere, so wipe table + archive dir.
            uploads_kept = conn.execute("SELECT 1 FROM archived_uploads LIMIT 1").fetchone() is not None
            if printer_index is None and not self._has_active_entry_locked(conn) and not uploads_kept:
                conn.execute("DELETE FROM print_history")
                log.info("Print history cleared")
                delete_archive_dir = True
            else:
                if printer_index is None:
                    where = "status != 'started'"
                    params: tuple[int, ...] = ()
                else:
                    where = "printer_index=? AND status != 'started'"
                    params = (int(printer_index),)
                archive_relpaths = [
                    row[0]
                    for row in conn.execute(
                        "SELECT DISTINCT archive_relpath FROM print_history "  # noqa: S608 -- fixed column lists and placeholders; values are bound
                        f"WHERE {where} AND archive_relpath IS NOT NULL AND archive_relpath != ''",
                        params,
                    ).fetchall()
                    if row[0]
                ]
                conn.execute(f"DELETE FROM print_history WHERE {where}", params)  # noqa: S608 -- fixed column lists and placeholders; values are bound
                if archive_relpaths:
                    still_referenced = self._referenced(conn, archive_relpaths)
                    self._delete_archive_relpaths(
                        [relpath for relpath in archive_relpaths if relpath not in still_referenced]
                    )
                self._delete_unreferenced_archives(conn)
                if printer_index is None:
                    log.info("Print history cleared (in-progress entries preserved)")
                else:
                    log.info("Print history cleared for printer %d", int(printer_index))
        if delete_archive_dir and self._archive_dir and os.path.isdir(self._archive_dir):
            shutil.rmtree(self._archive_dir, ignore_errors=True)
