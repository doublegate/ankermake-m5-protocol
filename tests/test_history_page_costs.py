"""History pages (T-05.3-01, T-05.3-02): archive checks from one directory listing with the same
answers as the per-row realpath() checks, and index-ordered pages with the same rows as before."""

import os

import pytest

import web.service.history as history_mod
from web.service.history import _HISTORY_SELECT, PrintHistory


@pytest.fixture
def hist(tmp_path):
    h = PrintHistory(db_path=str(tmp_path / "history.db"), max_entries=1000, retention_days=0, printer_index=0)
    os.makedirs(h._archive_dir, exist_ok=True)
    yield h
    h.close()


def _insert(h, archive_relpath, printer_index=0, preview_url=None, task_id=None):
    with h._lock, h._connect() as conn:
        cur = conn.execute(
            "INSERT INTO print_history (filename, status, started_at, printer_index, task_id, archive_relpath, "
            "preview_url) VALUES ('f.gcode', 'finished', '2026-12-07T00:00:00', ?, ?, ?, ?)",
            (printer_index, task_id, archive_relpath, preview_url),
        )
        return cur.lastrowid


def _old_flags(h, relpath, preview_url):
    """The pre-T-05.3-01 checks, per row."""
    archive_path = h._archive_abspath(relpath)
    thumbnail_path = h._thumbnail_abspath(h._thumbnail_relpath(relpath))
    available = bool(archive_path and os.path.exists(archive_path))
    thumb = bool((thumbnail_path and os.path.exists(thumbnail_path)) or preview_url)
    return available, thumb


def test_archive_flags_match_the_realpath_checks(hist, tmp_path):
    archive_dir = hist._archive_dir
    outside = tmp_path / "outside.gcode"
    outside.write_bytes(b"secret")
    os.makedirs(os.path.join(archive_dir, "sub"), exist_ok=True)
    files = {
        "with_thumb.gcode": True,
        "with_thumb.gcode.thumbnail.png": True,
        "no_thumb.gcode": True,
        "sub/nested.gcode": True,
    }
    for name in files:
        with open(os.path.join(archive_dir, name), "wb") as fh:
            fh.write(b"G28\n")
    os.symlink(outside, os.path.join(archive_dir, "link_out.gcode"))
    cases = [
        ("with_thumb.gcode", None),
        ("no_thumb.gcode", None),
        ("no_thumb.gcode", "https://example.invalid/p.png"),
        ("missing.gcode", None),
        ("../outside.gcode", None),
        ("link_out.gcode", None),
        ("sub/nested.gcode", None),
        ("sub", None),
        (".", None),
        ("", None),
        (None, None),
    ]
    ids = {_insert(hist, rel, preview_url=url): (rel, url) for rel, url in cases}
    entries = {e["id"]: e for e in hist.get_history(limit=100, printer_index=0)}
    for row_id, (rel, url) in ids.items():
        e = entries[row_id]
        want = _old_flags(hist, rel, url)
        if rel == "sub":
            # Deliberate change: exists() counted a directory as an archive (a reprint then
            # failed); only a regular file is one now.
            assert want == (True, False)
            want = (False, False)
        assert (e["archive_available"], e["thumbnail_available"]) == want, rel
        assert e["can_reprint"] == e["archive_available"]


def test_a_page_resolves_paths_once_not_per_row(hist, monkeypatch):
    for i in range(50):
        name = f"part{i}.gcode"
        with open(os.path.join(hist._archive_dir, name), "wb") as fh:
            fh.write(b"G28\n")
        _insert(hist, name)
    calls = []
    real = os.path.realpath
    monkeypatch.setattr(history_mod.os.path, "realpath", lambda p, *a, **k: calls.append(p) or real(p, *a, **k))
    entries = hist.get_history(limit=50, printer_index=0)
    assert len(entries) == 50 and all(e["archive_available"] for e in entries)
    assert len(calls) <= 2


def _old_page(h, limit, offset, printer_index):
    params, where, order_by = [], "", " ORDER BY id DESC"
    if printer_index is not None:
        where = " WHERE printer_index=? OR printer_index IS NULL"
        params.append(int(printer_index))
        order_by = " ORDER BY CASE WHEN printer_index IS NULL THEN 1 ELSE 0 END, id DESC"
    params.extend([limit, offset])
    with h._lock, h._connect() as conn:
        rows = conn.execute(
            f"SELECT {_HISTORY_SELECT} FROM print_history{where}{order_by} LIMIT ? OFFSET ?",  # noqa: S608 -- fixed column list
            params,
        ).fetchall()
        return [r["id"] for r in rows]


def test_pages_match_the_previous_ordering(hist):
    for i in range(37):
        _insert(hist, None, printer_index=[0, 1, None][i % 3])
    for printer_index in (0, 1, 2, None):
        for limit, offset in [(5, 0), (5, 10), (50, 0), (7, 11), (5, 12), (5, 30), (5, 100), (1, 24), (1, 25)]:
            got = [e["id"] for e in hist.get_history(limit=limit, offset=offset, printer_index=printer_index)]
            assert got == _old_page(hist, limit, offset, printer_index), (printer_index, limit, offset)
        assert hist.get_count(printer_index=printer_index) == len(_old_page(hist, 1000, 0, printer_index)), (
            printer_index
        )


def test_the_scoped_page_needs_no_sort(hist):
    with hist._lock, hist._connect() as conn:
        plans = [
            " ".join(row[-1] for row in conn.execute("EXPLAIN QUERY PLAN " + sql, params).fetchall())
            for sql, params in hist._scoped_page_queries(0)
        ]
    assert plans and all("TEMP B-TREE" not in p for p in plans), plans


@pytest.mark.parametrize("max_entries", [1, 3, 10, 40, 100])
def test_prune_keeps_the_same_rows_as_before(tmp_path, max_entries):
    h = PrintHistory(db_path=str(tmp_path / "p.db"), max_entries=max_entries, retention_days=0, printer_index=0)
    try:
        with h._lock, h._connect() as conn:
            for i in range(40):
                status = "started" if i in (2, 17, 39) else "finished"  # in-progress prints are never pruned
                conn.execute(
                    "INSERT INTO print_history (filename, status, started_at) VALUES (?, ?, '2026-12-07T00:00:00')",
                    (f"f{i}", status),
                )
            ids = [r[0] for r in conn.execute("SELECT id FROM print_history ORDER BY id DESC")]
            started = {r[0] for r in conn.execute("SELECT id FROM print_history WHERE status='started'")}
        newest = set(ids[:max_entries])
        want = sorted(newest | started)
        h._prune()
        with h._lock, h._connect() as conn:
            got = sorted(r[0] for r in conn.execute("SELECT id FROM print_history"))
        assert got == want
    finally:
        h.close()


def test_a_version_2_database_gets_the_new_indexes(tmp_path):
    import sqlite3

    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.executescript(history_mod._SCHEMA)
    conn.execute("CREATE INDEX idx_task_id ON print_history(task_id)")
    conn.execute("PRAGMA user_version = 2")
    conn.commit()
    conn.close()
    h = PrintHistory(db_path=str(db), printer_index=0)
    try:
        with h._lock, h._connect() as c:
            names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='index'")}
            version = c.execute("PRAGMA user_version").fetchone()[0]
        assert version == 3
        assert "idx_print_history_printer_id" in names
        assert "idx_task_id" not in names
    finally:
        h.close()


def test_only_one_prune_runs_at_a_time(hist, monkeypatch):
    import threading

    started = threading.Event()
    release = threading.Event()
    runs = []
    real = hist._prune_locked

    def slow(*args, **kwargs):
        runs.append(1)
        started.set()
        release.wait(2)
        return real(*args, **kwargs)

    monkeypatch.setattr(hist, "_prune_locked", slow)
    t = threading.Thread(target=hist._prune)
    t.start()
    assert started.wait(2)
    hist._prune()  # another start while one is running: skipped, not queued behind it
    release.set()
    t.join(2)
    assert runs == [1]


class _WriteBetweenStatements:
    """A connection proxy that lets another printer commit after the first statement."""

    def __init__(self, conn, other_write):
        self._conn = conn
        self._other_write = other_write
        self._calls = 0

    def execute(self, *args, **kwargs):
        result = self._conn.execute(*args, **kwargs)
        self._calls += 1
        if self._calls == 1:
            self._other_write()
        return result

    def __getattr__(self, name):
        return getattr(self._conn, name)


def test_a_page_is_one_snapshot_even_when_another_printer_writes(tmp_path):
    """Printers share the database but not a lock: a commit between the page's statements must
    not shift the legacy offset (a skipped or repeated row)."""
    db = str(tmp_path / "shared.db")
    p0 = PrintHistory(db_path=db, max_entries=1000, retention_days=0, printer_index=0)
    p1 = PrintHistory(db_path=db, max_entries=1000, retention_days=0, printer_index=1)
    try:
        for _ in range(6):
            _insert(p0, None, printer_index=0)
        for _ in range(6):
            _insert(p0, None, printer_index=None)
        # Offset 7 lies past the 6 printer rows, so the legacy offset comes from the count: 7 - 6 = 1.
        expected = [e["id"] for e in p0.get_history(limit=4, offset=7, printer_index=0)]

        def other_printer_commits():
            _insert(p1, None, printer_index=0)  # e.g. a row re-scoped to printer 0 by another process

        with p0._lock, p0._connect() as conn, p0._read_snapshot(conn):
            proxy = _WriteBetweenStatements(conn, other_printer_commits)
            got = [r["id"] for r in p0._scoped_page(proxy, 0, 4, 7)]
        assert got == expected
    finally:
        p0.close()
        p1.close()
