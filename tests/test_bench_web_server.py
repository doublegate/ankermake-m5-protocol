"""The web-server benchmark must measure the whole process tree, also on kernels without
``/proc/<pid>/task/<pid>/children`` (CONFIG_PROC_CHILDREN; the Raspberry Pi OS kernel lacks it),
where it used to count only gunicorn's master and report one process."""

import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="reads /proc (Linux)")

_PATH = Path(__file__).resolve().parent.parent / "benchmarks" / "bench_web_server.py"
_spec = importlib.util.spec_from_file_location("bench_web_server", _PATH)
assert _spec and _spec.loader
bench = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bench)

_PARENT = (
    "import subprocess, sys, time\n"
    "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
    "time.sleep(30)\n"
)


@pytest.fixture
def two_level_tree():
    """A parent with one child (like gunicorn's master and its worker)."""
    proc = subprocess.Popen([sys.executable, "-c", _PARENT])
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not bench._children_from_stat(proc.pid):
            time.sleep(0.05)
        yield proc
    finally:
        for child in bench._children_from_stat(proc.pid):
            with __import__("contextlib").suppress(ProcessLookupError):
                os.kill(child, 9)
        proc.kill()
        proc.wait()


def test_children_are_found_from_proc_stat(two_level_tree):
    assert len(bench._children_from_stat(two_level_tree.pid)) == 1


def test_the_tree_is_complete_without_the_children_file(two_level_tree, monkeypatch):
    real_exists = Path.exists

    def no_children_file(self):
        return False if self.name == "children" else real_exists(self)

    monkeypatch.setattr(Path, "exists", no_children_file)
    assert len(bench._tree(two_level_tree.pid)) == 2
    assert bench._memory_mib(two_level_tree.pid)[2] == 2


def test_a_non_utf8_command_name_does_not_stop_the_scan():
    # /proc/<pid>/stat carries the raw command name; one unrelated process named b"\xff" (Codex on
    # #105) must not abort the scan of every process.
    stat = b"4242 (\xff) S 17 4242 4242 0 -1 4194560 0 0 0 0 0 0 0 0 20 0 1 0 1 0 0"
    assert bench._ppid_from_stat(stat) == 17
    stat = b"4243 (a ) b) S 9 1 1 0"
    assert bench._ppid_from_stat(stat) == 9
