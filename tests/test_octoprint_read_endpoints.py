"""Read endpoints of the OctoPrint-compatible API (T-09.2-01, T-09.2-02, T-09.2-07; ADR 0013)."""

import json
import os
import time
import uuid
from types import SimpleNamespace

import pytest

import web
import web.appkeys
import web.auth
import web.octoprint
from web.lib import storage
from web.routes import camera as camera_routes

ADMIN_KEY = "admin-key-0123456789abcdef0123456789"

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
IDLE = {"temperature": {"nozzle": 25, "nozzle_target": 0, "bed": 24, "bed_target": 0}}


class FakeHistory:
    def __init__(self, entries):
        self.entries = entries

    def get_history(self, limit=50, offset=0, printer_index=None):
        return self.entries[:limit]


class FakeMqtt:
    def __init__(self, state, online=True, history=None):
        self.state = state
        self.last_message_time = time.time() if online else 0.0
        self.history = history

    def get_state(self):
        return self.state


class FakeConfigManager:
    def __init__(self, root, printers=1):
        self.config_root = root
        self._cfg = SimpleNamespace(printers=[SimpleNamespace(name=f"M5 {i}", model="V8111") for i in range(printers)])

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
    monkeypatch.setitem(web.app.config, "camera_token", "camera-token-0123456789")
    monkeypatch.setitem(web.app.config, "login", True)
    monkeypatch.setitem(web.app.config, "unsupported_device", False)
    monkeypatch.setitem(web.app.config, "printer_index", 0)
    monkeypatch.setitem(web.app.config, "config", FakeConfigManager(tmp_path, printers=2))
    monkeypatch.setattr(web.app, "appkeys", store, raising=False)
    monkeypatch.setattr(
        web.runtime,
        "_resolve_camera_settings",
        lambda cfg=None, printer_index=None: {"feature_available": True, "effective_source": "printer"},
    )
    mqtt = FakeMqtt(IDLE)
    monkeypatch.setattr(web.runtime, "get_mqtt_service", lambda *_: mqtt)
    web.auth._KEY_FAILURES.clear()
    yield SimpleNamespace(client=web.app.test_client(), store=store, mqtt=mqtt, root=tmp_path)
    web.auth._KEY_FAILURES.clear()


ADMIN = {"X-Api-Key": ADMIN_KEY}


def get(env, path, headers=ADMIN, **kw):
    return env.client.get(path, headers=headers, **kw)


def test_server(env):
    assert get(env, "/api/server").get_json() == {"version": "1.11.8", "safemode": None}


@pytest.mark.parametrize(
    ("state", "online", "text"),
    [(IDLE, True, "Operational"), (PRINTING, True, "Printing"), ({}, False, "Offline")],
)
def test_connection(env, state, online, text):
    env.mqtt.state, env.mqtt.last_message_time = state, (time.time() if online else 0.0)
    body = get(env, "/api/connection").get_json()
    assert body["current"]["state"] == text
    assert body["current"]["port"] == ("ankermake-0" if online else None)
    assert body["options"]["ports"] == ["ankermake-0", "ankermake-1"]  # one per configured printer
    assert body["options"]["printerProfiles"] == [{"id": "_default", "name": "AnkerMake M5"}]


def test_printer_has_all_flags_and_no_sd(env):
    env.mqtt.state = PRINTING
    body = get(env, "/api/printer").get_json()
    assert "sd" not in body
    assert set(body["state"]["flags"]) == {
        "operational",
        "printing",
        "cancelling",
        "pausing",
        "resuming",
        "finishing",
        "closedOrError",
        "error",
        "paused",
        "ready",
        "sdReady",
    }
    assert body["state"]["flags"]["printing"] is True and body["state"]["flags"]["ready"] is False
    assert body["temperature"]["bed"] == {"actual": 60, "target": 60, "offset": 0}


def test_printer_exclude_and_history(env):
    body = get(env, "/api/printer", query_string={"exclude": "temperature,sd"}).get_json()
    assert set(body) == {"state"}
    body = get(env, "/api/printer", query_string={"history": "true"}).get_json()
    assert body["temperature"]["history"] == []


def test_printer_offline_is_409(env):
    env.mqtt.last_message_time = 0.0
    resp = get(env, "/api/printer")
    assert resp.status_code == 409 and resp.get_json() == {"error": "Printer is not operational"}


@pytest.mark.parametrize("path", ["/api/printer/chamber", "/api/printer/sd"])
def test_missing_components_are_409(env, path):
    assert get(env, path).status_code == 409


def test_job_with_the_archived_file(env):
    env.mqtt.state = PRINTING
    env.mqtt.history = FakeHistory(
        [
            {
                "filename": "other.gcode",
                "archive_available": True,
                "archive_size": 1,
                "started_at": "2026-12-01T10:00:00",
            },
            {
                "filename": "cube.gcode",
                "archive_available": True,
                "archive_size": 1234,
                "started_at": "2026-12-12T10:00:00",
            },
        ]
    )
    body = get(env, "/api/job").get_json()
    assert body["job"]["file"] == {
        "name": "cube.gcode",
        "path": "cube.gcode",
        "display": "cube.gcode",
        "origin": "local",
        "size": 1234,
        "date": 1797069600,
        "upload": False,
    }
    assert body["progress"]["printTimeLeftOrigin"] == "estimate"
    assert body["job"]["estimatedPrintTime"] == 150


def test_settings_subset(env):
    body = get(env, "/api/settings").get_json()
    assert set(body) == {"api", "feature", "gcodeAnalysis", "plugins", "webcam"}
    assert body["feature"]["sdSupport"] is False
    assert body["gcodeAnalysis"]["runAt"] == "never"
    assert body["webcam"]["webcamEnabled"] is True
    assert body["webcam"]["streamUrl"].startswith("/webcam/?action=stream")
    assert body["webcam"]["snapshotUrl"].startswith("/webcam/?action=snapshot")
    uuid.UUID(body["plugins"]["discovery"]["upnpUuid"])
    assert ADMIN_KEY not in json.dumps(body)


def test_upnp_uuid_is_stored_once(env):
    first = get(env, "/api/settings").get_json()["plugins"]["discovery"]["upnpUuid"]
    second = get(env, "/api/settings").get_json()["plugins"]["discovery"]["upnpUuid"]
    assert first == second
    assert (env.root / "octoprint_upnp_uuid").read_text().strip() == first


def test_settings_cannot_be_changed_here(env):
    resp = env.client.post("/api/settings", headers=ADMIN, json={"feature": {}})
    assert resp.status_code == 501 and resp.is_json


def test_application_keys_get_their_own_webcam_token(env):
    record, key = env.store.create("Home Assistant", ["read"], source="approval")
    body = get(env, "/api/settings", headers={"X-Api-Key": key}).get_json()
    token = body["webcam"]["streamUrl"].split("token=")[1]
    assert token != key and key not in json.dumps(body)
    assert token == env.store.webcam_token(env.store.record(record["id"]))
    # The admin key gets the existing camera token in the same place.
    admin = get(env, "/api/settings").get_json()
    assert admin["webcam"]["streamUrl"].endswith("token=camera-token-0123456789")


def test_webcam_token_opens_only_the_webcam_routes(env, monkeypatch):
    monkeypatch.setattr(camera_routes, "app_api_camera_frame", lambda: ("JPEG", 200, {"Content-Type": "image/jpeg"}))
    monkeypatch.setattr(camera_routes, "app_api_camera_stream", lambda: ("MJPEG", 200))
    record, _key = env.store.create("HA", ["read"], source="approval")
    token = env.store.webcam_token(env.store.record(record["id"]))
    c = env.client
    assert c.get("/webcam/", query_string={"action": "snapshot", "token": token}).data == b"JPEG"
    assert c.get("/webcam/", query_string={"action": "stream", "token": token}).data == b"MJPEG"
    assert c.get("/downloads/camera/current", query_string={"token": token}).data == b"JPEG"
    assert c.get("/webcam/", query_string={"action": "snapshot", "token": "camera-token-0123456789"}).status_code == 200
    assert c.get("/webcam/", query_string={"action": "nope", "token": token}).status_code == 400
    assert c.get("/api/printer", query_string={"token": token}).status_code == 403
    assert c.get("/api/settings", query_string={"token": token}).status_code == 403
    assert c.get("/webcam/", query_string={"action": "snapshot", "token": "wrong"}).status_code == 403
    assert c.get("/webcam/", query_string={"action": "snapshot"}).status_code == 403
    env.store.revoke(record["id"])
    assert c.get("/webcam/", query_string={"action": "snapshot", "token": token}).status_code == 403


def test_currentuser_reports_the_keys_name_and_permissions(env):
    _record, key = env.store.create("OrcaSlicer", ["files"], source="manual")
    body = get(env, "/api/currentuser", headers={"X-Api-Key": key}).get_json()
    assert body["name"] == "OrcaSlicer"
    assert body["groups"] == []
    assert body["permissions"] == [
        "STATUS",
        "CONNECTION",
        "FILES_LIST",
        "FILES_DOWNLOAD",
        "WEBCAM",
        "SETTINGS_READ",
        "FILES_UPLOAD",
        "FILES_SELECT",
        "FILES_DELETE",
    ]
    assert "PRINT" in get(env, "/api/currentuser").get_json()["permissions"]


def test_passive_login_never_echoes_a_key(env):
    _record, key = env.store.create("Cura", ["read"], source="approval")
    resp = env.client.post("/api/login", headers={"X-Api-Key": key}, json={"passive": True})
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["apikey"] is None and body["active"] is True and body["name"] == "Cura"
    assert key not in resp.get_data(as_text=True)
    admin = env.client.post("/api/login", headers=ADMIN, json={"passive": True})
    assert ADMIN_KEY not in admin.get_data(as_text=True)


def test_login_without_passive(env):
    assert env.client.post("/api/login", headers=ADMIN, json={"user": "a", "pass": "b"}).status_code == 403
    assert env.client.post("/api/login", headers=ADMIN, json={}).status_code == 400
    assert env.client.post("/api/logout", headers=ADMIN).status_code == 204


def test_printer_profiles(env):
    body = get(env, "/api/printerprofiles").get_json()
    profile = body["profiles"]["_default"]
    assert profile["volume"]["width"] == 235.0 and profile["volume"]["height"] == 250.0
    assert profile["heatedBed"] is True and profile["extruder"]["count"] == 1
    assert get(env, "/api/printerprofiles/_default").get_json()["id"] == "_default"
    assert get(env, "/api/printerprofiles/other").status_code == 404


def test_system_commands_offer_nothing(env):
    assert get(env, "/api/system/commands").get_json() == {"core": [], "custom": [], "plugin": []}
    assert env.client.post("/api/system/commands/core/shutdown", headers=ADMIN).status_code == 404


@pytest.mark.parametrize(
    "path",
    [
        "/api/server",
        "/api/connection",
        "/api/settings",
        "/api/printerprofiles",
        "/api/currentuser",
        "/api/system/commands",
        "/webcam/?action=snapshot",
        "/downloads/camera/current",
    ],
)
def test_reads_need_a_credential(env, path):
    assert env.client.get(path).status_code == 403


# --- files (the print archive as OctoPrint's "local" storage) ------------------------------------


@pytest.fixture
def archive(env, tmp_path):
    from web.service.history import PrintHistory

    history = PrintHistory(db_path=str(tmp_path / "history.db"))
    gcode = b";generated\nG28\n;TIME:754\nG1 X1\n"
    info = history.archive_upload("cube.gcode", gcode)
    history.record_start("cube.gcode", task_id="t1", **info)
    history.record_finish(task_id="t1")
    # A second print of the same stored file lists it once.
    history.record_start("cube.gcode", task_id="t2", **info)
    env.mqtt.history = history
    yield history, info
    history.close()


def test_the_archive_is_listed_as_local_files(env, archive):
    _history, info = archive
    for path in ("/api/files", "/api/files/local", "/api/files/local?recursive=true"):
        body = get(env, path).get_json()
        assert len(body["files"]) == 1, path
        entry = body["files"][0]
        assert entry["path"] == entry["name"] == info["archive_relpath"]
        assert entry["display"] == "cube.gcode"
        assert entry["origin"] == "local" and entry["type"] == "machinecode"
        assert entry["typePath"] == ["machinecode", "gcode"]
        assert entry["size"] == info["archive_size"]
        assert isinstance(entry["date"], int)
        assert entry["gcodeAnalysis"] == {"estimatedPrintTime": 754}
        assert entry["refs"]["resource"].endswith(f"/api/files/local/{info['archive_relpath']}")
        assert entry["refs"]["download"].endswith(f"/downloads/files/local/{info['archive_relpath']}")
        assert isinstance(body["free"], int) and isinstance(body["total"], int)


def test_the_archive_quota_is_free_and_total(env, archive, monkeypatch):
    monkeypatch.setenv("PRINT_HISTORY_MAX_ARCHIVE_MB", "1")
    body = get(env, "/api/files/local").get_json()
    assert body["total"] == 1024 * 1024
    assert body["free"] == 1024 * 1024 - archive[1]["archive_size"]


def test_quota_free_space_counts_the_whole_shared_archive(env, archive, monkeypatch):
    """The quota covers every printer's files and thumbnails, not only the ones listed."""
    history, info = archive
    other = os.path.join(history.archive_dir, "other-printers-file.gcode")
    with open(other, "wb") as fh:
        fh.write(b"x" * 300_000)
    monkeypatch.setenv("PRINT_HISTORY_MAX_ARCHIVE_MB", "1")
    body = get(env, "/api/files/local").get_json()
    assert body["free"] == 1024 * 1024 - storage.tree_size(history.archive_dir)
    assert body["free"] <= 1024 * 1024 - 300_000 - info["archive_size"]


def test_one_file_and_its_download(env, archive):
    relpath = archive[1]["archive_relpath"]
    body = get(env, f"/api/files/local/{relpath}").get_json()
    assert body["display"] == "cube.gcode"
    resp = get(env, f"/downloads/files/local/{relpath}")
    assert resp.status_code == 200 and resp.data.startswith(b";generated")
    assert "cube.gcode" in resp.headers["Content-Disposition"]


@pytest.mark.parametrize("name", ["missing.gcode", "../history.db", "a/b.gcode", "..%2Fhistory.db"])
def test_unknown_or_escaping_files_are_404(env, archive, name):
    assert get(env, f"/api/files/local/{name}").status_code == 404
    assert get(env, f"/downloads/files/local/{name}").status_code == 404


def test_files_without_a_history_are_an_empty_list(env):
    env.mqtt.history = None
    body = get(env, "/api/files/local").get_json()
    assert body["files"] == []


def test_files_need_the_read_scope(env, archive):
    assert env.client.get("/api/files/local").status_code == 403
    _record, key = env.store.create("dash", ["read"], source="manual")
    assert get(env, "/api/files/local", headers={"X-Api-Key": key}).status_code == 200


def test_webcam_urls_keep_the_requested_printer(env):
    """/api/settings?printer_index=1 must hand out URLs for printer 1's camera, not the active one."""
    body = get(env, "/api/settings", query_string={"printer_index": 1}).get_json()
    assert "printer_index=1" in body["webcam"]["streamUrl"]
    assert "printer_index=1" in body["webcam"]["snapshotUrl"]
    default = get(env, "/api/settings").get_json()
    assert "printer_index" not in default["webcam"]["streamUrl"]  # the active printer, as before


def test_files_are_scoped_to_the_requested_printer(env, tmp_path):
    """Printer instances share history.db; one printer's archive must not show another's files."""
    from web.service.history import PrintHistory

    shared = str(tmp_path / "shared.db")
    p0, p1 = PrintHistory(db_path=shared, printer_index=0), PrintHistory(db_path=shared, printer_index=1)
    try:
        mine = p1.archive_upload("mine.gcode", b";TIME:1\nG28\n")
        p1.record_start("mine.gcode", task_id="m", **mine)
        theirs = p0.archive_upload("theirs.gcode", b";TIME:1\nG28\n")
        p0.record_start("theirs.gcode", task_id="t", **theirs)
        env.mqtt.history = p1
        listing = get(env, "/api/files/local", query_string={"printer_index": 1})
        assert listing.status_code == 200, listing.get_json()
        names = [f["display"] for f in listing.get_json()["files"]]
        assert names == ["mine.gcode"]
        refs = listing.get_json()["files"][0]["refs"]
        for url in refs.values():  # the references keep the printer, so they reach the listed file
            assert "printer_index=1" in url
            assert env.client.get(url.replace("http://localhost", ""), headers=ADMIN).status_code == 200
        other = theirs["archive_relpath"]
        assert get(env, f"/api/files/local/{other}", query_string={"printer_index": 1}).status_code == 404
        assert get(env, f"/downloads/files/local/{other}", query_string={"printer_index": 1}).status_code == 404
    finally:
        p0.close()
        p1.close()


def test_old_files_stay_reachable_beyond_any_list_limit(env, tmp_path, monkeypatch):
    from web.service.history import PrintHistory

    monkeypatch.setenv("PRINT_HISTORY_MAX_ENTRIES", "5000")
    history = PrintHistory(db_path=str(tmp_path / "many.db"), printer_index=0)
    try:
        first = history.archive_upload("first.gcode", b";TIME:1\nG28\n")
        history.record_start("first.gcode", task_id="first", **first)
        again = history.archive_upload("again.gcode", b";TIME:1\nG28\n")
        for i in range(1100):  # repeated prints of one other file fill any row limit before de-duplication
            history.record_start("again.gcode", task_id=f"a{i}", **again)
        env.mqtt.history = history
        relpath = first["archive_relpath"]
        assert get(env, f"/api/files/local/{relpath}").status_code == 200
        assert relpath in [f["path"] for f in get(env, "/api/files/local").get_json()["files"]]
    finally:
        history.close()
