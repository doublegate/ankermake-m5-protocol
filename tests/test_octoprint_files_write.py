"""Uploads and files on the OctoPrint-compatible API (T-09.3-03, ADR 0013).

``POST /api/files/local`` answers OctoPrint's 201 reply, archives every upload and can select it;
``/api/files/local/<path>`` selects, unselects and deletes; ``POST /api/job start`` prints the
selected file.
"""

import contextlib
import io
import os
import time
from types import SimpleNamespace

import pytest

import web
import web.appkeys
import web.auth
import web.octoprint
from web.service.history import PrintHistory

ADMIN_KEY = "admin-key-0123456789abcdef0123456789"
ADMIN = {"X-Api-Key": ADMIN_KEY}
IDLE = {"temperature": {"nozzle": 25, "nozzle_target": 0, "bed": 24, "bed_target": 0}}
PRINTING = {"print": {"print_state": "printing", "last_filename": "cube.gcode"}, **IDLE}
GCODE = b";TIME:600\nG28\nG1 X10\n"


class FakeMqtt:
    def __init__(self, history):
        self.state = IDLE
        self.last_message_time = time.time()
        self.history = history
        self.has_pending_print_start = False
        self.is_preparing_print = False

    def get_state(self):
        return self.state

    @property
    def is_printing(self):
        return self.state.get("print", {}).get("print_state") in ("printing", "paused")


class FakeFileTransfer:
    """FileTransferService's surface: archives (as the real service now does) and records the call."""

    def __init__(self, history):
        self.history = history
        self.calls = []
        self.fail = False
        self.archive = True

    def send_file(self, fd, user_name, rate_limit_mbps=None, start_print=True, printer_index=None):
        return self.send_bytes(
            fd.read(), fd.filename, user_name, rate_limit_mbps, start_print=start_print, printer_index=printer_index
        )

    def send_bytes(
        self, raw, filename, user_name, rate_limit_mbps=None, start_print=True, printer_index=None, archive_info=None
    ):
        new_archive = archive_info is None and self.archive
        if new_archive:  # archived before anything is sent, as the real service does
            archive_info = self.history.archive_upload(filename, raw)
        if self.fail:
            raise ConnectionError("No pppp connection to printer")
        self.calls.append({"filename": filename, "start_print": start_print, "archive_info": archive_info})
        if new_archive:
            self.history.record_upload(filename, **archive_info)
        return archive_info


class FakeServices:
    def __init__(self, ft):
        self.ft = ft

    @contextlib.contextmanager
    def borrow(self, name, timeout=None):
        assert name == "filetransfer"
        yield self.ft


class FakeConfigManager:
    def __init__(self, root):
        self.config_root = root
        self._cfg = SimpleNamespace(printers=[SimpleNamespace(name="M5", model="V8111", sn="SN0")])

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
    monkeypatch.delenv("UPLOAD_RATE_MBPS", raising=False)
    store = web.appkeys.AppKeyStore(tmp_path / "octoprint_app_keys.json", "s" * 43)
    monkeypatch.setitem(web.app.config, "api_key", ADMIN_KEY)
    monkeypatch.setitem(web.app.config, "login", True)
    monkeypatch.setitem(web.app.config, "unsupported_device", False)
    monkeypatch.setitem(web.app.config, "printer_index", 0)
    monkeypatch.setitem(web.app.config, "config", FakeConfigManager(tmp_path))
    monkeypatch.setattr(web.app, "appkeys", store, raising=False)
    history = PrintHistory(db_path=str(tmp_path / "history.db"), printer_index=0)
    mqtt = FakeMqtt(history)
    ft = FakeFileTransfer(history)
    monkeypatch.setattr(web.app, "svc", FakeServices(ft))
    monkeypatch.setattr(web.runtime, "get_mqtt_service", lambda *_: mqtt)

    @contextlib.contextmanager
    def borrow(printer_index=None, timeout=None):
        yield mqtt

    monkeypatch.setattr(web.runtime, "borrow_mqtt", borrow)
    monkeypatch.setattr(web.runtime, "borrow_request_mqtt", borrow)
    web.octoprint.clear_selection()
    web.auth._KEY_FAILURES.clear()
    yield SimpleNamespace(client=web.app.test_client(), store=store, mqtt=mqtt, ft=ft, history=history)
    web.octoprint.clear_selection()
    web.auth._KEY_FAILURES.clear()
    history.close()


def upload(env, headers=ADMIN, name="cube.gcode", data=GCODE, **fields):
    form = {"file": (io.BytesIO(data), name), **fields}
    return env.client.post("/api/files/local", data=form, headers=headers, content_type="multipart/form-data")


def key(env, scopes):
    return {"X-Api-Key": env.store.create("Test", scopes, "manual")[1]}


def stored(resp):
    return resp.get_json()["files"]["local"]["path"]


# --- the upload reply -----------------------------------------------------------------------------


def test_upload_answers_201_with_octoprints_reply(env):
    resp = upload(env)
    assert resp.status_code == 201
    body = resp.get_json()
    local = body["files"]["local"]
    relpath = local["path"]
    assert relpath.endswith("_cube.gcode") and local["name"] == relpath
    assert local["display"] == "cube.gcode" and local["origin"] == "local"
    assert local["refs"]["resource"].endswith(f"/api/files/local/{relpath}")
    assert local["refs"]["download"].endswith(f"/downloads/files/local/{relpath}")
    assert resp.headers["Location"] == local["refs"]["resource"]
    assert body["done"] is True and body["effectiveSelect"] is False and body["effectivePrint"] is False
    # The keys ankerctl answered before stay, for scripts that read them.
    assert body["status"] == "ok" and "upload_rate_mbps" in body and "upload_rate_source" in body
    assert env.ft.calls[0]["start_print"] is False


def test_every_upload_is_listed_and_downloadable(env):
    relpath = stored(upload(env))
    listed = env.client.get("/api/files/local", headers=ADMIN).get_json()["files"]
    assert [f["path"] for f in listed] == [relpath]
    assert env.client.get(f"/downloads/files/local/{relpath}", headers=ADMIN).data == GCODE


def test_upload_and_print(env):
    resp = upload(env, print="true")
    assert resp.status_code == 201
    body = resp.get_json()
    assert body["effectivePrint"] is True and body["effectiveSelect"] is True
    assert env.ft.calls[0]["start_print"] is True


def test_upload_and_select_then_start(env):
    resp = upload(env, select="true")
    assert resp.get_json()["effectiveSelect"] is True
    relpath = stored(resp)
    job = env.client.get("/api/job", headers=ADMIN).get_json()
    assert job["state"] == "Operational"
    assert job["job"]["file"]["path"] == relpath and job["job"]["file"]["display"] == "cube.gcode"
    assert job["job"]["file"]["size"] == len(GCODE) and job["job"]["file"]["origin"] == "local"
    resp = env.client.post("/api/job", json={"command": "start"}, headers=ADMIN)
    assert resp.status_code == 204
    call = env.ft.calls[-1]
    assert call["start_print"] is True and call["filename"] == "cube.gcode"
    assert call["archive_info"]["archive_relpath"] == relpath


def test_upload_without_select_selects_nothing(env):
    upload(env)
    assert env.client.get("/api/job", headers=ADMIN).get_json()["job"]["file"]["name"] is None
    assert env.client.post("/api/job", json={"command": "start"}, headers=ADMIN).status_code == 409


def test_unknown_fields_and_folders_are_ignored(env):
    assert upload(env, plateindex="1", userdata="{}", path="").status_code == 201
    assert upload(env, path="sub/dir").status_code == 201


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("path", "../outside"),
        ("path", "sub/../../etc"),
        ("path", "..\\up"),
        ("path", "/abs"),
        ("path", "\\\\server\\share"),
        ("path", "C:\\Users"),
        ("path", "a\nb"),
        ("path", "a\rb"),
        ("path", "a\x00b"),
        ("filename", "a\nb.gcode"),
        ("filename", "../cube.gcode"),
        ("filename", "/tmp/cube.gcode"),
        ("filename", "cube\x7f.gcode"),
    ],
)
def test_bad_path_or_filename_is_400(env, field, value):
    resp = upload(env, **{field: value})
    assert resp.status_code == 400
    assert resp.is_json and resp.get_json()["error"]
    assert env.ft.calls == []


@pytest.mark.parametrize("name", ["a\nb.gcode", "../cube.gcode", "x\r.gcode"])
def test_bad_upload_file_name_is_400(env, name):
    assert upload(env, name=name).status_code == 400
    assert env.ft.calls == []


def test_transfer_failure_is_a_readable_json_503(env):
    env.ft.fail = True
    resp = upload(env, select="true")
    assert resp.status_code == 503
    error = resp.get_json()["error"]
    assert "Cannot connect to the printer" in error and "\n" not in error
    assert web.octoprint.selected_file(0) is None


def test_upload_reply_when_archiving_failed(env):
    env.ft.archive = False
    resp = upload(env, select="true")
    assert resp.status_code == 201
    body = resp.get_json()
    assert body["files"]["local"]["display"] == "cube.gcode"
    assert body["effectiveSelect"] is False


def test_upload_scopes(env):
    assert upload(env, headers=key(env, ["read", "files"])).status_code == 201
    assert upload(env, headers=key(env, ["read", "files"]), print="true").status_code == 403
    assert upload(env, headers=key(env, ["read"])).status_code == 403


# --- per-file commands ------------------------------------------------------------------------------


def command(env, relpath, body, headers=ADMIN):
    return env.client.post(f"/api/files/local/{relpath}", json=body, headers=headers)


def test_select_and_unselect(env):
    relpath = stored(upload(env))
    assert command(env, relpath, {"command": "select"}).status_code == 204
    assert env.client.get("/api/job", headers=ADMIN).get_json()["job"]["file"]["path"] == relpath
    assert command(env, relpath, {"command": "unselect"}).status_code == 204
    assert env.client.get("/api/job", headers=ADMIN).get_json()["job"]["file"]["path"] is None


def test_select_with_print(env):
    relpath = stored(upload(env))
    assert command(env, relpath, {"command": "select", "print": True}).status_code == 204
    assert env.ft.calls[-1]["start_print"] is True
    assert env.ft.calls[-1]["archive_info"]["archive_relpath"] == relpath


def test_select_with_print_needs_control(env):
    relpath = stored(upload(env))
    files = key(env, ["read", "files"])
    assert command(env, relpath, {"command": "select"}, headers=files).status_code == 204
    resp = command(env, relpath, {"command": "select", "print": True}, headers=files)
    assert resp.status_code == 403
    assert len(env.ft.calls) == 1
    assert command(env, relpath, {"command": "select"}, headers=key(env, ["read"])).status_code == 403


def test_select_with_print_refused_while_printing_or_offline(env):
    relpath = stored(upload(env))
    env.mqtt.state = PRINTING
    assert command(env, relpath, {"command": "select", "print": True}).status_code == 409
    env.mqtt.state = IDLE
    env.mqtt.last_message_time = 0.0
    assert command(env, relpath, {"command": "select", "print": True}).status_code == 409
    assert len(env.ft.calls) == 1


def test_file_commands_errors(env):
    relpath = stored(upload(env))
    assert command(env, "missing.gcode", {"command": "select"}).status_code == 404
    assert command(env, relpath, {"command": "nosuchthing"}).status_code == 400
    assert command(env, relpath, {"command": "select", "print": "yes"}).status_code == 400
    for name in ("slice", "analyse", "copy", "move", "refresh_thumbnails", "uploadSd"):
        assert command(env, relpath, {"command": name}).status_code == 501


def test_delete(env):
    relpath = stored(upload(env, select="true"))
    assert env.client.delete(f"/api/files/local/{relpath}", headers=ADMIN).status_code == 204
    assert env.client.get("/api/files/local", headers=ADMIN).get_json()["files"] == []
    assert web.octoprint.selected_file(0) is None
    assert env.client.delete(f"/api/files/local/{relpath}", headers=ADMIN).status_code == 404


def test_delete_needs_files_scope(env):
    relpath = stored(upload(env))
    assert env.client.delete(f"/api/files/local/{relpath}", headers=key(env, ["read"])).status_code == 403
    assert env.client.delete(f"/api/files/local/{relpath}", headers=key(env, ["files"])).status_code == 204


def test_delete_refuses_the_printing_file(env):
    relpath = stored(upload(env))
    env.history.record_start("cube.gcode", task_id="t1", archive_relpath=relpath, archive_size=len(GCODE))
    resp = env.client.delete(f"/api/files/local/{relpath}", headers=ADMIN)
    assert resp.status_code == 409
    assert resp.is_json


# --- POST /api/job start -----------------------------------------------------------------------------


def test_start_when_the_selected_file_is_gone(env):
    relpath = stored(upload(env, select="true"))
    os.unlink(os.path.join(env.history.archive_dir, relpath))
    resp = env.client.post("/api/job", json={"command": "start"}, headers=ADMIN)
    assert resp.status_code == 409
    assert web.octoprint.selected_file(0) is None


def test_start_while_printing(env):
    upload(env, select="true")
    env.mqtt.state = PRINTING
    assert env.client.post("/api/job", json={"command": "start"}, headers=ADMIN).status_code == 409


def test_start_transfer_failure(env):
    upload(env, select="true")
    env.ft.fail = True
    resp = env.client.post("/api/job", json={"command": "start"}, headers=ADMIN)
    assert resp.status_code == 503
    assert resp.is_json


def test_selection_is_per_printer(env):
    relpath = stored(upload(env, select="true"))
    assert web.octoprint.selected_file(0) == relpath
    assert web.octoprint.selected_file(1) is None


def test_a_failed_start_keeps_no_copy_of_the_file(env):
    """Like the upload (T-05.2-05): the 503 is answered without keeping the exception, whose
    traceback would hold the route's frame and the archived G-code until the next GC pass."""
    import gc
    import tracemalloc

    size = 2 * 1024 * 1024
    upload(env, select="true", data=b"G1 X1 Y1\n" * (size // 9))
    env.ft.fail = True
    gc.collect()
    gc.disable()
    try:
        tracemalloc.start()
        base = tracemalloc.get_traced_memory()[0]
        resp = env.client.post("/api/job", json={"command": "start"}, headers=ADMIN)
        status = resp.status_code
        resp.close()
        del resp
        held = tracemalloc.get_traced_memory()[0] - base
    finally:
        tracemalloc.stop()
        gc.enable()
        gc.collect()
    assert status == 503
    assert held < size / 4, f"{held / 1e6:.1f} MB still held"


def test_upload_only_into_a_full_archive_is_507(env, monkeypatch):
    from web.service.history import ArchiveQuotaError

    def full(*args, **kwargs):
        raise ArchiveQuotaError("full")

    monkeypatch.setattr(env.history, "archive_upload", full)
    resp = upload(env)
    assert resp.status_code == 507
    assert "PRINT_HISTORY_MAX_ARCHIVE_MB" in resp.get_json()["error"]
    assert env.ft.calls == []
