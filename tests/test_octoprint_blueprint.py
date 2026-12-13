"""The OctoPrint-compatible layer's Blueprint and error conventions (T-09.2-04, ADR 0013)."""

import time

import pytest

import cli.version
import web
import web.octoprint

# The OctoPrint-style routes that existed before the Blueprint; they keep their paths and methods.
MOVED_ROUTES = {
    ("/api/version", "GET"),
    ("/api/printer", "GET"),
    ("/api/job", "GET"),
    ("/api/files/local", "POST"),
}

PRINTING = {
    "print": {"print_state": "printing", "last_filename": "cube.gcode", "last_progress": 40},
    "temperature": {"nozzle": 210, "nozzle_target": 215, "bed": 60, "bed_target": 60},
}


class FakeMqtt:
    def __init__(self):
        self.last_message_time = time.time()

    def get_state(self):
        return PRINTING


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setitem(web.app.config, "api_key", None)
    monkeypatch.setitem(web.app.config, "login", True)
    return web.app.test_client()


def test_the_octoprint_routes_live_in_their_own_blueprint():
    endpoints = {(rule.rule, method): rule.endpoint for rule in web.app.url_map.iter_rules() for method in rule.methods}
    for route in MOVED_ROUTES:
        assert endpoints[route].startswith("octoprint."), route


def test_version_banner_names_the_last_1x_release_and_ankerctl(client):
    resp = client.get("/api/version")
    assert resp.status_code == 200
    assert resp.get_json() == {
        "api": "0.1",
        "server": "1.11.8",
        "text": f"OctoPrint 1.11.8 (ankerctl {cli.version.__version__})",
    }


def test_version_banner_passes_the_slicers_connection_test(client):
    """OrcaSlicer and PrusaSlicer need ``api`` (a JSON string since PrusaSlicer 3.0) and a
    ``text`` starting with "OctoPrint"; Cura reads ``server``."""
    body = client.get("/api/version").get_json()
    assert isinstance(body["api"], str)
    assert body["text"].startswith("OctoPrint")
    assert isinstance(body["server"], str)


@pytest.mark.parametrize("path", ["/api/version", "/api/printer", "/api/job"])
def test_the_api_version_header_is_ignored(client, monkeypatch, path):
    """OctoPrint 2.0 serves new shapes to clients that send X-OctoPrint-Api-Version; ankerctl
    serves the pre-2.0 shapes to everyone (ADR 0013)."""
    monkeypatch.setattr(web.runtime, "get_mqtt_service", lambda *_: FakeMqtt())
    plain = client.get(path)
    versioned = client.get(path, headers={"X-OctoPrint-Api-Version": "2.0.0"})
    assert plain.status_code == versioned.status_code == 200
    assert plain.get_json() == versioned.get_json()


@pytest.mark.parametrize(
    ("method", "path", "status"),
    [
        ("delete", "/api/version", 405),
        ("post", "/api/printer", 405),
        ("put", "/api/job", 405),
        ("get", "/api/files/sdcard", 404),
        ("get", "/api/files/local/unknown/sub/path.gcode", 404),
        ("get", "/sockjs/websocket", 404),
        ("get", "/api/system/commands/core/shutdown", 404),
    ],
)
def test_errors_on_the_layer_are_json(client, method, path, status):
    resp = getattr(client, method)(path)
    assert resp.status_code == status
    assert resp.is_json, resp.data[:200]
    body = resp.get_json()
    assert isinstance(body.get("error"), str) and body["error"]


def test_json_errors_keep_the_exception_headers(client):
    """A 405 still names the allowed methods (Allow), as Flask's own page does."""
    resp = client.delete("/api/version")
    assert resp.status_code == 405 and resp.is_json
    assert "GET" in resp.headers.get("Allow", "")


def test_errors_off_the_layer_keep_flasks_default_page(client):
    resp = client.get("/no/such/page")
    assert resp.status_code == 404
    assert resp.mimetype == "text/html"


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/api/version", True),
        ("/api/printer", True),
        ("/api/printer/command", True),
        ("/api/files/local", True),
        ("/api/files/local/a/b.gcode", True),
        ("/plugin/appkeys/probe", True),
        ("/webcam/", True),
        ("/api/printer/z-offset", False),
        ("/api/files/printer", False),
        ("/api/settings/camera", False),
        ("/api/printers", False),
        ("/api/jobs", False),
        ("/", False),
    ],
)
def test_compat_paths_leave_the_native_routes_alone(path, expected):
    """Native routes share prefixes with OctoPrint's (/api/printer/*, /api/files/printer,
    /api/settings/*); only OctoPrint's own paths belong to the layer."""
    assert web.octoprint.is_compat_path(path) is expected
