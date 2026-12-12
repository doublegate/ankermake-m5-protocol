"""Apprise snapshots from the printer camera (pinned for T-07.6-02).

AppriseNotifier._capture_live_snapshot wakes the printer's video service, may switch the
printer light on for the exposure and puts it back afterwards. These tests record each of
those steps, so splitting the method cannot reorder or drop one.
"""

import os
import threading
import time

import pytest

import web.notifications as notifications
import web.snapshot
from web import runtime
from web.camera import CAMERA_SOURCE_PRINTER, CameraCaptureError
from web.lib.service import RunState
from web.notifications import AppriseNotifier


class FakeVideo:
    def __init__(self, *, enabled=False, wanted=False, state=RunState.Stopped, light=None, restore_error=None):
        self.video_enabled = enabled
        self.wanted = wanted
        self.state = state
        self.saved_light_state = light
        self.restore_error = restore_error
        self.calls = []

    def set_video_enabled(self, value):
        self.calls.append(("video", value))

    def start(self):
        self.calls.append(("start",))

    def await_ready(self):
        self.calls.append(("await_ready",))

    def api_light_state(self, value):
        self.calls.append(("light", value))
        if value is False and self.restore_error:
            raise self.restore_error


@pytest.fixture
def camera(monkeypatch):
    state = {"video": FakeVideo(), "error": None, "frame": b"\xff\xd8frame", "events": []}

    def capture(settings, ffmpeg, path, **kwargs):
        state["events"].append(("capture", kwargs["scale"]))
        if state["error"]:
            raise state["error"]
        with open(path, "wb") as fh:
            fh.write(state["frame"])

    monkeypatch.setattr(
        runtime, "_resolve_camera_settings", lambda printer_index=None: {"effective_source": CAMERA_SOURCE_PRINTER}
    )
    monkeypatch.setattr(runtime, "_ffmpeg_path", lambda: "/usr/bin/ffmpeg")
    monkeypatch.setattr(runtime, "get_video_service", lambda index=None: state["video"])
    monkeypatch.setattr(web.snapshot, "capture_local_snapshot", capture)
    # notifications.time is the process-wide time module, so this patch is seen by every thread.
    # Threads left running by earlier tests sleep too; record only this test's own sleeps and let
    # the others really wait, or their calls land in the event list (seen on the slow armv7 job).
    test_thread = threading.current_thread()
    real_sleep = time.sleep

    def sleep(seconds):
        if threading.current_thread() is test_thread:
            state["events"].append(("sleep", seconds))
        else:
            real_sleep(seconds)

    monkeypatch.setattr(notifications.time, "sleep", sleep)
    return state


def _notifier(state, **progress):
    notifier = AppriseNotifier(None, settings={"progress": {"include_image": True, **progress}})
    notifier._schedule_snapshot_disable = lambda was_enabled: state["events"].append(("schedule_off", was_enabled))
    notifier._await_video_frame = lambda vq: state["events"].append(("frame",))
    return notifier


def _take(notifier):
    path = notifier._capture_live_snapshot()
    if path is not None:
        with open(path, "rb") as fh:
            data = fh.read()
        os.remove(path)
        return data
    return None


def test_without_a_video_service_there_is_no_snapshot(camera):
    camera["video"] = None
    assert _take(_notifier(camera)) is None
    assert camera["events"] == []


def test_a_sleeping_camera_is_woken_lit_and_put_back(camera):
    vq = camera["video"]
    assert _take(_notifier(camera, snapshot_light=True, snapshot_quality="hd")) == b"\xff\xd8frame"
    assert vq.calls == [("video", True), ("start",), ("await_ready",), ("light", True), ("light", False)]
    assert camera["events"] == [("schedule_off", False), ("frame",), ("sleep", 1.5), ("capture", (1280, 720))]


def test_a_running_camera_with_the_light_on_is_used_as_it_is(camera):
    vq = camera["video"] = FakeVideo(enabled=True, wanted=True, state=RunState.Running, light=True)
    assert _take(_notifier(camera, snapshot_light=True)) == b"\xff\xd8frame"
    assert vq.calls == []
    assert [e[0] for e in camera["events"]] == ["schedule_off", "frame", "capture"]
    assert camera["events"][0] == ("schedule_off", True)


def test_the_light_is_restored_to_its_saved_state(camera):
    vq = camera["video"] = FakeVideo(enabled=True, wanted=True, state=RunState.Running, light=False)
    _take(_notifier(camera, snapshot_light=True))
    assert vq.calls == [("light", True), ("light", False)]


def test_the_light_stays_off_unless_asked_for(camera):
    vq = camera["video"]
    _take(_notifier(camera, snapshot_light=False))
    assert ("light", True) not in vq.calls
    assert ("sleep", 1.5) not in camera["events"]


@pytest.mark.parametrize("error", [CameraCaptureError("no frame"), OSError("disk"), None])
def test_a_failed_capture_restores_the_light_and_leaves_no_file(camera, monkeypatch, error):
    made = []
    original = notifications.web.camera.create_temp_snapshot_file

    def track():
        path = original()
        made.append(path)
        return path

    monkeypatch.setattr(notifications.web.camera, "create_temp_snapshot_file", track)
    camera["error"] = error
    if error is None:
        camera["frame"] = b""  # an empty capture counts as a failure too
    vq = camera["video"]

    assert _notifier(camera, snapshot_light=True)._capture_live_snapshot() is None

    assert vq.calls[-2:] == [("light", True), ("light", False)]
    assert made and not os.path.exists(made[0])


def test_a_failed_light_restore_is_only_logged(camera, caplog):
    camera["video"] = FakeVideo(light=None, restore_error=RuntimeError("offline"))
    assert _take(_notifier(camera, snapshot_light=True)) == b"\xff\xd8frame"
    assert "failed to restore light state: offline" in caplog.text


def test_no_source_or_no_ffmpeg_means_no_snapshot(camera, monkeypatch):
    monkeypatch.setattr(runtime, "_ffmpeg_path", lambda: None)
    assert _take(_notifier(camera)) is None
    monkeypatch.setattr(runtime, "_resolve_camera_settings", lambda printer_index=None: {"effective_source": None})
    assert _take(_notifier(camera)) is None
    assert camera["video"].calls == []
