"""Readiness details and Prometheus metrics (T-07.2-02, FEAT-11): content, auth and privacy."""

import time
from types import SimpleNamespace

import pytest
from test_auth_coverage import SENSITIVE
from test_security_validation import API_KEY, _auth_headers, _install_security_state, _restore_security_state

import web.health
from web import app
from web.lib.service import RunState


class _FakeService:
    def __init__(self, state=RunState.Running, wanted=True):
        self.state = state
        self.wanted = wanted


class _FakeMqtt(_FakeService):
    def __init__(self, *, last_message_time, progress=42, active=True):
        super().__init__()
        self.last_message_time = last_message_time
        self._progress = progress
        self._active = active

    def get_state(self):
        # Everything a real get_state() carries that must never reach the outputs.
        return {
            "print": {
                "active": self._active,
                "last_progress": self._progress,
                "last_filename": "secret-part.gcode",
                "last_task_id": "task-secret",
                "preview_url": "https://cloud.example/preview.png",
            },
            "temperature": {"nozzle": 210, "nozzle_target": 215, "bed": 60, "bed_target": 60},
        }


@pytest.fixture
def client(tmp_path):
    state = _install_security_state(tmp_path)
    app.svc = SimpleNamespace(
        shutting_down=False,
        svcs={
            "mqttqueue:0": _FakeMqtt(last_message_time=time.time() - 5),
            "pppp:0": _FakeService(),
            "videoqueue:0": _FakeService(RunState.Stopped, wanted=False),
            "filetransfer": _FakeService(),
        },
    )
    try:
        yield app.test_client()
    finally:
        _restore_security_state(*state)


# --- auth ---


def test_health_stays_public_and_minimal(client):
    resp = client.get("/api/health")
    assert resp.status_code == 200
    assert resp.get_json() == {"status": "ok"}


@pytest.mark.parametrize("path", ["/api/health/details", "/metrics"])
def test_details_and_metrics_require_the_api_key(client, path):
    assert client.get(path).status_code == 401
    assert client.get(path, headers={"X-Api-Key": "wrong-key-0123456789"}).status_code == 401
    assert client.get(path, headers=_auth_headers()).status_code == 200


def test_metrics_key_in_the_url_authorizes_only_that_request(client):
    resp = client.get(f"/metrics?apikey={API_KEY}")
    assert resp.status_code == 200  # no redirect, no session cookie for a scraper
    assert "Set-Cookie" not in resp.headers
    assert client.get("/metrics").status_code == 401


def test_camera_token_does_not_open_metrics(client, monkeypatch):
    monkeypatch.setattr(web.auth, "_camera_token_valid", lambda token: True)
    assert client.get("/metrics?camera_token=anything").status_code in (401, 403)
    assert client.get("/api/health/details?camera_token=anything").status_code in (401, 403)


def test_without_an_api_key_both_are_open_like_every_other_endpoint(client):
    app.config["api_key"] = None
    assert client.get("/metrics").status_code == 200
    assert client.get("/api/health/details").status_code == 200


# --- content ---


def test_details_report_services_printers_disk_and_process(client):
    body = client.get("/api/health/details", headers=_auth_headers()).get_json()
    assert body["status"] == "ok"
    assert body["ready"] is True
    assert body["version"]
    assert body["uptime_sec"] >= 0
    assert body["services"]["pppp:0"] == {"state": "Running", "wanted": True}
    assert body["services"]["videoqueue:0"] == {"state": "Stopped", "wanted": False}
    printer = body["printers"]["0"]
    assert printer["mqtt"] == "Running"
    assert 4 <= printer["last_message_age_sec"] <= 60
    assert printer["printing"] is True
    assert printer["progress"] == 42
    assert printer["temperatures"] == {"nozzle": 210, "nozzle_target": 215, "bed": 60, "bed_target": 60}
    assert isinstance(body["ffmpeg"], bool)
    assert body["process"]["threads"] >= 1


def test_details_answer_503_when_not_configured_or_stopping(client):
    app.config["login"] = False
    resp = client.get("/api/health/details", headers=_auth_headers())
    assert resp.status_code == 503
    assert resp.get_json()["status"] == "not_configured"
    app.config["login"] = True
    app.svc.shutting_down = True
    resp = client.get("/api/health/details", headers=_auth_headers())
    assert resp.status_code == 503
    assert resp.get_json()["status"] == "stopping"


def test_disk_space_is_reported_by_volume_name_only(client, tmp_path):
    app.config["config"].config_root = tmp_path
    body = client.get("/api/health/details", headers=_auth_headers()).get_json()
    assert body["disk"]["config"]["free_bytes"] > 0
    assert body["disk"]["config"]["total_bytes"] >= body["disk"]["config"]["free_bytes"]
    text = client.get("/metrics", headers=_auth_headers()).get_data(as_text=True)
    assert 'ankerctl_disk_free_bytes{volume="config"}' in text
    for output in (str(body), text):
        assert str(tmp_path) not in output


def test_metrics_exposition_format(client):
    resp = client.get("/metrics", headers=_auth_headers())
    assert resp.mimetype == "text/plain"
    assert "version=0.0.4" in resp.headers["Content-Type"]
    text = resp.get_data(as_text=True)
    lines = text.splitlines()
    assert text.endswith("\n")
    assert "ankerctl_up 1" in lines
    assert "ankerctl_ready 1" in lines
    assert 'ankerctl_service_running{service="pppp:0"} 1' in lines
    assert 'ankerctl_service_running{service="videoqueue:0"} 0' in lines
    assert 'ankerctl_printer_printing{printer="0"} 1' in lines
    assert 'ankerctl_printer_print_progress_ratio{printer="0"} 0.42' in lines
    assert 'ankerctl_printer_temperature_celsius{printer="0",sensor="nozzle"} 210' in lines
    assert 'ankerctl_printer_target_temperature_celsius{printer="0",sensor="bed"} 60' in lines
    # Every sample belongs to a family announced with HELP and TYPE, each family once.
    families = [line.split()[2] for line in lines if line.startswith("# TYPE ")]
    assert len(families) == len(set(families))
    for line in lines:
        if line and not line.startswith("#"):
            name = line.split("{")[0].split(" ")[0]
            assert name in families, line


def test_unknown_values_are_left_out_not_reported_as_zero(client):
    app.svc.svcs["mqttqueue:0"] = _FakeMqtt(last_message_time=0.0, progress=None, active=False)
    app.svc.svcs["mqttqueue:0"].get_state = lambda: {"print": {}, "temperature": {"nozzle": None}}
    body = client.get("/api/health/details", headers=_auth_headers()).get_json()
    printer = body["printers"]["0"]
    assert printer["last_message_age_sec"] is None
    assert printer["progress"] is None
    assert printer["temperatures"] == {}
    text = client.get("/metrics", headers=_auth_headers()).get_data(as_text=True)
    assert "ankerctl_printer_mqtt_last_message_age_seconds" not in text.replace("# HELP", "").replace("# TYPE", "")
    assert 'ankerctl_printer_print_progress_ratio{printer="0"}' not in text


def test_a_failing_printer_state_does_not_fail_the_endpoints(client):
    def broken():
        raise RuntimeError("state unavailable")

    app.svc.svcs["mqttqueue:0"].get_state = broken
    assert client.get("/api/health/details", headers=_auth_headers()).status_code == 200
    assert client.get("/metrics", headers=_auth_headers()).status_code == 200


def test_outputs_carry_no_account_printer_or_file_details(client):
    body = client.get("/api/health/details", headers=_auth_headers()).get_data(as_text=True)
    text = client.get("/metrics", headers=_auth_headers()).get_data(as_text=True)
    for output in (body, text):
        leaked = [s for s in [*SENSITIVE, "secret-part", "task-secret", "cloud.example", API_KEY] if s in output]
        assert not leaked, leaked


def test_label_values_are_escaped():
    assert web.health._label('a"b\\c\nd') == 'a\\"b\\\\c\\nd'


def test_captures_volume_follows_each_printers_timelapse_output(client, tmp_path, monkeypatch):
    """A saved per-printer output directory wins over TIMELAPSE_CAPTURES_DIR (Codex on #97)."""
    default_dir = tmp_path / "env-captures"
    used_dir = tmp_path / "printer-output"
    default_dir.mkdir()
    used_dir.mkdir()
    monkeypatch.setenv("TIMELAPSE_CAPTURES_DIR", str(default_dir))
    app.svc.svcs["mqttqueue:0"].timelapse = SimpleNamespace(captures_dir=str(used_dir))
    real = web.health.shutil.disk_usage
    sizes = {str(default_dir): 900, str(used_dir): 100}

    def fake_usage(path):
        if str(path) in sizes:
            return SimpleNamespace(free=sizes[str(path)], total=1000, used=1000 - sizes[str(path)])
        return real(path)

    monkeypatch.setattr(web.health.shutil, "disk_usage", fake_usage)
    body = client.get("/api/health/details", headers=_auth_headers()).get_json()
    assert body["disk"]["captures"] == {"free_bytes": 100, "total_bytes": 1000}

    # Two printers on different filesystems: the one that fills first is reported.
    app.svc.svcs["mqttqueue:1"] = _FakeMqtt(last_message_time=time.time())
    app.svc.svcs["mqttqueue:1"].timelapse = SimpleNamespace(captures_dir=str(default_dir))
    sizes[str(default_dir)] = 50
    body = client.get("/api/health/details", headers=_auth_headers()).get_json()
    assert body["disk"]["captures"] == {"free_bytes": 50, "total_bytes": 1000}


def test_details_name_the_mqtt_broker_and_whether_the_printer_is_online(client, monkeypatch):
    """T-08.3-01: the Setup tab's broker status reads these."""
    monkeypatch.delenv("ANKERCTL_MQTT_BROKER", raising=False)
    monkeypatch.delenv("ANKERCTL_MQTT_CA_CERT", raising=False)
    body = client.get("/api/health/details", headers=_auth_headers()).get_json()
    assert body["mqtt_broker"] == {"mode": "cloud", "host": None, "port": 8789, "ca_cert": None, "error": None}
    assert body["printers"]["0"]["online"] is True

    monkeypatch.setenv("ANKERCTL_MQTT_BROKER", "local")
    monkeypatch.setenv("ANKERCTL_MQTT_LOCAL_PASSWORD_FILE", "/nonexistent/password")
    monkeypatch.setenv("ANKERCTL_MQTT_LOCAL_CA_CERT", __file__)
    app.svc.svcs["mqttqueue:0"].last_message_time = time.time() - 600
    body = client.get("/api/health/details", headers=_auth_headers()).get_json()
    broker = body["mqtt_broker"]
    assert (broker["mode"], broker["host"], broker["port"]) == ("local", "127.0.0.1", 8789)
    assert "ANKERCTL_MQTT_LOCAL_PASSWORD_FILE" in broker["error"]
    assert body["printers"]["0"]["online"] is False
