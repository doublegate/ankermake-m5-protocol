"""Write side of the OctoPrint-compatible API: job, connection and printer control (T-09.3-01, ADR 0013)."""

import contextlib
import time
from types import SimpleNamespace

import pytest

import web
import web.appkeys
import web.auth
from web.lib.service import ServiceUnavailableError

ADMIN_KEY = "admin-key-0123456789abcdef0123456789"
ADMIN = {"X-Api-Key": ADMIN_KEY}

IDLE = {"temperature": {"nozzle": 25, "nozzle_target": 0, "bed": 24, "bed_target": 0}}
PRINTING = {"print": {"print_state": "printing", "last_filename": "cube.gcode"}, **IDLE}
PAUSED = {"print": {"print_state": "paused", "last_filename": "cube.gcode"}, **IDLE}


class FakeMqtt:
    """The MqttQueue surface the control routes use; records what would go to the printer."""

    def __init__(self):
        self.state = IDLE
        self.last_message_time = time.time()
        self.history = None
        self.gcode = []
        self.controls = []
        self.homes = []
        self.pending_start = False
        self.preparing = False

    def get_state(self):
        return self.state

    @property
    def is_printing(self):
        return self.state.get("print", {}).get("print_state") in ("printing", "paused", "pre_print")

    @property
    def has_pending_print_start(self):
        return self.pending_start

    @property
    def is_preparing_print(self):
        return self.preparing

    def send_gcode(self, gcode):
        self.gcode.append(gcode)

    def send_print_control(self, value):
        self.controls.append(value)

    def send_home(self, axis="all"):
        self.homes.append(axis)


class FakeConfigManager:
    def __init__(self, root, model="V8111", all_metal=False):
        self.config_root = root
        self._cfg = SimpleNamespace(
            printers=[SimpleNamespace(name="M5", model=model, sn="SN0")],
            filament_service={"per_printer": {"SN0": {"all_metal_hotend": all_metal}}},
        )

    def open(self):
        cfg = self._cfg

        class _Ctx:
            def __enter__(self):
                return cfg

            def __exit__(self, *exc):
                return False

        return _Ctx()


@pytest.fixture
def env(monkeypatch, tmp_path):
    store = web.appkeys.AppKeyStore(tmp_path / "octoprint_app_keys.json", "s" * 43)
    monkeypatch.setitem(web.app.config, "api_key", ADMIN_KEY)
    monkeypatch.setitem(web.app.config, "login", True)
    monkeypatch.setitem(web.app.config, "unsupported_device", False)
    monkeypatch.setitem(web.app.config, "printer_index", 0)
    monkeypatch.setitem(web.app.config, "config", FakeConfigManager(tmp_path))
    monkeypatch.setattr(web.app, "appkeys", store, raising=False)
    mqtt = FakeMqtt()
    monkeypatch.setattr(web.runtime, "get_mqtt_service", lambda *_: mqtt)

    @contextlib.contextmanager
    def borrow(printer_index=None):
        yield mqtt

    monkeypatch.setattr(web.runtime, "borrow_request_mqtt", borrow)
    web.auth._KEY_FAILURES.clear()
    yield SimpleNamespace(client=web.app.test_client(), store=store, mqtt=mqtt, root=tmp_path)
    web.auth._KEY_FAILURES.clear()


def post(env, path, body, headers=ADMIN):
    return env.client.post(path, json=body, headers=headers)


def offline(env):
    env.mqtt.last_message_time = 0.0


def app_key(env, scopes):
    return {"X-Api-Key": env.store.create("Test", scopes, "manual")[1]}


# --- POST /api/job -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("state", "action", "sent"),
    [
        (PRINTING, "pause", [2]),
        (PRINTING, "toggle", [2]),
        (PAUSED, "resume", [3]),
        (PAUSED, "toggle", [3]),
        # Already in the requested state: nothing to send, as OctoPrint answers.
        (PRINTING, "resume", []),
        (PAUSED, "pause", []),
    ],
)
def test_job_pause_resume_toggle(env, state, action, sent):
    env.mqtt.state = state
    resp = post(env, "/api/job", {"command": "pause", "action": action})
    assert resp.status_code == 204
    assert env.mqtt.controls == sent


def test_job_pause_defaults_to_toggle(env):
    env.mqtt.state = PRINTING
    assert post(env, "/api/job", {"command": "pause"}).status_code == 204
    assert env.mqtt.controls == [2]


def test_job_pause_needs_a_print(env):
    resp = post(env, "/api/job", {"command": "pause", "action": "pause"})
    assert resp.status_code == 409
    assert "neither printing nor paused" in resp.get_json()["error"]
    assert env.mqtt.controls == []


def test_job_pause_rejects_unknown_action(env):
    env.mqtt.state = PRINTING
    assert post(env, "/api/job", {"command": "pause", "action": "sideways"}).status_code == 400


@pytest.mark.parametrize("state", [PRINTING, PAUSED])
def test_job_cancel(env, state):
    env.mqtt.state = state
    assert post(env, "/api/job", {"command": "cancel"}).status_code == 204
    assert env.mqtt.controls == [4]


def test_job_cancel_during_pending_start(env):
    env.mqtt.pending_start = True
    assert post(env, "/api/job", {"command": "cancel"}).status_code == 204
    assert env.mqtt.controls == [4]


def test_job_cancel_without_a_print(env):
    assert post(env, "/api/job", {"command": "cancel"}).status_code == 409
    assert env.mqtt.controls == []


def test_job_restart_is_not_supported(env):
    env.mqtt.state = PAUSED
    resp = post(env, "/api/job", {"command": "restart"})
    assert resp.status_code == 501
    assert env.mqtt.controls == []


def test_job_start_while_printing(env):
    env.mqtt.state = PRINTING
    resp = post(env, "/api/job", {"command": "start"})
    assert resp.status_code == 409
    assert "active print job" in resp.get_json()["error"]


def test_job_start_without_a_selected_file(env):
    resp = post(env, "/api/job", {"command": "start"})
    assert resp.status_code == 409
    assert "No file is selected" in resp.get_json()["error"]


@pytest.mark.parametrize("body", [{"command": "nosuchthing"}, {}, ["start"], {"command": 3}])
def test_job_rejects_bad_commands(env, body):
    resp = post(env, "/api/job", body)
    assert resp.status_code == 400
    assert resp.is_json


def test_job_offline(env):
    offline(env)
    resp = post(env, "/api/job", {"command": "cancel"})
    assert resp.status_code == 409
    assert resp.get_json() == {"error": "Printer is not operational"}


def test_job_without_mqtt_service(env, monkeypatch):
    monkeypatch.setattr(web.runtime, "get_mqtt_service", lambda *_: None)
    assert post(env, "/api/job", {"command": "cancel"}).status_code == 409


def test_job_service_gone_after_the_check_is_503(env, monkeypatch):
    env.mqtt.state = PRINTING

    @contextlib.contextmanager
    def gone(printer_index=None):
        raise ServiceUnavailableError("no service")
        yield

    monkeypatch.setattr(web.runtime, "borrow_request_mqtt", gone)
    resp = post(env, "/api/job", {"command": "cancel"})
    assert resp.status_code == 503
    assert resp.is_json


# --- scopes ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/job", {"command": "cancel"}),
        ("/api/connection", {"command": "connect"}),
        ("/api/printer/tool", {"command": "target", "targets": {"tool0": 200}}),
        ("/api/printer/bed", {"command": "target", "target": 60}),
        ("/api/printer/printhead", {"command": "home", "axes": ["x"]}),
        ("/api/printer/command", {"command": "M115"}),
    ],
)
def test_control_needs_the_control_scope(env, path, body):
    env.mqtt.state = PRINTING
    resp = post(env, path, body, headers=app_key(env, ["read", "files"]))
    assert resp.status_code == 403
    assert "control" in resp.get_json()["error"]
    assert env.mqtt.controls == env.mqtt.gcode == env.mqtt.homes == []
    resp = post(env, path, body, headers=app_key(env, ["control"]))
    assert resp.status_code in (204, 409)


def test_control_without_a_key(env):
    resp = post(env, "/api/printer/command", {"command": "M115"}, headers={})
    assert resp.status_code == 403
    assert env.mqtt.gcode == []


# --- POST /api/connection --------------------------------------------------------------------------


def test_connection_connect(env):
    assert post(env, "/api/connection", {"command": "connect", "port": "ankermake-0"}).status_code == 204
    offline(env)
    assert post(env, "/api/connection", {"command": "connect"}).status_code == 409


@pytest.mark.parametrize("command", ["disconnect", "repair"])
def test_connection_disconnect_and_repair_not_supported(env, command):
    assert post(env, "/api/connection", {"command": command}).status_code == 501


def test_connection_unknown_command(env):
    assert post(env, "/api/connection", {"command": "nosuchthing"}).status_code == 400


# --- POST /api/printer/tool and /bed --------------------------------------------------------------


@pytest.mark.parametrize(("target", "sent"), [(215, 215), (999, 260), (-5, 0), (199.6, 200), (0, 0)])
def test_tool_target_clamped_to_the_stock_hotend(env, target, sent):
    resp = post(env, "/api/printer/tool", {"command": "target", "targets": {"tool0": target}})
    assert resp.status_code == 204
    assert env.mqtt.gcode == [f"M104 S{sent}"]


def test_tool_target_all_metal_hotend(env, monkeypatch):
    monkeypatch.setitem(web.app.config, "config", FakeConfigManager(env.root, all_metal=True))
    post(env, "/api/printer/tool", {"command": "target", "targets": {"tool0": 999}})
    assert env.mqtt.gcode == ["M104 S300"]


def test_tool_target_m5c_ships_all_metal(env, monkeypatch):
    monkeypatch.setitem(web.app.config, "config", FakeConfigManager(env.root, model="V8110"))
    post(env, "/api/printer/tool", {"command": "target", "targets": {"tool0": 290}})
    assert env.mqtt.gcode == ["M104 S290"]


@pytest.mark.parametrize(
    "body",
    [
        {"command": "target", "targets": {"tool1": 200}},
        {"command": "target", "targets": {}},
        {"command": "target", "targets": {"tool0": "hot"}},
        {"command": "target", "targets": {"tool0": True}},
        {"command": "target", "targets": {"tool0": float("nan")}},
        {"command": "target", "targets": [200]},
        {"command": "target"},
        {"command": "nosuchthing"},
    ],
)
def test_tool_rejects_bad_requests(env, body):
    resp = post(env, "/api/printer/tool", body)
    assert resp.status_code == 400
    assert env.mqtt.gcode == []


@pytest.mark.parametrize("command", ["select", "offset", "extrude", "flowrate"])
def test_tool_commands_not_supported(env, command):
    assert post(env, "/api/printer/tool", {"command": command}).status_code == 501
    assert env.mqtt.gcode == []


@pytest.mark.parametrize(("target", "sent"), [(60, 60), (150, 100), (-1, 0)])
def test_bed_target_clamped(env, target, sent):
    assert post(env, "/api/printer/bed", {"command": "target", "target": target}).status_code == 204
    assert env.mqtt.gcode == [f"M140 S{sent}"]


def test_bed_offset_not_supported_and_bad_target(env):
    assert post(env, "/api/printer/bed", {"command": "offset", "offset": 5}).status_code == 501
    assert post(env, "/api/printer/bed", {"command": "target", "target": "x"}).status_code == 400
    assert env.mqtt.gcode == []


def test_temperatures_offline(env):
    offline(env)
    assert post(env, "/api/printer/tool", {"command": "target", "targets": {"tool0": 200}}).status_code == 409
    assert post(env, "/api/printer/bed", {"command": "target", "target": 60}).status_code == 409
    assert env.mqtt.gcode == []


def test_temperatures_allowed_while_printing(env):
    env.mqtt.state = PRINTING
    assert post(env, "/api/printer/bed", {"command": "target", "target": 65}).status_code == 204
    assert env.mqtt.gcode == ["M140 S65"]


# --- POST /api/printer/printhead -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("axes", "sent"),
    [(["x", "y"], "xy"), (["x"], "xy"), (["y"], "xy"), (["z"], "all"), (["x", "y", "z"], "all")],
)
def test_home(env, axes, sent):
    assert post(env, "/api/printer/printhead", {"command": "home", "axes": axes}).status_code == 204
    assert env.mqtt.homes == [sent]


@pytest.mark.parametrize("axes", [[], ["e"], "x", ["x", 1], None])
def test_home_rejects_bad_axes(env, axes):
    assert post(env, "/api/printer/printhead", {"command": "home", "axes": axes}).status_code == 400
    assert env.mqtt.homes == []


def test_jog_relative(env):
    assert post(env, "/api/printer/printhead", {"command": "jog", "x": 10, "y": -2.5}).status_code == 204
    assert env.mqtt.gcode == ["G91\nG0 X10 Y-2.5 F3000\nG90"]


def test_jog_z_speed_and_absolute(env):
    post(env, "/api/printer/printhead", {"command": "jog", "z": 1})
    post(env, "/api/printer/printhead", {"command": "jog", "x": 100, "absolute": True, "speed": 1200})
    assert env.mqtt.gcode == ["G91\nG0 Z1 F600\nG90", "G90\nG0 X100 F1200"]


@pytest.mark.parametrize(
    "body",
    [
        {"command": "jog"},
        {"command": "jog", "x": "1"},
        {"command": "jog", "x": 1000},
        {"command": "jog", "x": float("inf")},
        {"command": "jog", "x": 1, "speed": 0},
        {"command": "jog", "x": 1, "speed": "fast"},
        {"command": "jog", "x": 1, "absolute": "yes"},
        {"command": "nosuchthing"},
    ],
)
def test_jog_rejects_bad_requests(env, body):
    assert post(env, "/api/printer/printhead", body).status_code == 400
    assert env.mqtt.gcode == []


def test_printhead_feedrate_not_supported(env):
    assert post(env, "/api/printer/printhead", {"command": "feedrate", "factor": 100}).status_code == 501


@pytest.mark.parametrize("busy", ["printing", "paused", "pending", "preparing"])
def test_printhead_refused_while_busy(env, busy):
    if busy == "printing":
        env.mqtt.state = PRINTING
    elif busy == "paused":
        env.mqtt.state = PAUSED
    elif busy == "pending":
        env.mqtt.pending_start = True
    else:
        env.mqtt.preparing = True
    for body in ({"command": "jog", "x": 1}, {"command": "home", "axes": ["x"]}):
        resp = post(env, "/api/printer/printhead", body)
        assert resp.status_code == 409
    assert env.mqtt.gcode == env.mqtt.homes == []


def test_printhead_offline(env):
    offline(env)
    assert post(env, "/api/printer/printhead", {"command": "jog", "x": 1}).status_code == 409


# --- POST /api/printer/command ---------------------------------------------------------------------


def test_command_single_and_list(env):
    assert post(env, "/api/printer/command", {"command": "M115"}).status_code == 204
    assert post(env, "/api/printer/command", {"commands": ["M106 S255", "M114 ; where"]}).status_code == 204
    assert env.mqtt.gcode == ["M115", "M106 S255\nM114"]


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"command": "M115", "commands": ["M114"]}, 400),
        ({"command": "M115", "script": "beforePrintStarted"}, 400),
        ({"commands": ["M114"], "script": "x"}, 400),
        ({}, 400),
        ({"parameters": {}}, 400),
        ({"command": 115}, 400),
        ({"commands": "M115"}, 400),
        ({"commands": ["M115", 1]}, 400),
        ({"command": "; only a comment"}, 400),
        ({"script": "beforePrintStarted"}, 501),
    ],
)
def test_command_rejects(env, body, status):
    assert post(env, "/api/printer/command", body).status_code == status
    assert env.mqtt.gcode == []


def test_command_line_cap(env):
    assert post(env, "/api/printer/command", {"commands": ["M114"] * 201}).status_code == 400
    assert post(env, "/api/printer/command", {"commands": ["M114"] * 200}).status_code == 204


@pytest.mark.parametrize(
    "line", ["G28", "G1 X10", "g01x5", "N10 G28*55", "G(c)28", "M84", "M112", "M420 S0", "G 91", "G28.1"]
)
def test_command_motion_guard_while_printing(env, line):
    env.mqtt.state = PRINTING
    resp = post(env, "/api/printer/command", {"commands": ["M115", line]})
    assert resp.status_code == 409
    assert env.mqtt.gcode == []


def test_command_safe_lines_while_printing(env):
    env.mqtt.state = PRINTING
    assert post(env, "/api/printer/command", {"commands": ["M106 S128", "M420 V", "M104 S210"]}).status_code == 204


def test_command_motion_allowed_when_idle(env):
    assert post(env, "/api/printer/command", {"command": "G28"}).status_code == 204
    assert env.mqtt.gcode == ["G28"]


def test_command_offline(env):
    offline(env)
    assert post(env, "/api/printer/command", {"command": "M115"}).status_code == 409


def test_malformed_json_is_400(env):
    resp = env.client.post(
        "/api/printer/command", data="{not json", headers={**ADMIN, "Content-Type": "application/json"}
    )
    assert resp.status_code == 400
    assert resp.is_json
