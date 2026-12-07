#!/usr/bin/env python3
"""Print-history benchmark (T-05.3-01, T-05.3-02): page reads with archive checks, counts,
pruning and WAL growth, on a database of 500 and 5,000 rows with archived files.

    python benchmarks/bench_history.py            # table
    python benchmarks/bench_history.py --json

Also prints SQLite's query plan for the scoped history page and count, so a temporary
B-tree sort or a full scan shows up next to the numbers.
"""

import argparse
import json
import logging
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.getcwd())

from web.service.history import _HISTORY_SELECT, PrintHistory


def _make(root, rows):
    db = root / f"history-{rows}.db"
    hist = PrintHistory(db_path=str(db), max_entries=rows * 2, retention_days=0, printer_index=0)
    archive_dir = Path(hist._archive_dir)
    archive_dir.mkdir(parents=True, exist_ok=True)
    with hist._lock, hist._connect() as conn:
        for i in range(rows):
            name = f"20261207_000000_{i:08x}_part{i}.gcode"
            if i % 2 == 0:  # half the rows have an archive on disk, with a thumbnail
                (archive_dir / name).write_bytes(b"G28\n")
                (archive_dir / (name + ".thumbnail.png")).write_bytes(b"png")
            printer_index = None if i % 10 == 0 else (i % 2)  # some legacy rows without a printer
            conn.execute(
                "INSERT INTO print_history (filename, status, started_at, finished_at, printer_index, "
                "task_id, archive_relpath, archive_size) VALUES (?, 'finished', ?, ?, ?, ?, ?, 4)",
                (f"part{i}.gcode", "2026-12-07T00:00:00", "2026-12-07T01:00:00", printer_index, f"t{i}", name),
            )
    return hist, db


def _per_call(fn, n):
    samples = []
    for _ in range(5):
        t0 = time.perf_counter()
        for _ in range(n):
            fn()
        samples.append((time.perf_counter() - t0) / n * 1000)
    return round(statistics.median(samples), 3)


def _plan(hist, sql, params):
    with hist._lock, hist._connect() as conn:
        return [row[-1] for row in conn.execute("EXPLAIN QUERY PLAN " + sql, params).fetchall()]


def bench(rows, root):
    hist, db = _make(root, rows)
    out = {
        f"{rows}_get_history_page1_ms": _per_call(lambda: hist.get_history(limit=50, offset=0, printer_index=0), 50),
        f"{rows}_get_history_page3_ms": _per_call(lambda: hist.get_history(limit=50, offset=100, printer_index=0), 50),
        f"{rows}_get_history_all_ms": _per_call(lambda: hist.get_history(limit=50, offset=0), 50),
        f"{rows}_get_count_ms": _per_call(lambda: hist.get_count(printer_index=0), 200),
        f"{rows}_prune_noop_ms": _per_call(hist._prune, 50),
    }
    wal = Path(str(db) + "-wal")
    hist._prune()
    with hist._lock, hist._connect() as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    before = wal.stat().st_size if wal.exists() else 0
    for i in range(50):
        hist.record_start(f"cycle{i}.gcode", task_id=f"c{i}")
        hist.record_finish(task_id=f"c{i}")
    time.sleep(0.5)  # let background prune threads finish
    after = wal.stat().st_size if wal.exists() else 0
    out[f"{rows}_wal_growth_kib_50_prints"] = round((after - before) / 1024, 1)
    out[f"{rows}_plan_history_scoped"] = (
        [step for sql, params in hist._scoped_page_queries(0) for step in _plan(hist, sql, params)]
        if hasattr(hist, "_scoped_page_queries")
        else _plan(
            hist,
            f"SELECT {_HISTORY_SELECT} FROM print_history WHERE printer_index=? OR printer_index IS NULL "  # noqa: S608
            "ORDER BY CASE WHEN printer_index IS NULL THEN 1 ELSE 0 END, id DESC LIMIT 50",
            (0,),
        )
    )
    hist.close()
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    logging.disable(logging.WARNING)
    root = Path(tempfile.mkdtemp(prefix="bench-history-"))
    results = {}
    for rows in (500, 5000):
        results.update(bench(rows, root))
    if args.json:
        print(json.dumps(results, indent=1))
    else:
        for key, value in results.items():
            print(f"{key:34} {value}")


if __name__ == "__main__":
    main()
