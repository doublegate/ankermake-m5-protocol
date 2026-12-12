"""/ws/ctrl message handling, message by message (pinned for T-07.6-02).

The handler greets the client, then applies light, video profile/quality and video_enabled
changes from each JSON object it receives, ignoring anything malformed. These tests record what
reaches the video service for each kind of message, so splitting the handler cannot change it.
"""

import contextlib
import json

import pytest
from simple_websocket import ConnectionClosed

import web as web_module
from web import auth, runtime


def _handler():
    return web_module.app.view_functions["ws.ctrl"].__closure__[0].cell_contents


class FakeSock:
    def __init__(self, receives):
        self.receives = list(receives)
        self.sent = []

    def send(self, data):
        self.sent.append(json.loads(data))

    def receive(self):
        item = self.receives.pop(0) if self.receives else None
        if isinstance(item, BaseException):
            raise item
        return item


class FakeVideo:
    def __init__(self, calls, profile="hd"):
        self.calls = calls
        self.saved_video_profile_id = profile

    def api_video_profile(self, value):
        self.calls.append(("profile", value))

    def api_video_mode(self, value):
        self.calls.append(("mode", value))

    def set_video_enabled(self, value):
        self.calls.append(("enabled", value))


@pytest.fixture
def ctrl(monkeypatch):
    calls = []
    state = {"video": FakeVideo(calls), "login": True, "unsupported": False, "auth": True}

    @contextlib.contextmanager
    def borrow(index):
        calls.append(("borrow", index))
        yield state["video"]

    monkeypatch.setattr(runtime, "_requested_printer_index", lambda default=None: 2)
    monkeypatch.setattr(runtime, "_printer_is_unsupported", lambda printer_index=None: state["unsupported"])
    monkeypatch.setattr(runtime, "get_video_service", lambda index=None: state["video"])
    monkeypatch.setattr(runtime, "borrow_videoqueue", borrow)
    monkeypatch.setattr(runtime, "set_printer_light_state", lambda value, index: calls.append(("light", value, index)))
    monkeypatch.setattr(auth, "_validate_ws_auth", lambda sock: state["auth"])
    old_login = web_module.app.config.get("login")

    def run(*receives):
        web_module.app.config["login"] = state["login"]
        sock = FakeSock(receives)
        try:
            with web_module.app.test_request_context():
                _handler()(sock)
        finally:
            web_module.app.config["login"] = old_login
        return sock.sent, calls

    run.state = state
    return run


def test_the_client_is_greeted_with_the_saved_video_profile(ctrl):
    sent, calls = ctrl()
    assert sent == [{"ankerctl": 1}, {"video_profile": "hd"}]
    assert calls == []


def test_without_a_saved_profile_the_default_is_announced(ctrl):
    ctrl.state["video"].saved_video_profile_id = None
    sent, _ = ctrl()
    assert sent[1] == {"video_profile": web_module.service.video.VIDEO_PROFILE_DEFAULT_ID}


def test_without_a_video_service_only_the_greeting_is_sent(ctrl):
    ctrl.state["video"] = None
    sent, calls = ctrl(json.dumps({"light": True}), json.dumps({"video_enabled": True}))
    assert sent == [{"ankerctl": 1}]
    assert calls == [("light", True, 2)]


@pytest.mark.parametrize("gate", ["login", "unsupported", "auth"])
def test_a_closed_gate_sends_nothing(ctrl, gate):
    ctrl.state[gate] = gate == "unsupported"
    sent, calls = ctrl(json.dumps({"light": True}))
    assert (sent, calls) == ([], [])


@pytest.mark.parametrize(
    "message, expected",
    [
        ({"light": True}, [("light", True, 2)]),
        ({"light": "on"}, []),
        ({"video_profile": "sd"}, [("borrow", 2), ("profile", "sd")]),
        ({"video_profile": 3}, []),
        ({"quality": 1}, [("borrow", 2), ("mode", 1)]),
        ({"quality": True}, []),
        ({"quality": "1"}, []),
        ({"video_profile": "sd", "quality": 1}, [("borrow", 2), ("profile", "sd")]),
        ({"video_profile": 3, "quality": 1}, []),
        ({"video_enabled": False}, [("enabled", False)]),
        ({"video_enabled": "no"}, []),
        (
            {"light": False, "quality": 0, "video_enabled": True},
            [("light", False, 2), ("borrow", 2), ("mode", 0), ("enabled", True)],
        ),
        ({"something": 1}, []),
    ],
)
def test_each_message_reaches_the_video_service(ctrl, message, expected):
    _, calls = ctrl(json.dumps(message))
    assert calls == expected


@pytest.mark.parametrize(
    "bad",
    ["not json", "123", "null", '"light"', "[1]", RuntimeError("socket hiccup")],
)
def test_malformed_input_is_skipped_and_the_next_message_still_applies(ctrl, bad):
    _, calls = ctrl(bad, json.dumps({"light": True}))
    assert calls == [("light", True, 2)]


def test_an_invalid_video_enabled_does_not_stop_the_loop(ctrl):
    _, calls = ctrl(json.dumps({"video_enabled": 1}), json.dumps({"light": True}))
    assert calls == [("light", True, 2)]


def test_a_closed_connection_ends_the_handler(ctrl):
    _, calls = ctrl(ConnectionClosed(), json.dumps({"light": True}))
    assert calls == []
