"""Review findings on #38 (code from 1.13.0 and 1.12.0), fixed for 1.14.0.

- A restore into a rollback-journal database that another connection is reading waited
  forever: sqlite3's backup() retries a busy destination without a limit.
- The Apprise client does not follow redirects (SSRF hardening), but requests treats a 3xx as
  ok, so a redirected notification was reported as sent and a redirected attachment was
  attached as its redirect body.
"""

import io
import sqlite3
import threading
import time

import pytest
import requests

import cli.backup as backup
from libflagship.notifications.apprise_client import AppriseClient


def _db(path, rows):
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE t (x)")
    conn.executemany("INSERT INTO t VALUES (?)", [(r,) for r in rows])
    conn.commit()
    conn.close()


def test_restore_into_a_database_being_read_gives_up_instead_of_hanging(tmp_path, monkeypatch):
    snapshot, live = tmp_path / "snap.db", tmp_path / "live.db"
    _db(snapshot, [1, 2, 3])
    _db(live, [9])
    monkeypatch.setattr(backup, "_LOCK_WAIT_SEC", 0.5)
    reader = sqlite3.connect(live, isolation_level=None)
    reader.execute("BEGIN")
    reader.execute("SELECT * FROM t").fetchall()  # holds a read lock (rollback journal)
    result = {}

    def run():
        try:
            backup._restore_database(snapshot, live)
            result["ok"] = True
        except sqlite3.OperationalError as exc:
            result["error"] = str(exc)

    worker = threading.Thread(target=run, daemon=True)
    started = time.monotonic()
    worker.start()
    worker.join(5.0)
    try:
        assert not worker.is_alive(), "restore hung on a busy destination"
        assert time.monotonic() - started < 3.0
        assert "locked" in result.get("error", "")
    finally:
        reader.execute("ROLLBACK")
        reader.close()
    assert [r[0] for r in sqlite3.connect(live).execute("SELECT x FROM t")] == [9]  # untouched


def test_restore_still_works_without_a_reader(tmp_path):
    snapshot, live = tmp_path / "snap.db", tmp_path / "live.db"
    _db(snapshot, [1, 2, 3])
    _db(live, [9])
    backup._restore_database(snapshot, live)
    assert [r[0] for r in sqlite3.connect(live).execute("SELECT x FROM t")] == [1, 2, 3]


def _response(status, body=b"", headers=None):
    r = requests.Response()
    r.status_code = status
    r._content = body
    r.raw = io.BytesIO(body)  # a real response always has its body stream
    r.headers.update(headers or {})
    r.reason = "Found" if 300 <= status < 400 else "OK"
    return r


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_a_redirected_notification_is_not_reported_as_sent(status):
    ok, message = AppriseClient._parse_response(None, _response(status, headers={"Location": "http://x"}))
    assert ok is False
    assert "redirect" in message.lower()


def test_a_redirected_attachment_is_skipped(monkeypatch):
    client = AppriseClient.__new__(AppriseClient)
    client._timeout = 5
    calls = []
    monkeypatch.setattr("libflagship.notifications.apprise_client.check_untrusted_url", lambda url: None)
    monkeypatch.setattr(
        requests, "get", lambda *a, **k: _response(302, b"<html>moved</html>", {"Location": "http://x"})
    )

    def fake_post(url, data=None, files=None, **kw):
        calls.append(files)
        return _response(200, b'{"success": true}')

    monkeypatch.setattr(requests, "post", fake_post)
    result = client._post_with_attachments(
        "http://apprise.example/notify/k", "t", "b", None, ["https://cdn.example/preview.png"]
    )
    assert result is None  # no attachment left, so nothing is sent with the redirect body
    assert calls == []


def test_a_late_but_completed_copy_is_not_reported_as_failed(tmp_path, monkeypatch):
    """backup() also calls the progress callback with SQLITE_DONE after the copy has committed.
    Raising then reported a successful restore as failed, and restore() skipped rolling that
    database back (review of #39)."""
    snapshot, live = tmp_path / "snap.db", tmp_path / "live.db"
    _db(snapshot, [1, 2, 3])
    _db(live, [9])
    clock = iter([0.0] + [1e9] * 1000)  # the deadline is set, then everything is "late"
    monkeypatch.setattr(backup.time, "monotonic", lambda: next(clock))
    backup._restore_database(snapshot, live)  # must not raise
    assert [r[0] for r in sqlite3.connect(live).execute("SELECT x FROM t")] == [1, 2, 3]


def test_the_deadline_starts_after_the_lock_check(tmp_path, monkeypatch):
    """The lock check may itself wait up to _LOCK_WAIT_SEC; the copy gets its own budget."""
    import inspect

    src = inspect.getsource(backup._restore_database)
    assert src.index('dst.execute("ROLLBACK")') < src.index("deadline = time.monotonic()")
