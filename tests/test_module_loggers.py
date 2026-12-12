"""QUAL-09 (logging part): every module logs through its own named logger, not the root logger.

The named loggers keep the root logger's handlers (console, `ankerctl.log`, the web console
buffer) and level (`-q`/`-v`) through propagation, so moving a module off the root logger must
not lose a record anywhere.
"""

import importlib
import logging
import re
from pathlib import Path

import pytest

from web.logbuffers import _ConsoleLogBuffer, _ConsoleLogBufferHandler, _ConsoleLogFormatter

ROOT = Path(__file__).resolve().parent.parent
_GENERATED = {"libflagship/amtypes.py", "libflagship/mqtt.py", "libflagship/pppp.py"}

# The modules that logged through `import logging as log` (the root logger) before T-06.3-03.
SWITCHED = [
    "cli.config",
    "cli.model",
    "cli.pppp",
    "cli.util",
    "libflagship.httpapi",
    "libflagship.mqttapi",
    "libflagship.notifications.apprise_client",
    "libflagship.ppppapi",
    "web.lib.service",
]


def _sources():
    for entry in ("ankerctl.py", "cli", "libflagship", "web"):
        path = ROOT / entry
        for file in [path] if path.is_file() else sorted(path.rglob("*.py")):
            if file.relative_to(ROOT).as_posix() not in _GENERATED:
                yield file


def test_no_module_logs_through_the_root_logger():
    offenders = []
    for file in _sources():
        text = file.read_text(encoding="utf-8")
        if re.search(r"^\s*import logging as log\b", text, re.MULTILINE):
            offenders.append(f"{file.relative_to(ROOT)}: import logging as log")
        if re.search(r"\blog\.warn\(", text):
            offenders.append(f"{file.relative_to(ROOT)}: log.warn()")
    assert offenders == []


@pytest.mark.parametrize("name", SWITCHED)
def test_switched_module_uses_its_own_logger(name):
    logger = importlib.import_module(name).log
    assert isinstance(logger, logging.Logger)
    assert logger.name == name
    # NOTSET and propagating: the root logger's level and handlers still decide.
    assert logger.level == logging.NOTSET
    assert logger.propagate


@pytest.fixture
def console_buffer():
    root = logging.getLogger()
    old_level = root.level
    buffer = _ConsoleLogBuffer(max_lines=100)
    handler = _ConsoleLogBufferHandler(buffer)
    handler.setFormatter(_ConsoleLogFormatter())
    root.addHandler(handler)
    try:
        yield root, buffer
    finally:
        root.removeHandler(handler)
        root.setLevel(old_level)


def _lines(buffer):
    return [entry["text"] for entry in buffer.snapshot(limit=100)["entries"]]


@pytest.mark.parametrize("name", [*SWITCHED, "mqtt", "web", "history", "timelapse", "homeassistant", "pppp"])
def test_console_buffer_receives_module_records(console_buffer, name):
    root, buffer = console_buffer
    root.setLevel(logging.INFO)
    logging.getLogger(name).info("info from %s", name)
    logging.getLogger(name).warning("warning from %s", name)
    assert _lines(buffer) == [f"[*] info from {name}", f"[W] warning from {name}"]


@pytest.mark.parametrize("name", SWITCHED)
def test_quiet_level_on_the_root_logger_still_applies(console_buffer, name):
    root, buffer = console_buffer
    root.setLevel(logging.WARNING)  # what `ankerctl.py -q` sets through cli.logfmt.setup_logging
    logger = importlib.import_module(name).log
    logger.info("hidden")
    logger.warning("shown")
    assert _lines(buffer) == ["[W] shown"]


def test_pppp_packet_logging_follows_the_root_level(console_buffer):
    import libflagship.ppppapi as ppppapi

    root, _buffer = console_buffer
    root.setLevel(logging.INFO)
    assert not ppppapi._debug_enabled()
    root.setLevel(logging.DEBUG)
    assert ppppapi._debug_enabled()


def test_switched_modules_reach_ankerctl_log_and_web_log(monkeypatch, tmp_path):
    from cli import logfmt

    root = logging.getLogger()
    old_handlers, old_level = root.handlers[:], root.level
    components = ("mqtt", "web", "history", "timelapse", "homeassistant")
    named = {name: logging.getLogger(name).handlers[:] for name in components}
    root.handlers = []

    def fake_basic_config(*, handlers=None, level=None):
        root.handlers = list(handlers or [])
        root.setLevel(level)

    monkeypatch.setattr(logging, "basicConfig", fake_basic_config)
    try:
        logfmt.setup_logging(level=logging.INFO, log_dir=str(tmp_path))
        importlib.import_module("web.lib.service").log.info("service-message")
        importlib.import_module("libflagship.ppppapi").log.info("pppp-api-message")
        logging.getLogger("mqtt").info("mqtt-message")
    finally:
        for handler in root.handlers:
            handler.close()
        root.handlers, root.level = old_handlers, old_level
        for name, handlers in named.items():
            for handler in logging.getLogger(name).handlers:
                if handler not in handlers:
                    handler.close()
            logging.getLogger(name).handlers = handlers

    ankerctl_log = (tmp_path / "ankerctl.log").read_text()
    # The record names the module now (it said "root" before).
    assert "web.lib.service: service-message" in ankerctl_log
    assert "libflagship.ppppapi: pppp-api-message" in ankerctl_log
    assert "mqtt: mqtt-message" in ankerctl_log
    # web/lib/service.py sits under the "web" component logger, so web.log gets it too.
    assert "service-message" in (tmp_path / "web.log").read_text()
    assert "mqtt-message" in (tmp_path / "mqtt.log").read_text()
    assert "service-message" not in (tmp_path / "mqtt.log").read_text()
