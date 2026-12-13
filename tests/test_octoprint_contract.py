"""Contract tests: ankerctl's OctoPrint-compatible API against a real OctoPrint 2.0.3 (T-09.2-03).

``tests/data/octoprint_2_0_3_responses.json`` holds responses recorded from OctoPrint 2.0.3 with
its bundled virtual printer, requested with no ``X-OctoPrint-Api-Version`` header (the shapes
ADR 0013 serves), sanitised (see its ``_recorded`` block). Only responses were recorded; no
OctoPrint code is used. Values differ by nature (another printer, another time), so the
comparison is by status code, key set and JSON type:

- every key ankerctl sends must exist in OctoPrint's response, with the same type (``null`` is
  compatible with any type, as OctoPrint itself sends ``null`` for unknown values);
- where a client needs the full set (``FULL``), every key of OctoPrint's response must be there.

The second part pins what each client checks, from the clients' source (OctoPrint-RPi
``ref-docs/octoprint-2.0-findings.md``).
"""

import contextlib
import io
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest

import web
import web.appkeys
import web.auth

FIXTURES = json.loads((Path(__file__).parent / "data" / "octoprint_2_0_3_responses.json").read_text(encoding="utf-8"))[
    "responses"
]
ADMIN_KEY = "admin-key-0123456789abcdef0123456789"
ADMIN = {"X-Api-Key": ADMIN_KEY}

IDLE = {"temperature": {"nozzle": 25, "nozzle_target": 0, "bed": 24, "bed_target": 0}}
PRINTING = {
    "print": {
        "print_state": "printing",
        "last_filename": "cube.gcode",
        "last_progress": 40,
        "elapsed": 60,
        "remaining": 90,
    },
    "temperature": {"nozzle": 210, "nozzle_target": 215, "bed": 60, "bed_target": 60},
}
PAUSED = {**PRINTING, "print": {**PRINTING["print"], "print_state": "paused"}}


def _kind(value):
    if value is None:
        return None
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    return type(value).__name__


def assert_compatible(ours, theirs, where="body", full=False, ignore=()):
    """``ours`` uses only keys and types ``theirs`` has; with ``full`` it also has all of theirs."""
    if ours is None or theirs is None:
        return
    assert _kind(ours) == _kind(theirs), f"{where}: {_kind(ours)} where OctoPrint has {_kind(theirs)}"
    if isinstance(ours, dict):
        extra = set(ours) - set(theirs) - set(ignore)
        assert not extra, f"{where}: keys OctoPrint does not send: {sorted(extra)}"
        if full:
            missing = set(theirs) - set(ours) - set(ignore)
            assert not missing, f"{where}: keys OctoPrint sends that ankerctl lacks: {sorted(missing)}"
        for key in ours:
            if key in theirs and key not in ignore:
                assert_compatible(ours[key], theirs[key], f"{where}.{key}", full=full)
    elif isinstance(ours, list) and ours and theirs:
        assert_compatible(ours[0], theirs[0], f"{where}[0]", full=full)


class FakeMqtt:
    def __init__(self, state, online=True, history=None):
        self.state = state
        self.last_message_time = time.time() if online else 0.0
        self.history = history

    def get_state(self):
        return self.state

    # The control surface of MqttQueue (write tests); what would go to the printer is recorded.
    sent: ClassVar[list] = []
    has_pending_print_start = False
    is_preparing_print = False

    @property
    def is_printing(self):
        return self.state.get("print", {}).get("print_state") in ("printing", "paused")

    def send_gcode(self, gcode):
        self.sent.append(gcode)

    def send_print_control(self, value):
        self.sent.append(value)

    def send_home(self, axis="all"):
        self.sent.append(axis)


class FakeConfigManager:
    def __init__(self, root):
        self.config_root = root
        self._cfg = SimpleNamespace(printers=[SimpleNamespace(name="M5")])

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
    from web.service.history import PrintHistory

    monkeypatch.setitem(web.app.config, "api_key", ADMIN_KEY)
    monkeypatch.setitem(web.app.config, "camera_token", "camera-token-0123456789")
    monkeypatch.setitem(web.app.config, "login", True)
    monkeypatch.setitem(web.app.config, "unsupported_device", False)
    monkeypatch.setitem(web.app.config, "printer_index", 0)
    monkeypatch.setitem(web.app.config, "config", FakeConfigManager(tmp_path))
    store = web.appkeys.AppKeyStore(tmp_path / "octoprint_app_keys.json", "s" * 43)
    monkeypatch.setattr(web.app, "appkeys", store, raising=False)
    monkeypatch.setattr(web.app, "pairing", web.appkeys.Pairing())
    monkeypatch.setattr(
        web.runtime,
        "_resolve_camera_settings",
        lambda cfg=None, printer_index=None: {"feature_available": True, "effective_source": "printer"},
    )
    history = PrintHistory(db_path=str(tmp_path / "history.db"))
    info = history.archive_upload("cube.gcode", b";TIME:600\nG28\nG1 X10\n")
    history.record_start("cube.gcode", task_id="t1", **info)
    mqtt = FakeMqtt(IDLE, history=history)
    monkeypatch.setattr(web.runtime, "get_mqtt_service", lambda *_: mqtt)
    web.auth._KEY_FAILURES.clear()
    yield SimpleNamespace(client=web.app.test_client(), mqtt=mqtt, info=info, store=store)
    web.auth._KEY_FAILURES.clear()
    history.close()


def _set(env, state, online=True):
    env.mqtt.state = state
    env.mqtt.last_message_time = time.time() if online else 0.0


def _check(resp, name, **kw):
    fixture = FIXTURES[name]
    assert resp.status_code == fixture["status"], f"{name}: {resp.status_code} vs OctoPrint {fixture['status']}"
    if fixture["body"] is not None:
        assert resp.is_json, f"{name}: not JSON"
        assert_compatible(resp.get_json(), fixture["body"], name, **kw)
    return resp.get_json()


# --- status, connection, printer, job ---------------------------------------------------------------


def test_version(env):
    _check(env.client.get("/api/version", headers=ADMIN), "version", full=True)


def test_server(env):
    _check(env.client.get("/api/server", headers=ADMIN), "server", full=True)


@pytest.mark.parametrize(
    ("name", "state", "online"),
    [
        ("connection_closed", {}, False),
        ("connection_operational", IDLE, True),
        ("connection_printing", PRINTING, True),
    ],
)
def test_connection(env, name, state, online):
    _set(env, state, online)
    body = _check(env.client.get("/api/connection", headers=ADMIN), name, full=True)
    assert body["current"]["state"] == FIXTURES[name]["body"]["current"]["state"]


@pytest.mark.parametrize(
    ("name", "state"),
    [("printer_operational", IDLE), ("printer_printing", PRINTING), ("printer_paused", PAUSED)],
)
def test_printer(env, name, state):
    _set(env, state)
    # The virtual printer reports no temperatures until heated, so its "temperature" is {} while
    # idle; ankerctl always has the nozzle and bed (compared against the printing recording).
    body = _check(env.client.get("/api/printer", headers=ADMIN), name, ignore=("temperature",))
    assert_compatible(body["state"], FIXTURES[name]["body"]["state"], f"{name}.state", full=True)
    assert body["state"]["flags"] == FIXTURES[name]["body"]["state"]["flags"] | {"sdReady": False}
    assert_compatible(body["temperature"], FIXTURES["printer_printing"]["body"]["temperature"], full=True)


def test_printer_history_and_exclude(env):
    body = _check(
        env.client.get("/api/printer?history=true", headers=ADMIN), "printer_history", ignore=("temperature",)
    )
    # OctoPrint lists its recent samples; ankerctl keeps none for this API, so the list is empty.
    assert isinstance(FIXTURES["printer_history"]["body"]["temperature"]["history"], list)
    assert body["temperature"]["history"] == []
    body = _check(env.client.get("/api/printer?exclude=temperature,sd", headers=ADMIN), "printer_exclude", full=True)
    assert set(body) == set(FIXTURES["printer_exclude"]["body"]) == {"state"}


def test_printer_offline_and_missing_chamber(env):
    _set(env, {}, online=False)
    _check(env.client.get("/api/printer", headers=ADMIN), "printer_offline", full=True)
    _check(env.client.get("/api/printer/chamber", headers=ADMIN), "printer_chamber", full=True)


@pytest.mark.parametrize(
    ("name", "state", "online"),
    [
        ("job_offline", {}, False),
        ("job_operational", IDLE, True),
        ("job_printing", PRINTING, True),
        ("job_paused", PAUSED, True),
    ],
)
def test_job(env, name, state, online):
    _set(env, state, online)
    body = _check(env.client.get("/api/job", headers=ADMIN), name)
    fixture = FIXTURES[name]["body"]
    assert_compatible(body, fixture, name, full=True)
    assert body["state"] == fixture["state"]


# --- settings, user, profiles, system ------------------------------------------------------------


def test_settings(env):
    body = _check(env.client.get("/api/settings", headers=ADMIN), "settings")
    fixture = FIXTURES["settings"]["body"]
    assert set(body) == set(fixture)  # the recording is trimmed to the sections ankerctl serves
    for key in ("webcamEnabled", "streamUrl", "snapshotUrl", "flipH", "flipV", "rotate90", "streamRatio"):
        assert key in body["webcam"] and key in fixture["webcam"]


def test_currentuser(env):
    _check(env.client.get("/api/currentuser", headers=ADMIN), "currentuser", full=True)


def test_passive_login(env):
    body = _check(env.client.post("/api/login", headers=ADMIN, json={"passive": True}), "login_passive")
    for key in ("name", "active", "apikey", "groups", "permissions"):
        assert key in body
    assert body["apikey"] is None and FIXTURES["login_passive"]["body"]["apikey"] is None


def test_logout_differs_on_purpose(env):
    """OctoPrint 2.0.3 answers 200 with the anonymous user, its docs say 204; ankerctl answers 204
    (ADR 0013). No client surveyed reads the body."""
    assert FIXTURES["logout"]["status"] == 200
    assert env.client.post("/api/logout", headers=ADMIN).status_code == 204


def test_printer_profiles(env):
    body = _check(env.client.get("/api/printerprofiles", headers=ADMIN), "printerprofiles")
    assert_compatible(
        body["profiles"]["_default"], FIXTURES["printerprofiles"]["body"]["profiles"]["_default"], full=True
    )
    _check(env.client.get("/api/printerprofiles/_default", headers=ADMIN), "printerprofile_default", full=True)


def test_system_commands(env):
    _check(env.client.get("/api/system/commands", headers=ADMIN), "system_commands", full=True)
    _check(env.client.post("/api/system/commands/core/nosuchthing", headers=ADMIN), "system_command_unknown")


# --- files ---------------------------------------------------------------------------------------


# OctoPrint's own G-code analysis, which ankerctl does not run: only its estimatedPrintTime is
# served (from the ;TIME: marker), so that object is compared as a subset.
_ANALYSIS = ("gcodeAnalysis",)


@pytest.mark.parametrize(("name", "path"), [("files", "/api/files"), ("files_local", "/api/files/local")])
def test_file_lists(env, name, path):
    resp = env.client.get(path, headers=ADMIN)
    assert resp.status_code == FIXTURES[name]["status"] == 200
    body = resp.get_json()
    assert set(body) == set(FIXTURES[name]["body"]) == {"files", "free", "total"}
    assert _kind(body["free"]) == _kind(FIXTURES[name]["body"]["free"])
    ours, theirs = body["files"][0], FIXTURES[name]["body"]["files"][0]
    # "prints" (null here) appears in OctoPrint's /api/files/local list only, not in /api/files or
    # the single-file answer; ankerctl leaves it out everywhere.
    assert_compatible(ours, theirs, f"{name}.files[0]", full=True, ignore=(*_ANALYSIS, "prints"))
    # Compared with the /api/files/local recording: in the /api/files one OctoPrint's analysis had
    # not finished, so its estimatedPrintTime was not there yet.
    analysis = FIXTURES["files_local"]["body"]["files"][0]["gcodeAnalysis"]
    assert_compatible(ours["gcodeAnalysis"], analysis, f"{name}.gcodeAnalysis")


def test_one_file(env):
    relpath = env.info["archive_relpath"]
    body = _check(env.client.get(f"/api/files/local/{relpath}", headers=ADMIN), "file_local", ignore=_ANALYSIS)
    assert_compatible(body, FIXTURES["file_local"]["body"], "file_local", full=True, ignore=_ANALYSIS)


def test_missing_files_and_sdcard(env):
    _check(env.client.get("/api/files/local/missing.gcode", headers=ADMIN), "file_local_missing", full=True)
    _check(env.client.get("/api/files/sdcard", headers=ADMIN), "files_sdcard", full=True)


# --- authentication and errors ----------------------------------------------------------------------


def test_refusals_are_403_json(env):
    _check(env.client.get("/api/printer"), "printer_no_key", full=True)
    _check(env.client.get("/api/printer", headers={"X-Api-Key": "wrong"}), "printer_wrong_key", full=True)


def test_wrong_method(env):
    resp = _check(env.client.delete("/api/version", headers=ADMIN), "method_not_allowed", full=True)
    assert resp["error"]


# --- the app-key flow ---------------------------------------------------------------------------------


def test_appkey_flow_status_codes(env):
    web.app.pairing.open("192.0.2.1")
    _check(env.client.get("/plugin/appkeys/probe"), "appkeys_probe")
    resp = env.client.post("/plugin/appkeys/request", json={"app": "Recorder", "user": "recorder"})
    body = _check(resp, "appkeys_request", full=True)
    token = body["app_token"]
    assert resp.headers["Location"].rsplit("/", 1)[1] == token
    assert set(FIXTURES["appkeys_request"]["headers"]) == {"Location"}
    _check(env.client.get(f"/plugin/appkeys/request/{token}"), "appkeys_poll_pending")
    _check(env.client.get("/plugin/appkeys/request/unknowntoken"), "appkeys_poll_unknown")


# --- what each client checks ----------------------------------------------------------------------


def test_orcaslicer_and_prusaslicer_connection_test(env):
    """``api`` must exist (PrusaSlicer 3.0: as a string) and ``text`` must start with "OctoPrint"."""
    for client_headers in ({}, ADMIN):
        body = env.client.get("/api/version", headers=client_headers).get_json()
        assert isinstance(body["api"], str)
        assert body["text"].startswith("OctoPrint")


def test_home_assistant_checks(env):
    """Probe exactly 204, request exactly 201 with the token as Location's last segment,
    plugins.discovery.upnpUuid present, 409 = printer offline, 403 = unauthorised."""
    web.app.pairing.open("192.0.2.1")
    assert env.client.get("/plugin/appkeys/probe").status_code == 204
    resp = env.client.post("/plugin/appkeys/request", json={"app": "Home Assistant", "user": "ha"})
    assert resp.status_code == 201
    assert resp.headers["Location"].rsplit("/", 1)[1] == resp.get_json()["app_token"]
    settings = env.client.get("/api/settings", headers=ADMIN).get_json()
    assert settings["plugins"]["discovery"]["upnpUuid"]
    for key in ("webcamEnabled", "streamUrl", "snapshotUrl", "flipH", "flipV"):
        assert key in settings["webcam"]
    _set(env, {}, online=False)
    assert env.client.get("/api/printer", headers=ADMIN).status_code == 409
    assert env.client.get("/api/job").status_code == 403
    assert env.client.get("/api/printer", headers={"X-Api-Key": "nope"}).status_code == 403


def test_cura_checks(env):
    """Cura: 409 on /api/printer means "printer not connected"; it reads the state flags and the
    tool0/bed temperatures, and from /api/job the state, file name, completion and times; its app-key
    request accepts 201 or 202; it validates a key with GET /api/settings (200)."""
    _set(env, {}, online=False)
    assert env.client.get("/api/printer", headers=ADMIN).status_code == 409
    _set(env, PRINTING)
    printer = env.client.get("/api/printer", headers=ADMIN).get_json()
    for flag in ("operational", "printing", "paused", "ready", "error", "closedOrError", "cancelling", "pausing"):
        assert isinstance(printer["state"]["flags"][flag], bool)
    for tool in ("tool0", "bed"):
        assert {"actual", "target"} <= set(printer["temperature"][tool])
    job = env.client.get("/api/job", headers=ADMIN).get_json()
    assert job["state"] == "Printing" and job["job"]["file"]["name"] == "cube.gcode"
    assert {"completion", "printTime", "printTimeLeft"} <= set(job["progress"])
    _record, key = env.store.create("Cura", ["read"], source="approval")
    assert env.client.get("/api/settings", headers={"X-Api-Key": key}).status_code == 200
    web.app.pairing.open("192.0.2.1")
    resp = env.client.post("/plugin/appkeys/request", json={"app": "Cura"})
    assert resp.status_code in (201, 202)


# --- the write side (T-09.3-01): status codes and error bodies as OctoPrint 2.0.3 answers ------------

WRITES = [
    ("tool_target", IDLE, True, "/api/printer/tool", {"command": "target", "targets": {"tool0": 0}}),
    ("bed_target", IDLE, True, "/api/printer/bed", {"command": "target", "target": 0}),
    ("printhead_home", IDLE, True, "/api/printer/printhead", {"command": "home", "axes": ["x", "y"]}),
    ("printhead_jog", IDLE, True, "/api/printer/printhead", {"command": "jog", "x": 1, "y": -1}),
    ("command_single", IDLE, True, "/api/printer/command", {"command": "M115"}),
    ("command_list", IDLE, True, "/api/printer/command", {"commands": ["M115", "M114"]}),
    ("command_mixed", IDLE, True, "/api/printer/command", {"command": "M115", "commands": ["M114"]}),
    ("command_unknown", IDLE, True, "/api/printer/command", {"foo": 1}),
    ("job_pause_idle", IDLE, True, "/api/job", {"command": "pause", "action": "pause"}),
    ("job_unknown", IDLE, True, "/api/job", {"command": "nosuchthing"}),
    ("connection_connect", IDLE, True, "/api/connection", {"command": "connect"}),
    ("job_pause_offline", IDLE, False, "/api/job", {"command": "pause", "action": "pause"}),
    ("tool_offline", IDLE, False, "/api/printer/tool", {"command": "target", "targets": {"tool0": 0}}),
    ("command_offline", IDLE, False, "/api/printer/command", {"command": "M115"}),
    ("job_start_printing", PRINTING, True, "/api/job", {"command": "start"}),
    ("printhead_printing", PRINTING, True, "/api/printer/printhead", {"command": "jog", "x": 1}),
    ("job_resume_printing", PRINTING, True, "/api/job", {"command": "pause", "action": "resume"}),
    ("job_pause", PRINTING, True, "/api/job", {"command": "pause", "action": "pause"}),
    ("job_cancel", PAUSED, True, "/api/job", {"command": "cancel"}),
]


@pytest.fixture
def control(env, monkeypatch):
    @contextlib.contextmanager
    def borrow(printer_index=None):
        yield env.mqtt

    monkeypatch.setattr(web.runtime, "borrow_request_mqtt", borrow)
    monkeypatch.setattr(FakeMqtt, "sent", [])
    return env


@pytest.mark.parametrize(("name", "state", "online", "path", "body"), WRITES, ids=[w[0] for w in WRITES])
def test_write_status_codes(control, name, state, online, path, body):
    _set(control, state, online)
    resp = control.client.post(path, headers=ADMIN, json=body)
    if FIXTURES[name]["body"] is None:
        assert resp.status_code == FIXTURES[name]["status"] == 204
        assert not resp.data
    else:
        _check(resp, name, full=True)


def test_write_differences_on_purpose(control):
    """Two places where ankerctl answers more strictly than OctoPrint 2.0.3 (ADR 0013: 409 when the
    state does not allow a command, 400 for invalid values): starting with no file selected
    (OctoPrint answers 204 and does nothing) and a target for a tool the printer does not have
    (OctoPrint answers 204 and ignores it)."""
    assert FIXTURES["job_start_nothing"]["status"] == FIXTURES["tool_bad_target"]["status"] == 204
    resp = control.client.post("/api/job", headers=ADMIN, json={"command": "start"})
    assert resp.status_code == 409 and resp.is_json
    resp = control.client.post("/api/printer/tool", headers=ADMIN, json={"command": "target", "targets": {"tool9": 0}})
    assert resp.status_code == 400 and resp.is_json
    assert FakeMqtt.sent == []


# --- uploads and files (T-09.3-03) -------------------------------------------------------------------


class _Transfer:
    """The file-transfer service as far as the upload needs it: archives, as the real one does."""

    def __init__(self, history):
        self.history = history

    def send_file(self, fd, user_name, rate_limit_mbps=None, start_print=True, printer_index=None):
        info = self.history.archive_upload(fd.filename, fd.read())
        self.history.record_upload(fd.filename, **info)
        return info

    def send_bytes(self, raw, filename, user_name, **kwargs):
        return kwargs.get("archive_info")


@pytest.fixture
def files(control, monkeypatch):
    history = control.mqtt.history
    transfer = _Transfer(history)

    class _Services:
        @contextlib.contextmanager
        def borrow(self, name, timeout=None):
            yield transfer

    monkeypatch.setattr(web.app, "svc", _Services())

    @contextlib.contextmanager
    def borrow(printer_index=None, timeout=None):
        yield control.mqtt

    monkeypatch.setattr(web.runtime, "borrow_mqtt", borrow)
    return control


def _upload(env, **fields):
    form = {"file": (io.BytesIO(b";TIME:600\nG28\n"), "cube.gcode"), "print": "false", **fields}
    return env.client.post("/api/files/local", data=form, headers=ADMIN, content_type="multipart/form-data")


def test_upload_reply(files):
    resp = _upload(files)
    fixture = FIXTURES["upload"]
    assert resp.status_code == fixture["status"] == 201
    assert set(fixture["headers"]) == {"Location"} and resp.headers["Location"].endswith("_cube.gcode")
    # ankerctl keeps its own keys (status, upload_rate_*) for existing scripts.
    _check(resp, "upload", full=True, ignore=("status", "upload_rate_mbps", "upload_rate_source"))


def test_upload_name_checks_differ_on_purpose(files):
    """OctoPrint 2.0.3 strips what it refuses in names (``../outside`` becomes the folder
    ``outside``, a line feed is dropped) and answers 201; ankerctl refuses with 400 (ADR 0013)."""
    assert FIXTURES["upload_bad_path"]["status"] == FIXTURES["upload_bad_name"]["status"] == 201
    assert _upload(files, path="../outside").status_code == 400
    assert _upload(files, filename="a\nb.gcode").status_code == 400


def test_file_commands_and_job_selection(files):
    relpath = _upload(files).get_json()["files"]["local"]["path"]
    url = f"/api/files/local/{relpath}"
    post = files.client.post
    _check(post(url, json={"command": "nosuchthing"}, headers=ADMIN), "file_unknown_command")
    _check(post("/api/files/local/missing.gcode", json={"command": "select"}, headers=ADMIN), "file_select_missing")
    _check(post(url, json={"command": "select"}, headers=ADMIN), "file_select")
    body = _check(files.client.get("/api/job", headers=ADMIN), "job_selected")
    assert body["job"]["file"]["path"] == relpath and FIXTURES["job_selected"]["body"]["job"]["file"]["path"]
    _check(post(url, json={"command": "unselect"}, headers=ADMIN), "file_unselect")
    post(url, json={"command": "select"}, headers=ADMIN)
    _check(post("/api/job", json={"command": "start"}, headers=ADMIN), "job_start")
    _check(files.client.delete(url, headers=ADMIN), "file_delete")
    _check(files.client.delete(url, headers=ADMIN), "file_delete_missing")


def test_delete_of_the_printing_file(files):
    # The env's history has cube.gcode as a running print.
    _check(
        files.client.delete(f"/api/files/local/{files.info['archive_relpath']}", headers=ADMIN), "file_delete_printing"
    )
