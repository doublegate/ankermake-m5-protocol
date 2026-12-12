"""A server reachable beyond loopback without an API key is warned about at startup (OPS-12).

v1.x keeps the bind address and the optional key for compatibility; the warning makes the
unsafe combination visible (the Docker image and the add-on bind 0.0.0.0 by default). v2.0.0
changes the defaults (OctoPrint-RPi T-12.1-04, T-12.1-07).
"""

import logging
from contextlib import contextmanager

import pytest

import web
from web.hosts import exposure_warning


@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.53", "::1", "localhost", "LOCALHOST", "[::1]"])
def test_loopback_without_a_key_is_fine(host):
    assert exposure_warning(host, 4470, api_key=None) is None


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "", "192.0.2.10", "100.64.0.7", "fe80::1", "pi.lan"])
def test_reachable_address_without_a_key_is_warned(host):
    message = exposure_warning(host, 4470, api_key=None)
    assert message and "API key" in message and "4470" in message


@pytest.mark.parametrize("host", ["0.0.0.0", "192.0.2.10"])
def test_a_key_makes_any_address_acceptable(host):
    assert exposure_warning(host, 4470, api_key="k" * 32) is None


class _EmptyConfig:
    """A config manager with no account yet (a fresh container)."""

    def __init__(self, root):
        self.config_root = root

    @contextmanager
    def open(self):
        yield None


@pytest.mark.parametrize(("host", "api_key", "warned"), [("0.0.0.0", None, True), ("127.0.0.1", None, False)])
def test_webserver_startup_logs_the_warning(monkeypatch, caplog, tmp_path, host, api_key, warned):
    """The real startup path: web.webserver() warns before it serves, and only when exposed."""
    keys = ["config", "api_key", "login", "printer_index", "insecure", "video_supported", "unsupported_device"]
    saved = {key: web.app.config.get(key) for key in keys}
    saved_filaments = getattr(web.app, "filaments", None)
    runs = []
    monkeypatch.setattr("web.lifecycle.register_services", lambda flask_app: None)
    monkeypatch.setattr("web.cli.config.resolve_api_key", lambda config: api_key)
    monkeypatch.setattr("web.app.run", lambda host, port: runs.append((host, port)))
    monkeypatch.setattr("web.app.context_processor", lambda func: func)
    try:
        with caplog.at_level(logging.WARNING, logger="web"):
            web.webserver(_EmptyConfig(tmp_path), 0, host, 4470)
    finally:
        for key, value in saved.items():
            web.app.config[key] = value
        if getattr(web.app, "filaments", None) is not saved_filaments:
            web.app.filaments.close()
            web.app.filaments = saved_filaments
    assert runs == [(host, 4470)]
    exposed = [r for r in caplog.records if r.levelno == logging.WARNING and "API key" in r.getMessage()]
    assert bool(exposed) is warned
