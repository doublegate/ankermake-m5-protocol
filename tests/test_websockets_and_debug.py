import json
from contextlib import contextmanager
from datetime import datetime
from types import SimpleNamespace

from simple_websocket.errors import ConnectionClosed

import web as web_module
from cli.model import Account, Config, Printer
from web.routes.ws import _pppp_probe_interval

API_KEY = "secret-key-123456"


def _printer(sn="SN1", name="Printer", model="V8111"):
    return Printer(
        id=sn,
        sn=sn,
        name=name,
        model=model,
        create_time=datetime(2024, 1, 1, 12, 0, 0),
        update_time=datetime(2024, 1, 1, 12, 0, 0),
        wifi_mac="aabbccddeeff",
        ip_addr="192.168.1.10",
        mqtt_key=b"\x01\x02",
        api_hosts=["api.example"],
        p2p_hosts=["p2p.example"],
        p2p_duid=f"duid-{sn}",
        p2p_key="secret",
    )


class FakeConfigManager:
    def __init__(self, cfg):
        self.cfg = cfg

    @contextmanager
    def open(self):
        yield self.cfg

    @contextmanager
    def modify(self):
        yield self.cfg


class FakeSock:
    def __init__(self, receives=None, close_after_sends=None):
        self.receives = list(receives or [])
        self.sent = []
        self.close_after_sends = close_after_sends

    def send(self, data):
        self.sent.append(data)
        if self.close_after_sends is not None and len(self.sent) >= self.close_after_sends:
            raise ConnectionClosed()

    def receive(self):
        if not self.receives:
            return None
        value = self.receives.pop(0)
        if isinstance(value, Exception):
            raise value
        return value


class FakeServices:
    def __init__(self, *, streams=None, borrowed=None, svcs=None, refs=None):
        self._streams = streams or {}
        self._borrowed = borrowed or {}
        self.svcs = svcs or {}
        self.refs = refs or {}

    def stream(self, name, **kwargs):
        yield from self._streams.get(name, [])

    @contextmanager
    def borrow(self, name, timeout=None):
        yield self._borrowed.get(name)


def _base_config():
    return Config(
        account=Account(
            auth_token="token",
            region="eu",
            user_id="user-1",
            email="user@example.com",
        ),
        printers=[_printer("SN1", "Printer 1"), _printer("SN2", "Printer 2")],
    )


def _ws_handler(module, name):
    """The websocket handler function behind route ``name`` of blueprint ``ws``."""
    return module.app.view_functions[f"ws.{name}"].__closure__[0].cell_contents


def _install_app_state(module, **values):
    app = module.app
    keys = [
        "config",
        "api_key",
        "login",
        "printer_index",
        "video_supported",
        "unsupported_device",
    ]
    old_values = {key: app.config.get(key) for key in keys}
    old_svc = app.svc
    app.config.update(
        {
            "config": FakeConfigManager(_base_config()),
            "api_key": None,
            "login": True,
            "printer_index": 0,
            "video_supported": True,
            "unsupported_device": False,
        }
    )
    for key, value in values.items():
        if key == "svc":
            app.svc = value
        else:
            app.config[key] = value
    return old_values, old_svc


def _restore_app_state(module, old_values, old_svc):
    module.app.svc = old_svc
    for key, value in old_values.items():
        module.app.config[key] = value


def test_mqtt_and_upload_websockets_forward_stream_messages():
    sock = FakeSock()
    mqtt_name = web_module.runtime.mqtt_service_name(0)
    services = FakeServices(
        streams={
            mqtt_name: [{"hello": "mqtt"}],
            "filetransfer": [{"status": "done"}],
        }
    )
    old_values, old_svc = _install_app_state(web_module, svc=services)

    try:
        _ws_handler(web_module, "mqtt")(sock)
        _ws_handler(web_module, "upload")(sock)
    finally:
        _restore_app_state(web_module, old_values, old_svc)

    assert sock.sent == [
        json.dumps({"hello": "mqtt"}),
        json.dumps({"status": "done"}),
    ]


def test_video_websocket_toggles_streaming_and_ctrl_dispatches_commands():
    set_enabled = []
    viewer_events = []
    light_calls = []
    profile_calls = []
    quality_calls = []
    videoqueue = SimpleNamespace(
        saved_video_profile_id="balanced",
        set_video_enabled=lambda enabled: set_enabled.append(enabled),
        viewer_connected=lambda: viewer_events.append("connect"),
        viewer_disconnected=lambda: viewer_events.append("disconnect"),
        api_light_state=lambda enabled: light_calls.append(enabled),
        api_video_profile=lambda profile: profile_calls.append(profile),
        api_video_mode=lambda quality: quality_calls.append(quality),
    )
    services = FakeServices(
        streams={"videoqueue": [SimpleNamespace(data=b"frame-1"), SimpleNamespace(data=b"frame-2")]},
        borrowed={"videoqueue": videoqueue},
        svcs={"videoqueue": videoqueue},
        refs={"videoqueue": 0},
    )
    old_values, old_svc = _install_app_state(web_module, svc=services)

    try:
        video_sock = FakeSock()
        _ws_handler(web_module, "video")(video_sock)

        ctrl_sock = FakeSock(
            receives=[
                json.dumps({"light": True}),
                json.dumps({"video_profile": "smooth"}),
                json.dumps({"quality": 2}),
                json.dumps({"video_enabled": False}),
                None,
            ]
        )
        _ws_handler(web_module, "ctrl")(ctrl_sock)
    finally:
        _restore_app_state(web_module, old_values, old_svc)

    assert video_sock.sent == [b"frame-1", b"frame-2"]
    assert viewer_events == ["connect", "disconnect"]
    assert set_enabled == [False]
    assert json.loads(ctrl_sock.sent[0]) == {"ankerctl": 1}
    assert json.loads(ctrl_sock.sent[1]) == {"video_profile": "balanced"}
    assert light_calls == [True]
    assert profile_calls == ["smooth"]
    assert quality_calls == [2]


def test_ctrl_light_prefers_videoqueue_light_path_when_available():
    light_calls = []
    videoqueue_calls = []

    videoqueue = SimpleNamespace(
        saved_video_profile_id="hd",
        api_light_state=lambda enabled: videoqueue_calls.append(enabled),
    )
    pppp = SimpleNamespace(
        name="pppp",
        connected=True,
        api_command=lambda command_type, **kwargs: light_calls.append((command_type, kwargs)),
    )
    services = FakeServices(
        svcs={
            "videoqueue": videoqueue,
            "pppp": pppp,
        },
        refs={
            "videoqueue": 0,
            "pppp": 0,
        },
    )
    old_values, old_svc = _install_app_state(web_module, svc=services)

    try:
        ctrl_sock = FakeSock(
            receives=[
                json.dumps({"light": True}),
                None,
            ]
        )
        _ws_handler(web_module, "ctrl")(ctrl_sock)
    finally:
        _restore_app_state(web_module, old_values, old_svc)

    assert light_calls == []
    assert videoqueue_calls == [True]
    assert videoqueue.saved_light_state is True


def test_ctrl_light_uses_active_pppp_without_videoqueue():
    light_calls = []
    pppp = SimpleNamespace(
        name="pppp",
        connected=True,
        api_command=lambda command_type, **kwargs: light_calls.append((command_type, kwargs)),
    )
    services = FakeServices(
        svcs={
            "pppp": pppp,
        },
        refs={
            "pppp": 0,
        },
    )
    old_values, old_svc = _install_app_state(web_module, svc=services)

    try:
        ctrl_sock = FakeSock(
            receives=[
                json.dumps({"light": True}),
                None,
            ]
        )
        _ws_handler(web_module, "ctrl")(ctrl_sock)
    finally:
        _restore_app_state(web_module, old_values, old_svc)

    assert light_calls == [(web_module.runtime.P2PSubCmdType.LIGHT_STATE_SWITCH, {"data": {"open": True}})]


def test_ctrl_survives_unexpected_error_and_keeps_processing():
    light_calls = []
    videoqueue = SimpleNamespace(
        saved_video_profile_id="hd",
        api_light_state=lambda enabled: light_calls.append(enabled),
    )
    services = FakeServices(
        svcs={"videoqueue": videoqueue},
        refs={"videoqueue": 0},
    )
    old_values, old_svc = _install_app_state(web_module, svc=services)

    try:
        ctrl_sock = FakeSock(
            receives=[
                RuntimeError("boom"),
                json.dumps({"light": True}),
                None,
            ]
        )
        _ws_handler(web_module, "ctrl")(ctrl_sock)
    finally:
        _restore_app_state(web_module, old_values, old_svc)

    assert light_calls == [True]


def test_nonzero_printer_services_do_not_fallback_to_legacy_instances():
    viewer_events = []
    printer_two_video = SimpleNamespace(
        saved_video_profile_id="hd",
        viewer_connected=lambda: viewer_events.append("connect"),
        viewer_disconnected=lambda: viewer_events.append("disconnect"),
    )
    mqtt_sock = None
    video_sock = None
    services = FakeServices(
        streams={
            "mqttqueue": [{"hello": "legacy-mqtt"}],
            web_module.runtime.mqtt_service_name(1): [{"hello": "mqtt-1"}],
            "videoqueue": [SimpleNamespace(data=b"legacy-frame")],
            web_module.runtime.video_service_name(1): [SimpleNamespace(data=b"printer-two-frame")],
        },
        borrowed={
            "videoqueue": SimpleNamespace(saved_video_profile_id="legacy"),
            web_module.runtime.video_service_name(1): printer_two_video,
        },
        svcs={
            "mqttqueue": SimpleNamespace(name="legacy-mqtt"),
            web_module.runtime.mqtt_service_name(1): SimpleNamespace(name="mqtt-1"),
            "pppp": SimpleNamespace(name="legacy-pppp", connected=True, wanted=True),
            web_module.runtime.pppp_service_name(1): SimpleNamespace(name="pppp-1", connected=True, wanted=True),
            "videoqueue": SimpleNamespace(name="legacy-video"),
            web_module.runtime.video_service_name(1): printer_two_video,
        },
        refs={
            "videoqueue": 0,
            web_module.runtime.video_service_name(1): 0,
        },
    )
    old_values, old_svc = _install_app_state(web_module, svc=services)

    try:
        with web_module.app.test_request_context("/ws/mqtt?printer_index=1"):
            mqtt_sock = FakeSock(close_after_sends=1)
            _ws_handler(web_module, "mqtt")(mqtt_sock)
        with web_module.app.test_request_context("/ws/video?printer_index=1"):
            video_sock = FakeSock(close_after_sends=1)
            _ws_handler(web_module, "video")(video_sock)
        mqtt_name = web_module.runtime.get_mqtt_service(1).name
        pppp_name = web_module.runtime.get_pppp_service(1).name
        resolved_video = web_module.runtime.get_video_service(1)
        resolved_video_name = web_module.runtime.resolve_video_service_name(1)
        resolved_pppp_name = web_module.runtime.resolve_pppp_service_name(1)
    finally:
        _restore_app_state(web_module, old_values, old_svc)

    assert mqtt_sock.sent == [json.dumps({"hello": "mqtt-1"})]
    assert video_sock.sent == [b"printer-two-frame"]
    assert viewer_events == ["connect", "disconnect"]
    assert mqtt_name == "mqtt-1"
    assert pppp_name == "pppp-1"
    assert resolved_video is printer_two_video
    assert resolved_video_name == web_module.runtime.video_service_name(1)
    assert resolved_pppp_name == web_module.runtime.pppp_service_name(1)


def test_ws_video_uses_requested_printer_camera_support_not_active_printer():
    """Regression: /ws/video must gate on the REQUESTED printer_index's camera
    support, not app.config['video_supported'], which only reflects whichever
    printer is globally active."""
    cfg = _base_config()
    cfg.printers[0].model = "V8110"  # active printer has no camera
    cfg.printers[1].model = "V8111"  # requested printer has a camera

    printer_two_video = SimpleNamespace(
        saved_video_profile_id="hd",
        viewer_connected=lambda: None,
        viewer_disconnected=lambda: None,
    )
    services = FakeServices(
        streams={web_module.runtime.video_service_name(1): [SimpleNamespace(data=b"printer-two-frame")]},
        borrowed={web_module.runtime.video_service_name(1): printer_two_video},
        svcs={web_module.runtime.video_service_name(1): printer_two_video},
        refs={web_module.runtime.video_service_name(1): 0},
    )
    old_values, old_svc = _install_app_state(
        web_module,
        svc=services,
        config=FakeConfigManager(cfg),
        printer_index=0,
        video_supported=False,
    )
    try:
        with web_module.app.test_request_context("/ws/video?printer_index=1"):
            sock = FakeSock(close_after_sends=1)
            _ws_handler(web_module, "video")(sock)
    finally:
        _restore_app_state(web_module, old_values, old_svc)

    assert sock.sent == [b"printer-two-frame"]


def test_ws_mqtt_uses_requested_printer_unsupported_status_not_active_printer():
    """Regression: /ws/mqtt (and /ws/pppp-state, /ws/ctrl) must gate on
    whether the REQUESTED printer_index is an unsupported model, not
    app.config['unsupported_device'], which only reflects whichever printer
    is globally active."""
    cfg = _base_config()
    cfg.printers[0].model = "V8260"  # active printer is unsupported (blocked)
    cfg.printers[1].model = "V8111"  # requested printer is fully supported

    services = FakeServices(
        streams={web_module.runtime.mqtt_service_name(1): [{"hello": "mqtt-1"}]},
        svcs={web_module.runtime.mqtt_service_name(1): SimpleNamespace(name="mqtt-1")},
    )
    old_values, old_svc = _install_app_state(
        web_module,
        svc=services,
        config=FakeConfigManager(cfg),
        printer_index=0,
        unsupported_device=True,
    )
    try:
        with web_module.app.test_request_context("/ws/mqtt?printer_index=1"):
            sock = FakeSock(close_after_sends=1)
            _ws_handler(web_module, "mqtt")(sock)
    finally:
        _restore_app_state(web_module, old_values, old_svc)

    assert sock.sent == [json.dumps({"hello": "mqtt-1"})]


def test_pppp_probe_helper_and_state_websocket_emit_status(monkeypatch):
    with web_module.app.pppp_probe_lock:
        web_module.app.pppp_probe = {
            "result": None,
            "last_time": 0.0,
            "fail_count": 0,
            "thread": None,
            "client_count": 1,
        }

    old_values, old_svc = _install_app_state(
        web_module,
        config=FakeConfigManager(_base_config()),
        printer_index=0,
    )
    monkeypatch.setattr("web.service.pppp.probe_pppp", lambda config, idx: True)
    monkeypatch.setattr("web.runtime.time.time", lambda: 100.0)
    monkeypatch.setattr("web.runtime.time.monotonic", lambda: 100.0)

    try:
        web_module.routes.ws._maybe_start_pppp_probe("test")
        with web_module.app.pppp_probe_lock:
            thread = web_module.app.pppp_probe["thread"]
        if thread is not None:
            thread.join(timeout=1.0)
        sock = FakeSock(close_after_sends=1)
        mqtt_name = web_module.runtime.mqtt_service_name(0)
        services = FakeServices(
            svcs={
                "pppp": SimpleNamespace(connected=False, wanted=False),
                mqtt_name: SimpleNamespace(last_message_time=0.0),
            }
        )
        web_module.app.svc = services
        monkeypatch.setattr(
            "web.routes.ws._maybe_start_pppp_probe",
            lambda reason="scheduled", printer_index=None: None,
        )
        monkeypatch.setattr("web.runtime.time.sleep", lambda seconds: None)
        _ws_handler(web_module, "pppp_state")(sock)
    finally:
        _restore_app_state(web_module, old_values, old_svc)
        with web_module.app.pppp_probe_lock:
            web_module.app.pppp_probe = {
                "result": None,
                "last_time": 0.0,
                "fail_count": 0,
                "thread": None,
                "client_count": 0,
            }

    assert json.loads(sock.sent[0]) == {"status": "connected", "source": "probe"}


def test_pppp_state_websocket_marks_stale_probe_success_dormant_without_reprobe(monkeypatch):
    with web_module.app.pppp_probe_lock:
        web_module.app.pppp_probe = {
            "result": True,
            "last_time": 100.0,
            "fail_count": 0,
            "thread": None,
            "client_count": 1,
        }

    old_values, old_svc = _install_app_state(
        web_module,
        config=FakeConfigManager(_base_config()),
        printer_index=0,
    )
    probe_calls = []

    def record_probe(reason="scheduled", printer_index=None):
        probe_calls.append((reason, printer_index))

    try:
        sock = FakeSock(close_after_sends=1)
        mqtt_name = web_module.runtime.mqtt_service_name(0)
        services = FakeServices(
            svcs={
                "pppp": SimpleNamespace(connected=False, wanted=False),
                mqtt_name: SimpleNamespace(last_message_time=0.0),
            }
        )
        web_module.app.svc = services
        monkeypatch.setattr("web.routes.ws._maybe_start_pppp_probe", record_probe)
        monkeypatch.setattr("web.runtime.time.time", lambda: 120.0)
        monkeypatch.setattr("web.runtime.time.monotonic", lambda: 120.0)
        monkeypatch.setattr("web.runtime.time.sleep", lambda seconds: None)
        _ws_handler(web_module, "pppp_state")(sock)
    finally:
        _restore_app_state(web_module, old_values, old_svc)
        with web_module.app.pppp_probe_lock:
            web_module.app.pppp_probe = {
                "result": None,
                "last_time": 0.0,
                "fail_count": 0,
                "thread": None,
                "client_count": 0,
            }

    assert json.loads(sock.sent[0]) == {"status": "dormant", "source": "none"}
    assert probe_calls == []


def test_pppp_probe_helper_skips_when_services_are_already_recovering(monkeypatch):
    old_values, old_svc = _install_app_state(web_module)
    calls = []
    web_module.app.svc = FakeServices(
        svcs={
            web_module.runtime.pppp_service_name(0): SimpleNamespace(wanted=True),
            web_module.runtime.video_service_name(0): SimpleNamespace(_awaiting_pppp_recycle=True),
        }
    )

    with web_module.app.pppp_probe_lock:
        web_module.app.pppp_probe = {
            "result": None,
            "last_time": 0.0,
            "fail_count": 0,
            "thread": None,
            "client_count": 1,
        }

    monkeypatch.setattr("web.service.pppp.probe_pppp", lambda config, idx: calls.append((config, idx)) or True)

    try:
        web_module.routes.ws._maybe_start_pppp_probe("test", printer_index=0)
    finally:
        _restore_app_state(web_module, old_values, old_svc)
        with web_module.app.pppp_probe_lock:
            web_module.app.pppp_probe = {
                "result": None,
                "last_time": 0.0,
                "fail_count": 0,
                "thread": None,
                "client_count": 0,
            }

    assert calls == []


def test_ws_ctrl_rejects_without_api_key():
    """WebSocket handlers must reject unauthenticated connections when
    an API key is configured, sending {"error": "unauthorized"} before closing."""
    sock = FakeSock()
    services = FakeServices()
    old_values, old_svc = _install_app_state(web_module, svc=services, api_key=API_KEY)

    try:
        with web_module.app.test_request_context():
            _ws_handler(web_module, "ctrl")(sock)
    finally:
        _restore_app_state(web_module, old_values, old_svc)

    assert len(sock.sent) == 1
    msg = json.loads(sock.sent[0])
    assert msg == {"error": "unauthorized"}


def test_ws_ctrl_allows_with_session():
    """WebSocket handlers should allow access when session is authenticated."""
    ctrl_msg = json.dumps({"light": True})
    sock = FakeSock(receives=[ctrl_msg])
    light_calls = []
    vq = SimpleNamespace(
        saved_video_profile_id="hd",
        api_light_state=lambda v: light_calls.append(v),
        api_video_profile=lambda v: None,
    )
    services = FakeServices(
        svcs={"videoqueue": vq},
        borrowed={"videoqueue": vq},
    )
    old_values, old_svc = _install_app_state(web_module, svc=services, api_key=API_KEY)

    try:
        with web_module.app.test_request_context():
            from flask import session as flask_session

            flask_session["authenticated"] = True
            flask_session["api_key_fp"] = web_module.auth._api_key_fingerprint(API_KEY)
            _ws_handler(web_module, "ctrl")(sock)
    finally:
        _restore_app_state(web_module, old_values, old_svc)

    # Should have received ankerctl handshake + video_profile + processed light command
    assert any('"ankerctl"' in s for s in sock.sent)
    assert light_calls == [True]


def test_all_ws_routes_reject_without_api_key():
    """Every websocket route must call _validate_ws_auth() and reject a
    connection when an API key is configured but the caller has no session
    cookie or X-Api-Key header.

    Flask's before_request middleware runs for websocket routes but does not
    block unauthenticated GETs on them, so each handler calls
    _validate_ws_auth() inline. A route that omits this call is a full,
    silent auth bypass — this test exists to catch exactly that regression
    across all five ws routes, not just /ws/ctrl.
    """
    services = FakeServices()
    old_values, old_svc = _install_app_state(web_module, svc=services, api_key=API_KEY)

    try:
        with web_module.app.test_request_context():
            for name in ("mqtt", "video", "pppp_state", "upload", "ctrl"):
                sock = FakeSock()
                _ws_handler(web_module, name)(sock)
                assert len(sock.sent) == 1, f"ws route '{name}' sent {len(sock.sent)} messages, expected 1 rejection"
                msg = json.loads(sock.sent[0])
                assert msg == {"error": "unauthorized"}, (
                    f"ws route '{name}' did not reject an unauthenticated connection"
                )
    finally:
        _restore_app_state(web_module, old_values, old_svc)


def test_sock_server_options_configures_ping_interval():
    """Regression guard: without a ping/pong keepalive, half-open clients
    (laptop sleep, network partition) leave zombie server threads and
    service queue taps alive indefinitely."""
    assert web_module.app.config.get("SOCK_SERVER_OPTIONS", {}).get("ping_interval")


def test_ws_route_apikey_query_param_does_not_redirect():
    """A WS handshake with a valid ?apikey= must not get a redirect —
    the WebSocket handshake never follows redirects, so this would
    silently break any programmatic client using the documented
    apikey-query-param pattern."""
    services = FakeServices()
    old_values, old_svc = _install_app_state(web_module, svc=services, api_key=API_KEY)
    try:
        resp = web_module.app.test_client().get("/ws/mqtt", query_string={"apikey": API_KEY})
        assert resp.status_code != 302
    finally:
        _restore_app_state(web_module, old_values, old_svc)


def test_validate_ws_auth_accepts_apikey_query_param():
    services = FakeServices()
    old_values, old_svc = _install_app_state(web_module, svc=services, api_key=API_KEY)
    try:
        with web_module.app.test_request_context("/ws/mqtt?apikey=" + API_KEY):
            assert web_module.auth._validate_ws_auth(FakeSock()) is True
    finally:
        _restore_app_state(web_module, old_values, old_svc)


@contextmanager
def _borrow_debug(value):
    yield value


# ---------------------------------------------------------------------------
# _pppp_probe_interval tests
# ---------------------------------------------------------------------------


def test_pppp_probe_interval_fast_retries():
    assert _pppp_probe_interval(0) == 15.0
    assert _pppp_probe_interval(1) == 15.0
    assert _pppp_probe_interval(2) == 15.0


def test_pppp_probe_interval_steady_state():
    assert _pppp_probe_interval(3) == 60.0
    assert _pppp_probe_interval(10) == 60.0


def test_pppp_probe_interval_exponential_backoff():
    assert _pppp_probe_interval(13) == 120.0  # 1 doubling
    assert _pppp_probe_interval(23) == 240.0  # 2 doublings
    assert _pppp_probe_interval(33) == 300.0  # capped
    assert _pppp_probe_interval(9999) == 300.0


class _ScriptedSock(FakeSock):
    connected = True


def test_pppp_state_websocket_follows_a_scripted_session(monkeypatch):
    """Characterization of pppp_state (QUAL-03, T-06.2-01): every status, source and probe
    reason the loop produces, recorded from the unsplit handler."""
    mqtt_name = web_module.runtime.mqtt_service_name(0)
    mqtt = SimpleNamespace(last_message_time=0.0)
    services = FakeServices(svcs={mqtt_name: mqtt})
    clock = {"now": 1000.0}
    probe_calls = []
    connected = SimpleNamespace(connected=True, wanted=True)
    lost = SimpleNamespace(connected=False, wanted=True)

    def probe_set(**values):
        with web_module.app.pppp_probe_lock:
            web_module.app.pppp_probe.update(values)

    # One entry per loop iteration: (seconds to advance, pppp service or None, mqtt age or None,
    # probe fields to set).
    script = [
        (0, None, None, {}),
        (1, connected, None, {}),
        (1, connected, None, {}),
        (11, connected, None, {}),
        (1, lost, None, {}),
        (1, None, None, {}),
        (1, None, 40.0, {}),
        (1, None, 40.0, {}),
        (1, None, 0.0, {}),
        (1, None, 0.0, {"result": False, "fail_count": 3}),
        (1, None, 0.0, {"result": True, "last_time": "fresh"}),
        (1, None, 0.0, {"result": True, "last_time": "old"}),
        (1, lost, 0.0, {"result": None}),
        (1, lost, 5.0, {"result": None}),
    ]
    trace = []
    sock = _ScriptedSock()
    step = {"i": -1}

    def apply_next(_seconds=None):
        step["i"] += 1
        if step["i"] >= len(script):
            sock.connected = False
            return
        advance, pppp, mqtt_age, probe = script[step["i"]]
        clock["now"] += advance
        if pppp is None:
            services.svcs.pop("pppp", None)
        else:
            services.svcs["pppp"] = pppp
        mqtt.last_message_time = 0.0 if mqtt_age is None else clock["now"] - mqtt_age
        fields = dict(probe)
        if fields.get("last_time") == "fresh":
            fields["last_time"] = clock["now"] - 1
        elif fields.get("last_time") == "old":
            fields["last_time"] = clock["now"] - 100
        if fields:
            probe_set(**fields)
        trace.append(("step", step["i"]))

    def record_probe(reason="scheduled", printer_index=None):
        trace.append(("probe", reason))
        probe_calls.append(reason)

    original_send = sock.send

    def send(data):
        trace.append(("send", json.loads(data)["status"], json.loads(data)["source"]))
        original_send(data)

    sock.send = send
    with web_module.app.pppp_probe_lock:
        saved_probe = dict(web_module.app.pppp_probe)
        web_module.app.pppp_probe = {
            "result": None,
            "last_time": 0.0,
            "fail_count": 0,
            "thread": None,
            "client_count": 0,
        }
    old_values, old_svc = _install_app_state(web_module, config=FakeConfigManager(_base_config()), printer_index=0)
    try:
        web_module.app.svc = services
        monkeypatch.setattr("web.routes.ws._maybe_start_pppp_probe", record_probe)
        monkeypatch.setattr("web.routes.ws.time.time", lambda: clock["now"])
        monkeypatch.setattr("web.routes.ws.time.monotonic", lambda: clock["now"])
        monkeypatch.setattr("web.routes.ws.time.sleep", apply_next)
        apply_next()
        _ws_handler(web_module, "pppp_state")(sock)
        client_count = web_module.app.pppp_probe["client_count"]
    finally:
        _restore_app_state(web_module, old_values, old_svc)
        with web_module.app.pppp_probe_lock:
            web_module.app.pppp_probe = saved_probe

    assert client_count == 0
    assert trace == PPPP_STATE_SCRIPT_TRACE


# Recorded from the unsplit pppp_state handler.
PPPP_STATE_SCRIPT_TRACE = [
    ("step", 0),
    ("probe", "first client"),
    ("send", "dormant", "none"),
    ("step", 1),
    ("send", "connected", "service"),
    ("step", 2),
    ("step", 3),
    ("send", "connected", "service"),  # keepalive after 10 s
    ("step", 4),
    ("probe", "PPPP service stopped"),
    ("send", "disconnected", "service"),
    ("step", 5),
    ("probe", "PPPP service stopped"),
    ("send", "dormant", "none"),
    ("step", 6),
    ("probe", "MQTT stale"),
    ("step", 7),
    ("probe", "MQTT stale"),
    ("step", 8),
    ("probe", "MQTT recovered"),
    ("step", 9),
    ("probe", "retry after fail"),
    ("send", "disconnected", "probe"),
    ("step", 10),
    ("send", "connected", "probe"),
    ("step", 11),
    ("send", "dormant", "none"),
    ("step", 12),
    ("send", "connecting", "service"),
    ("step", 13),
]
