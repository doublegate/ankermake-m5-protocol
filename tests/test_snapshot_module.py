"""One module for local camera snapshots (QUAL-05, T-06.2-03).

The snapshot route, the Apprise notifier and the timelapse each assembled the same ffmpeg call
against the local /video route: ffmpeg path, host and port, temp file and the authentication
header. The copies drifted: the timelapse built its own host and port from the environment
and ignored the port given on the command line (``webserver run --port``), so its snapshots
asked the wrong port. ``web.snapshot`` is now the one place that builds that call.
"""

import os
from contextlib import contextmanager
from types import SimpleNamespace

import web
import web.auth
import web.camera
import web.snapshot
from web import runtime
from web.service.timelapse import TimelapseService

PRINTER_SETTINGS = {"effective_source": "printer", "printer_index": 0}


class _Config:
    def __init__(self, root):
        self.config_root = root
        self._cfg = SimpleNamespace(printers=[SimpleNamespace(sn="SN1", name="Printer", model="V8111")], timelapse={})

    @contextmanager
    def open(self):
        yield self._cfg


def _record_captures(monkeypatch):
    captures = []

    def fake_capture(camera_settings, ffmpeg_path, output_path, **kwargs):
        captures.append({"camera_settings": camera_settings, "ffmpeg_path": ffmpeg_path, "path": output_path, **kwargs})
        with open(output_path, "wb") as fh:
            fh.write(b"jpg")

    monkeypatch.setattr("web.camera.capture_camera_snapshot_to_file", fake_capture)
    return captures


def _header_value(header):
    return header() if callable(header) else header


def test_capture_local_snapshot_targets_the_local_server_with_a_fresh_token_per_run(monkeypatch, tmp_path):
    monkeypatch.setattr(runtime, "_local_web_host_port", lambda: ("127.0.0.1", "5555"))
    captures = _record_captures(monkeypatch)
    out = tmp_path / "snap.jpg"

    web.snapshot.capture_local_snapshot(
        PRINTER_SETTINGS, "/usr/bin/ffmpeg", str(out), timeout=7, for_timelapse=True, scale=(640, 360)
    )

    (call,) = captures
    assert call["ffmpeg_path"] == "/usr/bin/ffmpeg"
    assert call["path"] == str(out)
    assert (call["host"], call["port"]) == ("127.0.0.1", "5555")
    assert call["timeout"] == 7
    assert call["for_timelapse"] is True
    assert call["scale"] == (640, 360)
    # A factory, so every ffmpeg run gets its own single-use token, never the API key (SEC-08).
    assert callable(call["extra_headers"])
    first, second = _header_value(call["extra_headers"]), _header_value(call["extra_headers"])
    assert first.startswith(web.auth._INTERNAL_VIDEO_HEADER + ": ")
    assert first != second


def test_capture_local_snapshot_temp_returns_a_jpeg_temp_file(monkeypatch):
    monkeypatch.setattr(runtime, "_local_web_host_port", lambda: ("127.0.0.1", "4470"))
    captures = _record_captures(monkeypatch)

    path = web.snapshot.capture_local_snapshot_temp(PRINTER_SETTINGS, "ffmpeg", timeout=3)
    try:
        assert path.endswith(".jpg")
        assert captures[0]["path"] == path
        assert captures[0]["for_timelapse"] is False
        assert captures[0]["scale"] is None
    finally:
        os.remove(path)


def test_mjpeg_part_frames_one_jpeg():
    assert web.camera.mjpeg_part(b"JPEG") == (
        b"--frame\r\nContent-Type: image/jpeg\r\nCache-Control: no-store\r\nContent-Length: 4\r\n\r\nJPEG\r\n"
    )


def test_timelapse_snapshot_uses_the_port_given_on_the_command_line(monkeypatch, tmp_path):
    """``webserver run --port 5555`` sets app.config["port"], not FLASK_PORT."""
    monkeypatch.delenv("FLASK_PORT", raising=False)
    monkeypatch.delenv("FLASK_HOST", raising=False)
    monkeypatch.setitem(web.app.config, "port", 5555)
    captures = _record_captures(monkeypatch)
    monkeypatch.setattr("web.service.timelapse._resolve_ffmpeg_path", lambda: "ffmpeg")
    monkeypatch.setattr(TimelapseService, "_await_video_frame", lambda self: True)

    svc = TimelapseService(_Config(tmp_path), captures_dir=tmp_path)
    svc._capture_camera = dict(PRINTER_SETTINGS)
    svc._light_mode = "off"
    svc._current_dir = str(tmp_path / "capture")
    svc._current_filename = "cube.gcode"
    os.makedirs(svc._current_dir)
    monkeypatch.setattr(svc, "_write_meta", lambda *a, **k: None)

    svc._take_snapshot()

    (call,) = captures
    assert (call["host"], str(call["port"])) == ("127.0.0.1", "5555")
    assert call["for_timelapse"] is True
    assert _header_value(call["extra_headers"]).startswith(web.auth._INTERNAL_VIDEO_HEADER + ": ")
