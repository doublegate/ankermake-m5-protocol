"""lifecycle.register_services(): which services a (re)load registers, keeps and retires
(pinned for T-07.6-02).

A fake service manager records every register, stop and unregister, so the whole decision
(supported printers, camera-less models, services still referenced, legacy names) is visible.
"""

import contextlib
from types import SimpleNamespace

import pytest

import web
import web.service.filetransfer
import web.service.mqtt
import web.service.pppp
import web.service.video
from web import lifecycle

M5, M5C, UV = "V8111", "V8110", "V8260"


class FakeService:
    def __init__(self, log, name, *, stop_error=None):
        self.log, self.name, self.stop_error = log, name, stop_error

    def start(self):
        self.log.append(("start", self.name))

    def stop(self):
        self.log.append(("stop", self.name))

    def await_stopped(self):
        if self.stop_error:
            raise self.stop_error
        self.log.append(("stopped", self.name))


class FakeManager:
    def __init__(self, log, existing=(), refs=None, stop_errors=()):
        self.log = log
        self.svcs = {
            name: FakeService(log, name, stop_error=RuntimeError("slow") if name in stop_errors else None)
            for name in existing
        }
        self.refs = {name: 0 for name in existing}
        self.refs.update(refs or {})

    def __contains__(self, name):
        return name in self.svcs

    def register(self, name, svc):
        self.log.append(("register", name, type(svc).__name__))
        self.svcs[name] = svc
        self.refs[name] = 0

    def unregister(self, name):
        self.log.append(("unregister", name))
        del self.svcs[name]


class Manager:
    def __init__(self, cfg):
        self.cfg = cfg

    @contextlib.contextmanager
    def open(self):
        yield self.cfg


@pytest.fixture
def register(monkeypatch):
    def make(kind):
        class Stub:
            def __init__(self, printer_index=None):
                self.printer_index = printer_index

            def start(self):
                run.log.append(("start", f"{kind}:{self.printer_index}"))

        Stub.__name__ = kind
        return Stub

    monkeypatch.setattr(web.service.mqtt, "MqttQueue", make("MqttQueue"))
    monkeypatch.setattr(web.service.pppp, "PPPPService", make("PPPPService"))
    monkeypatch.setattr(web.service.video, "VideoQueue", make("VideoQueue"))
    monkeypatch.setattr(web.service.filetransfer, "FileTransferService", make("FileTransferService"))

    def run(models, *, existing=(), refs=None, stop_errors=(), config="ok"):
        run.log = []
        manager = FakeManager(run.log, existing, refs, stop_errors)
        monkeypatch.setattr(web.app, "svc", manager)
        if config == "none":
            monkeypatch.setitem(web.app.config, "config", None)
        elif config == "empty":
            monkeypatch.setitem(web.app.config, "config", Manager(None))
        else:
            printers = [SimpleNamespace(model=m) for m in models]
            monkeypatch.setitem(web.app.config, "config", Manager(SimpleNamespace(printers=printers)))
        lifecycle.register_services(web.app)
        return run.log

    return run


def test_without_a_config_nothing_happens(register):
    assert register([], existing=["mqttqueue:0"], config="none") == []
    assert register([], existing=["mqttqueue:0"], config="empty") == []


def test_a_first_load_registers_every_service(register):
    assert register([M5, M5C, UV]) == [
        ("register", "filetransfer", "FileTransferService"),
        ("register", "pppp:0", "PPPPService"),
        ("register", "videoqueue:0", "VideoQueue"),
        ("register", "mqttqueue:0", "MqttQueue"),
        ("start", "MqttQueue:0"),
        ("register", "mqttqueue:1", "MqttQueue"),
        ("start", "MqttQueue:1"),
    ]


def test_a_reload_keeps_what_is_still_wanted(register):
    existing = ["filetransfer", "pppp:0", "videoqueue:0", "mqttqueue:0"]
    assert register([M5], existing=existing) == []


def test_services_of_removed_printers_are_retired(register):
    existing = [
        "filetransfer",
        "mqttqueue:0",
        "mqttqueue:1",
        "pppp:1",
        "videoqueue:1",
        "mqttqueue",
        "pppp",
        "videoqueue",
    ]
    assert register([M5], existing=existing) == [
        ("stop", "mqttqueue:1"),
        ("stopped", "mqttqueue:1"),
        ("unregister", "mqttqueue:1"),
        ("stop", "mqttqueue"),
        ("stopped", "mqttqueue"),
        ("unregister", "mqttqueue"),
        ("stop", "videoqueue:1"),
        ("stopped", "videoqueue:1"),
        ("unregister", "videoqueue:1"),
        ("stop", "videoqueue"),
        ("stopped", "videoqueue"),
        ("unregister", "videoqueue"),
        ("stop", "pppp:1"),
        ("stopped", "pppp:1"),
        ("unregister", "pppp:1"),
        ("stop", "pppp"),
        ("stopped", "pppp"),
        ("unregister", "pppp"),
        ("register", "pppp:0", "PPPPService"),
        ("register", "videoqueue:0", "VideoQueue"),
    ]


def test_referenced_services_are_kept_until_the_next_reload(register, caplog):
    existing = ["mqttqueue:1", "videoqueue:1", "pppp:1"]
    log = register([], existing=existing, refs={"mqttqueue:1": 2, "videoqueue:1": 1, "pppp:1": 1})
    assert log == []
    messages = [r.getMessage() for r in caplog.records]
    assert "Skipping stop of MQTT service 'mqttqueue:1': 2 active reference(s); will retry on next reload" in messages
    assert "Skipping stop of video service 'videoqueue:1': 1 active reference(s); will retry on next reload" in messages
    assert "Skipping stop of PPPP service 'pppp:1': 1 active reference(s); will retry on next reload" in messages


def test_a_slow_stop_still_unregisters(register):
    log = register([], existing=["mqttqueue:3", "pppp:3"], stop_errors={"mqttqueue:3", "pppp:3"})
    assert log == [("stop", "mqttqueue:3"), ("unregister", "mqttqueue:3"), ("stop", "pppp:3"), ("unregister", "pppp:3")]


def test_only_unsupported_printers_register_nothing(register):
    assert register([UV], existing=["mqttqueue:0"]) == [
        ("stop", "mqttqueue:0"),
        ("stopped", "mqttqueue:0"),
        ("unregister", "mqttqueue:0"),
    ]
