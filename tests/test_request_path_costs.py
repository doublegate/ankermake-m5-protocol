"""Per-request work on the web paths (T-05.2-02): log/alert polls take only the new tail, the
ffmpeg lookup is not repeated per request, and static page data is serialised once."""

import random

import pytest

import web


def _oracle_snapshot(entries, *, limit, after_id, max_lines):
    """The pre-T-05.2-02 algorithm: copy everything, scan everything."""
    limit = max(1, min(int(limit), max_lines or 1))
    first_id = entries[0]["id"] if entries else 0
    last_id = entries[-1]["id"] if entries else 0
    truncated = False
    if after_id is None:
        selected = entries[-limit:]
    else:
        try:
            after_id = int(after_id)
        except (TypeError, ValueError):
            after_id = 0
        if entries and after_id < first_id - 1:
            truncated = True
        selected = [entry for entry in entries if entry["id"] > after_id]
        if len(selected) > limit:
            truncated = True
            selected = selected[-limit:]
    return [dict(e) for e in selected], first_id, last_id, truncated


@pytest.mark.parametrize("seed", range(40))
def test_console_snapshot_matches_the_full_scan(seed):
    rng = random.Random(seed)  # noqa: S311 -- seeded test data, not security
    buf = web.logbuffers._ConsoleLogBuffer(max_lines=rng.choice([1, 5, 50, 2000]))
    for i in range(rng.randint(0, 120)):
        buf.append(f"line {i}")
    entries = list(buf._entries)
    last = entries[-1]["id"] if entries else 0
    for after_id in (None, "junk", -5, 0, 1, last - 3, last - 1, last, last + 7, rng.randint(-10, last + 10)):
        limit = rng.choice([1, 3, 200, 5000])
        got = buf.snapshot(limit=limit, after_id=after_id)
        want = _oracle_snapshot(entries, limit=limit, after_id=after_id, max_lines=buf.max_lines)
        assert (got["entries"], got["first_id"], got["last_id"], got["truncated"]) == want
        assert got["next_after"] == got["last_id"]
        assert got["max_lines"] == buf.max_lines


@pytest.mark.parametrize("seed", range(20))
def test_alert_snapshot_matches_the_full_scan(seed):
    rng = random.Random(seed)  # noqa: S311 -- seeded test data, not security
    buf = web.logbuffers._PrinterAlertBuffer(max_entries=rng.choice([1, 10, 100]))
    for i in range(rng.randint(0, 60)):
        buf.append(printer_index=0, printer_name="M5", alert_type="t", title=f"a{i}", message=f"m{i}", cooldown_sec=0)
    entries = list(buf._entries)
    last = entries[-1]["id"] if entries else 0
    for after_id in (None, "x", 0, last - 2, last, last + 1):
        limit = rng.choice([1, 5, 50])
        got = buf.snapshot(limit=limit, after_id=after_id)
        want = _oracle_snapshot(entries, limit=limit, after_id=after_id, max_lines=buf.max_entries)
        assert (got["entries"], got["first_id"], got["last_id"], got["truncated"]) == want


def test_snapshot_entries_are_copies():
    buf = web.logbuffers._ConsoleLogBuffer(max_lines=10)
    buf.append("original")
    snap = buf.snapshot()
    snap["entries"][0]["text"] = "changed by the caller"
    assert buf.snapshot()["entries"][0]["text"] == "original"


def test_an_idle_poll_does_not_copy_the_buffer(monkeypatch):
    buf = web.logbuffers._ConsoleLogBuffer(max_lines=2000)
    for i in range(2000):
        buf.append(f"line {i}")
    last = buf.snapshot(limit=1)["last_id"]

    class NoCopy(type(buf._entries)):
        def __iter__(self):
            raise AssertionError("copied the whole buffer for an idle poll")

    buf._entries = NoCopy(buf._entries, maxlen=buf._entries.maxlen)
    assert buf.snapshot(after_id=last)["entries"] == []


def test_the_ffmpeg_lookup_is_cached(monkeypatch):
    calls = []
    monkeypatch.setattr(web.runtime.shutil, "which", lambda name: calls.append(name) or "/usr/bin/ffmpeg")
    monkeypatch.setattr(web.runtime.os.path, "isfile", lambda p: True)
    web.runtime._ffmpeg_path_cache_clear()
    for _ in range(5):
        assert web.runtime._ffmpeg_path() == "/usr/bin/ffmpeg"
    assert calls == ["ffmpeg"]


def test_a_removed_ffmpeg_is_noticed(monkeypatch):
    present = {"/usr/bin/ffmpeg": True}
    found = ["/usr/bin/ffmpeg"]
    monkeypatch.setattr(web.runtime.shutil, "which", lambda name: found[0])
    monkeypatch.setattr(web.runtime.os.path, "isfile", lambda p: present.get(p, False))
    web.runtime._ffmpeg_path_cache_clear()
    assert web.runtime._ffmpeg_path() == "/usr/bin/ffmpeg"
    present["/usr/bin/ffmpeg"] = False
    found[0] = None
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    assert web.runtime._ffmpeg_path() is None


def test_a_missing_ffmpeg_is_looked_up_again_later(monkeypatch):
    clock = [1000.0]
    found = [None]
    monkeypatch.setattr(web.runtime.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(web.runtime.shutil, "which", lambda name: found[0])
    monkeypatch.setattr(web.runtime.os.path, "isfile", lambda p: p == "/usr/bin/ffmpeg")
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    web.runtime._ffmpeg_path_cache_clear()
    assert web.runtime._ffmpeg_path() is None
    found[0] = "/usr/bin/ffmpeg"  # installed while ankerctl runs
    clock[0] += 61
    assert web.runtime._ffmpeg_path() == "/usr/bin/ffmpeg"


def test_country_codes_are_serialised_once():
    import json

    import cli.countrycodes

    assert json.loads(web.routes.config._COUNTRY_CODES_JSON) == cli.countrycodes.country_codes


def test_the_cli_modules_load_without_flask():
    """CLI commands never serve HTTP; importing Flask cost them about 44 ms (T-05.2-03)."""
    import subprocess
    import sys

    code = "import sys, cli.config, cli.mqtt, cli.pppp, cli.util; print('flask' in sys.modules)"
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True, cwd=web.ROOT_DIR
    ).stdout.strip()
    assert out == "False"
