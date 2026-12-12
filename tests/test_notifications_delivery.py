"""Notification delivery against a real HTTP server standing in for an Apprise API server.

AppriseClient posts with ``requests`` to a ThreadingHTTPServer on the loopback interface, so the
request it builds (URL, JSON or multipart body, tag, attachments) and the way it reads each answer
are checked as they happen on the wire. AppriseNotifier is driven through its configuration and
its snapshot collaborators (T-06.4-01, ARCH-05).
"""

import email.parser
import email.policy
import json
import os
import tempfile
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

import libflagship.notifications.apprise_client as apprise_client
import web as web_module
import web.camera as web_camera
from libflagship.notifications import AppriseClient
from web import app
from web.notifications import AppriseNotifier, _parse_bool, format_bytes, format_duration


@pytest.fixture(autouse=True)
def _no_apprise_environment(monkeypatch):
    for name in list(os.environ):
        if name.startswith("APPRISE_"):
            monkeypatch.delenv(name)


class AppriseServer:
    """Records each request and answers with the next queued (status, body, content type)."""

    def __init__(self):
        self.requests = []
        self.answers = []
        self.files = {}
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                body = server.files.get(self.path)
                if body is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                server.requests.append(
                    SimpleNamespace(
                        path=self.path, content_type=self.headers.get("Content-Type", ""), body=self.rfile.read(length)
                    )
                )
                status, body, ctype = server.answers.pop(0) if server.answers else (200, b"{}", "application/json")
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)

    def answer(self, status=200, body=None, ctype="application/json"):
        data = json.dumps(body).encode() if isinstance(body, (dict, list)) else (body or b"")
        self.answers.append((status, data, ctype))

    def multipart(self, request):
        message = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
            b"Content-Type: " + request.content_type.encode() + b"\r\n\r\n" + request.body
        )
        return {part.get_param("name", header="content-disposition"): part for part in message.iter_parts()}


@pytest.fixture
def server():
    srv = AppriseServer()
    srv.thread.start()
    try:
        yield srv
    finally:
        srv.httpd.shutdown()
        srv.httpd.server_close()


def _config(server, **overrides):
    config = {
        "enabled": True,
        "server_url": server.url + "/",
        "key": "/printer-key/",
        "tag": " workshop ",
        "events": {"print_finished": True, "print_failed": False},
        "templates": {"print_finished": "{filename} done in {duration} ({missing})"},
    }
    config.update(overrides)
    return config


# --- AppriseClient --------------------------------------------------------------------------------


def test_an_event_is_posted_as_json_to_the_keyed_notify_url(server):
    server.answer(200, {"message": "Sent to 2 services"})
    client = AppriseClient(_config(server), env={})

    ok, message = client.send("print_finished", payload={"filename": "cube.gcode", "duration": "00:10:00"})

    assert (ok, message) == (True, "Sent to 2 services")
    (request,) = server.requests
    assert request.path == "/notify/printer-key"
    assert request.content_type == "application/json"
    assert json.loads(request.body) == {
        "title": "Print finished",
        "body": "cube.gcode done in 00:10:00 ({missing})",
        "tag": "workshop",
    }


def test_a_server_url_that_already_ends_in_notify_is_not_doubled(server):
    client = AppriseClient(_config(server, server_url=server.url + "/notify", tag=""), env={})

    assert client.send("print_finished", body="b", title="t") == (True, "Notification sent")
    assert server.requests[0].path == "/notify/printer-key"
    assert json.loads(server.requests[0].body) == {"title": "t", "body": "b"}


def test_disabled_events_and_settings_never_reach_the_server(server):
    assert AppriseClient(_config(server), env={}).send("print_failed")[0] is False
    assert AppriseClient(_config(server, enabled=False), env={}).send("print_finished")[0] is False
    assert AppriseClient(_config(server, key=""), env={}).send("print_finished")[0] is False
    assert server.requests == []


@pytest.mark.parametrize(
    "status, body, ctype, expected",
    [
        (500, {"error": "no services"}, "application/json", (False, "no services")),
        (404, b"not here", "text/plain", (False, "404 Not Found")),
        (200, {"success": False, "message": "bad tag"}, "application/json", (False, "bad tag")),
        (200, {"success": False}, "application/json", (False, "Apprise error")),
        (200, b"OK", "text/plain", (True, "Notification sent")),
        (302, b"", "text/plain", (False, "302 redirect not followed (the Apprise URL must not redirect)")),
    ],
)
def test_the_servers_answer_decides_the_result(server, status, body, ctype, expected):
    server.answer(status, body, ctype)
    client = AppriseClient(_config(server), env={})

    assert client.send("print_finished", payload={}) == expected


def test_an_unreachable_server_is_reported_not_raised():
    probe = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    port = probe.server_address[1]
    probe.server_close()  # nothing listens on this port any more
    client = AppriseClient(
        {"enabled": True, "server_url": f"http://127.0.0.1:{port}", "key": "k", "events": {"print_finished": True}},
        env={},
    )

    ok, message = client.send("print_finished")

    assert ok is False
    assert message


def test_a_metadata_address_is_refused_before_any_request():
    client = AppriseClient(
        {"enabled": True, "server_url": "http://169.254.169.254", "key": "k", "events": {"print_finished": True}},
        env={},
    )

    ok, message = client.send("print_finished")

    assert ok is False
    assert message.startswith("Apprise server URL refused")


def test_the_connection_test_needs_url_and_key(server):
    assert AppriseClient({}, env={}).test_connection() == (False, "Apprise server URL or key missing")

    assert AppriseClient(_config(server, enabled=False), env={}).test_connection()[0] is True
    assert json.loads(server.requests[0].body)["title"] == "Ankerctl test"


def test_a_temporary_snapshot_is_uploaded_as_a_multipart_attachment(server):
    server.answer(200, {"message": "with image"})
    with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as snap:
        snap.write(b"\xff\xd8jpeg-bytes")
    try:
        client = AppriseClient(_config(server), env={})
        ok, message = client.send("print_finished", payload={}, attachments=[snap.name, None, ""])
    finally:
        os.remove(snap.name)

    assert (ok, message) == (True, "with image")
    parts = server.multipart(server.requests[0])
    assert parts["title"].get_content() == "Print finished"
    assert parts["tag"].get_content() == "workshop"
    assert parts["attach1"].get_filename() == os.path.basename(snap.name)
    assert parts["attach1"].get_payload(decode=True) == b"\xff\xd8jpeg-bytes"


def test_a_file_outside_the_temp_directory_is_never_sent(server, tmp_path, monkeypatch):
    # A temp directory of its own, so the file is outside it wherever the checkout lives.
    temp_dir = tmp_path / "temp"
    temp_dir.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp_dir))
    secret = tmp_path / "default.json"
    secret.write_text('{"secret": "config"}')
    client = AppriseClient(_config(server), env={})

    assert client.send("print_finished", payload={}, attachments=str(secret))[0] is True

    (request,) = server.requests
    assert request.content_type == "application/json"
    assert str(secret).encode() not in request.body
    assert b"config" not in request.body


def test_a_preview_url_on_a_private_address_is_not_fetched_or_forwarded(server):
    preview = server.url + "/preview.png"
    server.files["/preview.png"] = b"png"
    client = AppriseClient(_config(server), env={})

    assert client.send("print_finished", payload={}, attachments=[preview])[0] is True

    (request,) = server.requests
    assert request.content_type == "application/json"
    assert preview.encode() not in request.body


def test_a_public_preview_url_is_downloaded_and_attached(server, monkeypatch):
    # The loopback server stands in for a public host: only the address check is relaxed.
    monkeypatch.setattr(apprise_client, "check_untrusted_url", lambda url: url)
    server.files["/thumbs/preview.png"] = b"\x89PNG-data"
    client = AppriseClient(_config(server), env={})

    assert client.send("print_finished", payload={}, attachments=[server.url + "/thumbs/preview.png"])[0] is True

    parts = server.multipart(server.requests[0])
    assert parts["attach1"].get_filename() == "preview.png"
    assert parts["attach1"].get_payload(decode=True) == b"\x89PNG-data"


def test_an_oversized_or_missing_preview_is_skipped(server, monkeypatch):
    monkeypatch.setattr(apprise_client, "check_untrusted_url", lambda url: url)
    monkeypatch.setattr(apprise_client, "_ATTACHMENT_MAX_BYTES", 4)
    server.files["/big.png"] = b"0123456789"
    before = set(os.listdir(tempfile.gettempdir()))
    client = AppriseClient(_config(server), env={})

    assert (
        client.send("print_finished", payload={}, attachments=[server.url + "/big.png", server.url + "/gone.png"])[0]
        is True
    )

    assert server.requests[0].content_type == "application/json"
    leftovers = {name for name in set(os.listdir(tempfile.gettempdir())) - before if name.endswith(".png")}
    assert leftovers == set()


def test_invalid_environment_overrides_are_ignored_with_a_warning(caplog):
    client = AppriseClient(
        {"enabled": True, "progress": {"interval_percent": 10}},
        env={
            "APPRISE_ENABLED": "perhaps",
            "APPRISE_PROGRESS_INTERVAL": "often",
            "APPRISE_PROGRESS_MAX": "300",
            "APPRISE_TAG": "t",
        },
    )

    assert client.settings["enabled"] is True
    assert client.settings["progress"]["interval_percent"] == 10
    assert client.settings["progress"]["max_value"] == 300
    assert client.settings["tag"] == "t"
    assert "Ignoring unsupported APPRISE_ENABLED='perhaps'" in caplog.text
    assert "Ignoring unsupported APPRISE_PROGRESS_INTERVAL='often'" in caplog.text


def test_templates_without_text_fall_back_to_the_event_and_payload():
    client = AppriseClient({"templates": {"print_started": ""}}, env={})

    assert client.render_template("print_started") == "print_started"
    assert client.render_template("print_started", {"a": 1}) == "print_started: {'a': 1}"


# --- formatting helpers ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "seconds, text",
    [
        (None, ""),
        ("x", ""),
        (-5, "00:00:00"),
        (0, "00:00:00"),
        (59, "00:00:59"),
        (3661, "01:01:01"),
        ("7322.9", ""),
        (360000, "100:00:00"),
    ],
)
def test_format_duration(seconds, text):
    assert format_duration(seconds) == text


@pytest.mark.parametrize(
    "num_bytes, text",
    [
        (None, ""),
        ("x", ""),
        (0, "0 B"),
        (-1, "0 B"),
        (512, "512 B"),
        (1536, "1.5 KB"),
        (10 * 1024, "10 KB"),
        (5 * 1024**3, "5.0 GB"),
        (3 * 1024**5, "3072 TB"),
    ],
)
def test_format_bytes(num_bytes, text):
    assert format_bytes(num_bytes) == text


@pytest.mark.parametrize(
    "value, parsed",
    [(None, None), (True, True), (False, False), (" Yes ", True), ("off", False), ("F", False), ("2", None)],
)
def test_parse_bool(value, parsed):
    assert _parse_bool(value) is parsed


# --- AppriseNotifier ------------------------------------------------------------------------------


class CountingConfigManager:
    def __init__(self, cfg=None, error=None):
        self.cfg = cfg
        self.error = error
        self.opens = 0

    @contextmanager
    def open(self):
        self.opens += 1
        if self.error:
            raise self.error
        yield self.cfg


def _notifier_cfg(apprise):
    return SimpleNamespace(notifications={"apprise": apprise})


def test_the_notifier_reloads_its_config_only_after_the_interval(server):
    manager = CountingConfigManager(_notifier_cfg(_config(server)))
    notifier = AppriseNotifier(manager, reload_interval=60)

    first = notifier.client()
    assert notifier.client() is first
    assert manager.opens == 1
    # defaults are merged under the stored settings
    assert notifier.settings()["templates"]["print_started"] == "Print started: {filename}"

    notifier._last_load -= 61
    assert notifier.client() is not first
    assert manager.opens == 2


def test_the_notifier_sends_through_the_configured_server(server):
    server.answer(200, {"message": "done"})
    notifier = AppriseNotifier(CountingConfigManager(_notifier_cfg(_config(server))))

    assert notifier.is_event_enabled("print_finished") is True
    assert notifier.is_event_enabled("print_failed") is False
    assert notifier.send("print_failed") == (False, "Event disabled")
    assert notifier.send("print_finished", payload={"filename": "a", "duration": "b"}) == (True, "done")
    assert json.loads(server.requests[0].body)["body"] == "a done in b ({missing})"


def test_a_failed_send_is_returned_to_the_caller(server, caplog):
    server.answer(500, {"error": "down"})
    notifier = AppriseNotifier(CountingConfigManager(_notifier_cfg(_config(server))))

    assert notifier.send("print_finished", payload={}) == (False, "down")
    assert "Apprise notify failed: down" in caplog.text


@pytest.mark.parametrize(
    "manager",
    [CountingConfigManager(cfg=None), CountingConfigManager(error=OSError("unreadable"))],
)
def test_without_a_readable_config_nothing_is_sent(manager):
    notifier = AppriseNotifier(manager)

    assert notifier.client() is None
    assert notifier.settings() == {}
    assert notifier.send("print_finished") == (False, "Apprise disabled")
    assert notifier.is_event_enabled("print_finished") is False


@pytest.mark.parametrize(
    "progress, interval, maximum, image, quality, fallback, light",
    [
        ({}, 25, None, False, "hd", True, False),
        (
            {
                "interval_percent": 0,
                "max_value": 0,
                "snapshot_quality": "4k",
                "snapshot_fallback": "maybe",
                "snapshot_light": "maybe",
            },
            1,
            None,
            False,
            "hd",
            True,
            False,
        ),
        (
            {
                "interval_percent": "500",
                "max_value": "80",
                "include_image": 1,
                "snapshot_quality": " FHD ",
                "snapshot_fallback": "no",
                "snapshot_light": "on",
            },
            100,
            80,
            True,
            "fhd",
            False,
            True,
        ),
        ({"interval_percent": "often", "max_value": "lots", "snapshot_quality": 5}, 25, None, False, "hd", True, False),
    ],
)
def test_progress_settings_are_parsed_and_clamped(progress, interval, maximum, image, quality, fallback, light):
    notifier = AppriseNotifier(None, settings={"progress": progress})

    assert notifier.progress_interval() == interval
    assert notifier.progress_max() == maximum
    assert notifier.include_image() is image
    assert notifier.snapshot_quality() == quality
    assert notifier.snapshot_fallback() is fallback
    assert notifier.snapshot_light() is light


def test_a_non_dict_progress_section_means_defaults():
    notifier = AppriseNotifier(None, settings={"progress": "broken"})

    assert (notifier.progress_interval(), notifier.progress_max(), notifier.include_image()) == (25, None, False)


# --- snapshots ------------------------------------------------------------------------------------


@pytest.fixture
def external_camera(monkeypatch):
    """An external (non-printer) camera; capture writes what ``state['frame']`` holds."""
    state = {"frame": b"\xff\xd8frame", "error": None, "calls": []}

    def capture(settings, ffmpeg, path, **kwargs):
        state["calls"].append((path, kwargs["scale"]))
        if state["error"]:
            raise state["error"]
        with open(path, "wb") as fh:
            fh.write(state["frame"])

    monkeypatch.setattr(
        web_module.runtime, "_resolve_camera_settings", lambda printer_index=None: {"effective_source": "external"}
    )
    monkeypatch.setattr(web_module.runtime, "_ffmpeg_path", lambda: "/usr/bin/ffmpeg")
    monkeypatch.setattr(web_module.runtime, "_local_web_host_port", lambda: ("127.0.0.1", 4470))
    monkeypatch.setattr(web_camera, "capture_camera_snapshot_to_file", capture)
    return state


def _image_notifier(**progress):
    return AppriseNotifier(None, settings={"progress": {"include_image": True, **progress}})


def test_a_captured_snapshot_is_attached_and_cleaned_up_afterwards(external_camera):
    notifier = _image_notifier(snapshot_quality="fhd")

    attachments, cleanup = notifier.build_attachments(preview_url="https://example.com/p.png")

    assert attachments == cleanup
    (path,) = cleanup
    with open(path, "rb") as fh:
        assert fh.read() == b"\xff\xd8frame"
    assert external_camera["calls"][0][1] == (1920, 1080)
    notifier.cleanup_attachments([*cleanup, "/nonexistent/already-gone.jpg"])
    assert not os.path.exists(path)


@pytest.mark.parametrize("frame, error", [(b"", None), (b"x", web_camera.CameraCaptureError("no camera"))])
def test_a_failed_capture_falls_back_to_the_preview_and_leaves_no_file(external_camera, frame, error):
    external_camera["frame"], external_camera["error"] = frame, error
    notifier = _image_notifier()

    assert notifier.build_attachments(preview_url="https://example.com/p.png") == (["https://example.com/p.png"], [])
    ((path, _scale),) = external_camera["calls"]
    assert not os.path.exists(path)


def test_no_image_is_attached_when_disabled_or_without_a_source(monkeypatch):
    assert AppriseNotifier(None, settings={"progress": {}}).build_attachments("https://e/p.png") == (None, [])

    monkeypatch.setattr(
        web_module.runtime, "_resolve_camera_settings", lambda printer_index=None: {"effective_source": None}
    )
    assert _image_notifier(snapshot_fallback=False).build_attachments("https://e/p.png") == (None, [])
    assert _image_notifier().build_attachments(None) == (None, [])


def test_without_ffmpeg_there_is_no_snapshot(monkeypatch, caplog):
    monkeypatch.setattr(
        web_module.runtime, "_resolve_camera_settings", lambda printer_index=None: {"effective_source": "external"}
    )
    monkeypatch.setattr(web_module.runtime, "_ffmpeg_path", lambda: None)

    assert _image_notifier()._capture_live_snapshot() is None
    assert "ffmpeg not available" in caplog.text


class FakeVideo:
    def __init__(self, last_frame_at=None):
        self.last_frame_at = last_frame_at
        self.enabled_calls = []

    def set_video_enabled(self, enabled):
        self.enabled_calls.append(enabled)


def test_waiting_for_a_video_frame():
    notifier = AppriseNotifier(None, settings={"progress": {}})

    assert notifier._await_video_frame(object()) is True  # a source without frame tracking
    assert notifier._await_video_frame(FakeVideo(last_frame_at=time.monotonic())) is True
    assert notifier._await_video_frame(FakeVideo(last_frame_at=None), timeout=0.05) is False

    late = FakeVideo(last_frame_at=None)
    threading.Timer(0.05, lambda: setattr(late, "last_frame_at", time.monotonic())).start()
    assert notifier._await_video_frame(late, timeout=2) is True


@pytest.fixture
def video_service(monkeypatch):
    video = FakeVideo()
    refs = {}
    monkeypatch.setattr(web_module.runtime, "get_video_service", lambda printer_index=None: video)
    monkeypatch.setattr(app, "svc", SimpleNamespace(refs=refs))
    return video, refs


def test_video_the_notifier_turned_on_is_turned_off_when_idle(video_service):
    video, _refs = video_service
    notifier = AppriseNotifier(None, settings={"progress": {}})
    notifier._snapshot_enabled_by_notifier = True

    notifier._snapshot_disable()

    assert video.enabled_calls == [False]
    assert notifier._snapshot_enabled_by_notifier is False


def test_video_someone_is_watching_stays_on_and_is_checked_again(video_service):
    video, refs = video_service
    refs[web_module.runtime.resolve_video_service_name(0)] = 1
    notifier = AppriseNotifier(None, settings={"progress": {}})
    notifier._snapshot_enabled_by_notifier = True

    notifier._snapshot_disable()
    timer = notifier._snapshot_timer
    timer.cancel()

    assert video.enabled_calls == []
    assert timer is not None
    assert notifier._snapshot_hold_until > time.monotonic()


def test_video_the_user_had_on_is_left_alone(video_service):
    video, _refs = video_service
    notifier = AppriseNotifier(None, settings={"progress": {}})

    notifier._schedule_snapshot_disable(was_enabled=True)
    assert notifier._snapshot_timer is None
    notifier._snapshot_disable()

    assert video.enabled_calls == []


def test_a_disable_before_the_hold_time_reschedules_itself(video_service):
    video, _refs = video_service
    notifier = AppriseNotifier(None, settings={"progress": {}})

    notifier._schedule_snapshot_disable(was_enabled=False, keepalive=30)
    first = notifier._snapshot_timer
    notifier._snapshot_disable()  # fires early: the hold time has not passed
    second = notifier._snapshot_timer
    second.cancel()
    first.cancel()

    assert second is not first
    assert video.enabled_calls == []
    assert notifier._snapshot_enabled_by_notifier is True


def test_a_zero_keepalive_schedules_nothing():
    notifier = AppriseNotifier(None, settings={"progress": {}})

    notifier._schedule_snapshot_disable(was_enabled=False, keepalive=0)

    assert notifier._snapshot_timer is None
    assert notifier._snapshot_enabled_by_notifier is False


def test_without_a_video_service_the_flag_is_cleared(monkeypatch):
    monkeypatch.setattr(web_module.runtime, "get_video_service", lambda printer_index=None: None)
    notifier = AppriseNotifier(None, settings={"progress": {}})
    notifier._snapshot_enabled_by_notifier = True

    notifier._snapshot_disable()

    assert notifier._snapshot_enabled_by_notifier is False
