"""Debug routes that exist only with ANKERCTL_DEV_MODE=true.

web registers these routes at import time, so the module is reloaded in dev mode once for this
file and once more afterwards, instead of twice per test (QUAL-11: the suite used to reload web
twelve times). The original app object is put back (on `web` and on `web.runtime`, which
shares it with the route modules and services), as test modules bound it at import.
"""

import importlib
from types import SimpleNamespace

import pytest
from test_websockets_and_debug import API_KEY, FakeConfigManager, _base_config, _borrow_debug

import web as web_module
from web.lib.service import RunState


@pytest.fixture(scope="module")
def dev_web():
    original_app = web_module.app
    env = pytest.MonkeyPatch()
    env.setenv("ANKERCTL_DEV_MODE", "true")
    importlib.reload(web_module)
    try:
        yield web_module
    finally:
        env.undo()
        importlib.reload(web_module)
        web_module.app = original_app
        web_module.runtime.app = original_app


def test_dev_debug_routes_register_and_dispatch(dev_web, monkeypatch):
    app = web_module.app
    client = app.test_client()
    set_debug = []
    simulated = []
    restart_calls = []

    mqtt = SimpleNamespace(
        state=RunState.Running,
        wanted=True,
        get_state=lambda: {"debug_logging": False},
        set_debug_logging=lambda enabled: set_debug.append(enabled),
        simulate_event=lambda event_type, payload: simulated.append((event_type, payload)),
    )
    pppp = SimpleNamespace(
        state=RunState.Running,
        wanted=True,
        restart=lambda: restart_calls.append(True),
    )
    mqtt_name = web_module.runtime.mqtt_service_name(0)
    services = SimpleNamespace(
        borrow=lambda name, timeout=None: _borrow_debug(mqtt if name == mqtt_name else None),
        svcs={mqtt_name: mqtt, "pppp": pppp},
        refs={mqtt_name: 1, "pppp": 0},
    )
    app.svc = services
    app.config["api_key"] = API_KEY
    app.config["login"] = True
    app.config["config"] = FakeConfigManager(_base_config())
    app.config["printer_index"] = 0

    class FakeThread:
        def __init__(self, target, daemon=True):
            self._target = target

        def start(self):
            self._target()

    monkeypatch.setattr("web.threading.Thread", FakeThread)
    monkeypatch.setattr("web.service.pppp.probe_pppp", lambda config, idx: True)

    unauthorized = client.get("/api/debug/state")
    state = client.get("/api/debug/state", headers={"X-Api-Key": API_KEY})
    configured = client.post(
        "/api/debug/config",
        json={"debug_logging": True},
        headers={"X-Api-Key": API_KEY},
    )
    simulated_resp = client.post(
        "/api/debug/simulate",
        json={"type": "start", "payload": {"filename": "cube.gcode"}},
        headers={"X-Api-Key": API_KEY},
    )
    services_resp = client.get("/api/debug/services", headers={"X-Api-Key": API_KEY})
    restarted = client.post("/api/debug/services/pppp/restart", headers={"X-Api-Key": API_KEY})
    tested = client.post("/api/debug/services/pppp/test", headers={"X-Api-Key": API_KEY})

    assert unauthorized.status_code == 401
    assert state.status_code == 200
    assert state.get_json()["debug_logging"] is False
    assert configured.status_code == 200
    assert simulated_resp.status_code == 200
    assert services_resp.status_code == 200
    assert services_resp.get_json()["services"]["pppp"]["state"] == "Running"
    assert restarted.status_code == 200
    assert tested.get_json() == {"result": "ok"}
    assert set_debug == [True]
    assert simulated == [("start", {"filename": "cube.gcode"})]
    assert restart_calls == [True]


def test_dev_debug_bed_leveling_blocked_while_printing(dev_web):
    app = web_module.app
    client = app.test_client()
    mqtt_name = web_module.runtime.mqtt_service_name(0)
    app.svc = SimpleNamespace(
        svcs={mqtt_name: SimpleNamespace(is_printing=True)},
        refs={mqtt_name: 1},
    )
    app.config["api_key"] = API_KEY
    app.config["login"] = True
    app.config["config"] = FakeConfigManager(_base_config())
    app.config["printer_index"] = 0

    response = client.get("/api/debug/bed-leveling", headers={"X-Api-Key": API_KEY})

    assert response.status_code == 409
    assert "while printing" in response.get_json()["error"]


def test_debug_printer_report_blocked_while_printing(dev_web, monkeypatch):
    app = web_module.app
    client = app.test_client()
    report_calls = []
    mqtt_name = web_module.runtime.mqtt_service_name(0)
    app.svc = SimpleNamespace(
        svcs={mqtt_name: SimpleNamespace(is_printing=True)},
        refs={mqtt_name: 1},
    )
    app.config["api_key"] = API_KEY
    app.config["login"] = True
    app.config["config"] = FakeConfigManager(_base_config())
    app.config["printer_index"] = 0

    monkeypatch.setattr(
        "web.printer_ops._read_printer_report",
        lambda name, printer_index=None, client=None: report_calls.append(name) or {},
    )

    response = client.get("/api/debug/printer-report/settings", headers={"X-Api-Key": API_KEY})

    assert response.status_code == 409
    assert "while printing" in response.get_json()["error"]
    assert report_calls == []


def test_debug_simulate_lifecycle_blocked_while_printing(dev_web):
    app = web_module.app
    client = app.test_client()
    simulated = []
    mqtt_name = web_module.runtime.mqtt_service_name(0)
    mqtt = SimpleNamespace(
        is_printing=True,
        simulate_event=lambda event_type, payload: simulated.append((event_type, payload)),
    )
    app.svc = SimpleNamespace(
        borrow=lambda name, timeout=None: _borrow_debug(mqtt if name == mqtt_name else None),
        svcs={mqtt_name: mqtt},
        refs={mqtt_name: 1},
    )
    app.config["api_key"] = API_KEY
    app.config["login"] = True
    app.config["config"] = FakeConfigManager(_base_config())
    app.config["printer_index"] = 0

    blocked = client.post(
        "/api/debug/simulate",
        json={"type": "finish", "payload": {"filename": "cube.gcode"}},
        headers={"X-Api-Key": API_KEY},
    )
    allowed = client.post(
        "/api/debug/simulate",
        json={"type": "progress", "payload": {"progress": 42}},
        headers={"X-Api-Key": API_KEY},
    )

    assert blocked.status_code == 409
    assert "real print" in blocked.get_json()["error"]
    assert allowed.status_code == 200
    assert simulated == [("progress", {"progress": 42})]


def test_debug_state_uses_requested_printer_index(dev_web):
    app = web_module.app
    client = app.test_client()
    mqtt_zero = SimpleNamespace(get_state=lambda: {"printer": 0})
    mqtt_one = SimpleNamespace(get_state=lambda: {"printer": 1})
    borrowed = {
        web_module.runtime.mqtt_service_name(0): mqtt_zero,
        web_module.runtime.mqtt_service_name(1): mqtt_one,
    }
    app.svc = SimpleNamespace(
        borrow=lambda name, timeout=None: _borrow_debug(borrowed.get(name)),
        svcs={name: svc for name, svc in borrowed.items()},
        refs={name: 1 for name in borrowed},
    )
    app.config["api_key"] = API_KEY
    app.config["login"] = True
    app.config["config"] = FakeConfigManager(_base_config())
    app.config["printer_index"] = 0

    response = client.get("/api/debug/state?printer_index=1", headers={"X-Api-Key": API_KEY})

    assert response.status_code == 200
    assert response.get_json() == {"printer": 1}


def test_log_viewer_path_traversal_blocked(dev_web, monkeypatch, tmp_path):
    """GET /api/debug/logs/<filename> rejects path traversal attempts"""
    flask_app = dev_web.app
    client = flask_app.test_client()
    flask_app.config["api_key"] = API_KEY
    flask_app.config["login"] = True
    flask_app.config["config"] = FakeConfigManager(_base_config())
    flask_app.config["printer_index"] = 0
    monkeypatch.setattr(dev_web.runtime, "_log_dir", str(tmp_path))
    (tmp_path / "web.log").write_text("hello\n")
    headers = {"X-Api-Key": API_KEY}

    dotdot = client.get("/api/debug/logs/..web.log", headers=headers)
    encoded = client.get("/api/debug/logs/..%2F..%2Fetc%2Fpasswd", headers=headers)
    legit = client.get("/api/debug/logs/web.log", headers=headers)

    assert dotdot.status_code == 400
    assert dotdot.get_json()["error"] == "Invalid filename"
    # encoded slashes must never reach the file system: either the guard
    # rejects the decoded filename (400) or routing refuses the path (404)
    assert encoded.status_code != 200
    assert legit.status_code == 200
    assert legit.get_json()["content"] == "hello\n"


# Dev mode adds exactly these routes to the inventory in tests/data/route_inventory.json and
# changes nothing else (hooks, error handlers, the other rules).
DEV_ONLY_RULES = {
    ("/api/debug/bed-leveling", "debug.app_api_debug_bed_leveling", ("GET",)),
    ("/api/debug/config", "debug.app_api_debug_config", ("POST",)),
    ("/api/debug/logs", "debug.app_api_debug_logs_list", ("GET",)),
    ("/api/debug/logs/<filename>", "debug.app_api_debug_logs_content", ("GET",)),
    ("/api/debug/printer-report/<name>", "debug.app_api_debug_printer_report", ("GET",)),
    ("/api/debug/services", "debug.app_api_debug_services", ("GET",)),
    ("/api/debug/services/<name>/restart", "debug.app_api_debug_service_restart", ("POST",)),
    ("/api/debug/services/<name>/test", "debug.app_api_debug_service_test", ("POST",)),
    ("/api/debug/simulate", "debug.app_api_debug_simulate", ("POST",)),
    ("/api/debug/state", "debug.app_api_debug_state", ("GET",)),
}


def test_dev_mode_route_inventory(dev_web):
    import json

    from test_route_inventory import SNAPSHOT, route_inventory

    expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    current = route_inventory(dev_web.app)

    def key(item):
        return (item["rule"], item["endpoint"], tuple(item["methods"]), item["websocket"])

    added = {key(item) for item in current["rules"]} - {key(item) for item in expected["rules"]}
    removed = {key(item) for item in expected["rules"]} - {key(item) for item in current["rules"]}
    assert added == {(*rule, False) for rule in DEV_ONLY_RULES}
    assert removed == set()
    assert {k: v for k, v in current.items() if k != "rules"} == {k: v for k, v in expected.items() if k != "rules"}
