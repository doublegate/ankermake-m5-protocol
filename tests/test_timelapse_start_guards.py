"""TimelapseService.start_capture(): the early exits and an unfinalized earlier capture
(pinned for T-07.6-02; the resume and same-file paths are in test_timelapse_service)."""

import os

import pytest
from test_timelapse_service import FakeConfigManager

from web.service.timelapse import _IN_PROGRESS_SUBDIR, TimelapseService


class FakeThread:
    def __init__(self, target=None, args=(), daemon=None, name=None):
        self.started = False

    def start(self):
        self.started = True

    def is_alive(self):
        return self.started


@pytest.fixture
def svc(monkeypatch, tmp_path):
    service = TimelapseService(FakeConfigManager(tmp_path), captures_dir=tmp_path)
    service.calls = []
    monkeypatch.setattr("web.service.timelapse._resolve_ffmpeg_path", lambda: "/usr/bin/ffmpeg")
    monkeypatch.setattr("web.service.timelapse.threading.Thread", FakeThread)
    monkeypatch.setattr(TimelapseService, "_resolve_capture_camera", lambda self: {"effective_source": "printer"})
    monkeypatch.setattr(TimelapseService, "_enable_video_for_timelapse", lambda self: self.calls.append("video"))
    monkeypatch.setattr(
        TimelapseService,
        "_spawn_finalize_thread",
        lambda self, d, f, n, suffix="": self.calls.append(("finalize", os.path.basename(d), f, n, suffix)),
    )
    return service


def test_a_disabled_timelapse_does_not_start(svc):
    svc._enabled = False
    svc.start_capture("cube.gcode")
    assert svc._current_dir is None
    assert svc._capture_thread is None


@pytest.mark.parametrize("name", [None, "", "unknown", " Unknown.gcode "])
def test_a_placeholder_file_name_does_not_start(svc, name):
    svc.start_capture(name)
    assert svc._current_dir is None


def test_without_ffmpeg_nothing_starts(svc, monkeypatch):
    monkeypatch.setattr("web.service.timelapse._resolve_ffmpeg_path", lambda: None)
    svc.start_capture("cube.gcode")
    assert svc._current_dir is None


def test_without_a_camera_source_nothing_starts(svc, monkeypatch):
    monkeypatch.setattr(TimelapseService, "_resolve_capture_camera", lambda self: {"effective_source": None})
    svc.start_capture("cube.gcode")
    assert (svc._current_dir, svc._capture_thread) == (None, None)


def test_a_new_capture_starts_in_a_fresh_directory(svc):
    svc.start_capture("cube.gcode")
    assert svc._current_filename == "cube.gcode"
    assert svc._frame_count == 0
    assert os.path.isdir(svc._current_dir)
    assert os.path.dirname(svc._current_dir).endswith(_IN_PROGRESS_SUBDIR)
    assert svc._capture_thread.started
    assert svc.calls == ["video"]


def test_an_unfinalized_capture_with_frames_is_assembled(svc, tmp_path):
    old = tmp_path / _IN_PROGRESS_SUBDIR / "old"
    old.mkdir(parents=True)
    svc._current_dir, svc._current_filename, svc._frame_count = str(old), "old.gcode", 3
    svc.start_capture("cube.gcode")
    assert svc._current_filename == "cube.gcode"
    assert svc.calls == ["video", ("finalize", "old", "old.gcode", 3, "_recovered")]
    assert old.exists()


def test_an_unfinalized_capture_without_frames_is_removed(svc, tmp_path):
    old = tmp_path / _IN_PROGRESS_SUBDIR / "old"
    old.mkdir(parents=True)
    svc._current_dir, svc._current_filename, svc._frame_count = str(old), "old.gcode", 0
    svc.start_capture("cube.gcode")
    assert not old.exists()
    assert svc.calls == ["video"]
