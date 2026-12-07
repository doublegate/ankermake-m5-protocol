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
        try:
            store.close()
        except Exception:  # a test may have closed or broken it on purpose
            pass


@pytest.fixture(autouse=True)
def _fresh_ffmpeg_lookup():
    """web._ffmpeg_path() caches its lookup; a test that stubs shutil.which must not see the
    result of an earlier test."""
    import web

    web._ffmpeg_path_cache_clear()
    yield
    web._ffmpeg_path_cache_clear()


@pytest.fixture(autouse=True)
def _fresh_shared_mjpeg_streams(monkeypatch):
    """Each test gets its own shared-stream registry with a short grace period, so a stream
    one test leaves behind cannot be reused by the next."""
    import web.camera

    monkeypatch.setattr(web.camera, "shared_mjpeg_streams", web.camera.MjpegShareRegistry(grace=0.05))
