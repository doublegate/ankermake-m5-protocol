import contextlib
import sys
from pathlib import Path

import pytest

# Ensure plain `pytest` can import the repo's top-level modules on Windows
# without requiring a manual PYTHONPATH override.
REPO_ROOT = Path(__file__).resolve().parent.parent
repo_root_str = str(REPO_ROOT)
if repo_root_str not in sys.path:
    sys.path.insert(0, repo_root_str)


@pytest.fixture(autouse=True)
def _close_stores_created_by_the_test(monkeypatch):
    """Close every PrintHistory and FilamentStore a test creates.

    Both keep one persistent SQLite connection; Python 3.13+ reports a ResourceWarning for
    every connection that is garbage-collected without close().
    """
    from web.service.filament import FilamentStore
    from web.service.history import PrintHistory

    created = []
    for cls in (PrintHistory, FilamentStore):
        original_init = cls.__init__

        def tracking_init(self, *args, _original_init=original_init, **kwargs):
            _original_init(self, *args, **kwargs)
            created.append(self)

        monkeypatch.setattr(cls, "__init__", tracking_init)
    yield
    for store in created:
        with contextlib.suppress(Exception):  # a test may have closed or broken it on purpose
            store.close()


@pytest.fixture(autouse=True)
def _fresh_ffmpeg_lookup():
    """web.runtime._ffmpeg_path() caches its lookup; a test that stubs shutil.which must not see the
    result of an earlier test."""
    import web

    web.runtime._ffmpeg_path_cache_clear()
    yield
    web.runtime._ffmpeg_path_cache_clear()


@pytest.fixture(autouse=True)
def _no_octoprint_selection():
    """The OctoPrint layer's file selection is process state; no test sees another's."""
    import web.octoprint

    web.octoprint.clear_selection()
    yield
    web.octoprint.clear_selection()


@pytest.fixture(autouse=True)
def _fresh_shared_mjpeg_streams(monkeypatch):
    """Each test gets its own shared-stream registry with a short grace period, so a stream
    one test leaves behind cannot be reused by the next."""
    import web.camera

    monkeypatch.setattr(web.camera, "shared_mjpeg_streams", web.camera.MjpegShareRegistry(grace=0.05))


class FakeClock:
    """A module's view of ``time`` in which sleep() advances monotonic() instead of waiting.

    Everything else is the real time module. Install it with ``fake_clock(module)``; polling
    loops then run through their deadlines in microseconds (QUAL-11: no real sleeps in tests).
    """

    def __init__(self):
        import time

        self._time = time
        self.offset = 0.0
        self.slept = []

    def __getattr__(self, name):
        return getattr(self._time, name)

    def monotonic(self):
        return self._time.monotonic() + self.offset

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.offset += max(0.0, seconds)


@pytest.fixture
def fake_clock(monkeypatch):
    """fake_clock(module) replaces that module's ``time`` with one FakeClock and returns it."""
    clock = FakeClock()

    def install(*modules):
        for module in modules:
            monkeypatch.setattr(module, "time", clock)
        return clock

    return install
