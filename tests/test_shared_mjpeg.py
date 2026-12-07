"""Shared MJPEG streams (T-05.4-02): one ffmpeg per stream configuration, fanned out to every
viewer, stopped a grace period after the last viewer leaves."""

import contextlib
import os
import threading
import time

import pytest

import web.camera as camera
from web.camera import CameraCaptureError, MjpegShareRegistry


class FakeFfmpeg:
    """A Popen stand-in writing a JPEG frame to a real pipe every `interval` seconds."""

    def __init__(self, interval=0.01, frames=None):
        rfd, self._wfd = os.pipe()
        self.stdout = os.fdopen(rfd, "rb", buffering=0)
        self.terminated = threading.Event()
        self._frames = frames
        threading.Thread(target=self._write, args=(interval,), daemon=True).start()

    def _write(self, interval):
        n = 0
        try:
            while not self.terminated.is_set() and (self._frames is None or n < self._frames):
                os.write(self._wfd, b"\xff\xd8" + f"frame{n}".encode() + b"\xff\xd9")
                n += 1
                time.sleep(interval)
        except OSError:
            pass
        finally:
            with contextlib.suppress(OSError):
                os.close(self._wfd)

    def poll(self):
        return 0 if self.terminated.is_set() else None

    def terminate(self):
        self.terminated.set()

    def kill(self):
        self.terminated.set()

    def wait(self, timeout=None):
        return 0


@pytest.fixture
def registry():
    return MjpegShareRegistry(grace=0.2, frame_timeout=1.0)


def _take(sub, n):
    out = []
    for frame in sub.frames():
        out.append(frame)
        if len(out) == n:
            break
    return out


def test_two_viewers_share_one_ffmpeg(registry):
    opened = []

    def opener():
        opened.append(FakeFfmpeg())
        return opened[-1]

    a = registry.acquire(("printer", 0, 5), opener)
    b = registry.acquire(("printer", 0, 5), opener)
    frames_a, frames_b = _take(a, 3), _take(b, 3)
    assert len(opened) == 1
    assert all(f.startswith(b"\xff\xd8") and f.endswith(b"\xff\xd9") for f in frames_a + frames_b)


def test_different_settings_get_their_own_ffmpeg(registry):
    opened = []

    def opener():
        opened.append(FakeFfmpeg())
        return opened[-1]

    a = registry.acquire(("printer", 0, 5), opener)
    b = registry.acquire(("printer", 0, 10), opener)
    _take(a, 1)
    _take(b, 1)
    assert len(opened) == 2


def test_ffmpeg_stops_after_the_last_viewer_leaves(registry):
    proc = FakeFfmpeg()
    sub = registry.acquire("k", lambda: proc)
    _take(sub, 2)  # breaking out of the loop releases the subscription
    assert not proc.terminated.is_set()  # still inside the grace period
    assert proc.terminated.wait(2)
    assert registry.active_streams() == 0


def test_a_viewer_returning_within_the_grace_period_reuses_ffmpeg(registry):
    opened = []

    def opener():
        opened.append(FakeFfmpeg())
        return opened[-1]

    _take(registry.acquire("k", opener), 1)
    again = registry.acquire("k", opener)  # within 0.2 s
    time.sleep(0.4)  # past the first grace timer
    assert len(_take(again, 2)) == 2
    assert len(opened) == 1
    assert not opened[0].terminated.is_set()


def test_a_failed_start_is_reported_and_leaves_nothing_behind(registry):
    def opener():
        raise CameraCaptureError("camera offline")

    with pytest.raises(CameraCaptureError):
        registry.acquire("k", opener)
    assert registry.active_streams() == 0


def test_viewers_end_when_ffmpeg_ends_and_the_next_one_restarts_it(registry):
    opened = []

    def opener():
        opened.append(FakeFfmpeg(frames=2))
        return opened[-1]

    sub = registry.acquire("k", opener)
    assert len(list(sub.frames())) <= 2  # the stream ended: the loop ends instead of hanging
    _take(registry.acquire("k", opener), 1)
    assert len(opened) == 2


def test_a_slow_viewer_gets_the_newest_frame_not_a_backlog(registry):
    sub = registry.acquire("k", lambda: FakeFfmpeg(interval=0.005))
    it = sub.frames()
    first = int(next(it)[2:-2].removeprefix(b"frame"))
    time.sleep(0.2)  # ~40 frames go by
    second = int(next(it)[2:-2].removeprefix(b"frame"))
    sub.release()
    assert second - first > 10


def test_release_is_idempotent(registry):
    proc = FakeFfmpeg()
    sub = registry.acquire("k", lambda: proc)
    sub.release()
    sub.release()
    assert proc.terminated.wait(2)


def test_the_route_registry_is_shared(monkeypatch):
    assert isinstance(camera.shared_mjpeg_streams, MjpegShareRegistry)


def test_two_stream_viewers_share_one_ffmpeg_through_the_route(monkeypatch):
    """Two clients on /api/camera/stream for the same external camera: one ffmpeg, stopped
    after both have gone (and a HEAD request that never reads the body releases too)."""
    from test_printer_media_history_api import API_KEY, _base_config, _install_app_state, _restore_app_state

    import web
    from web import app

    cfg = _base_config()
    cfg.camera = {
        "per_printer": {
            "SN1": {
                "source": "external",
                "external": {
                    "name": "Cam",
                    "snapshot_url": "",
                    "stream_url": "rtsp://cam.local/live",
                    "refresh_sec": 2,
                },
            }
        }
    }
    opened = []

    def opener(*args, **kwargs):
        opened.append(FakeFfmpeg())
        return opened[-1]

    monkeypatch.setattr(web, "_ffmpeg_path", lambda: "/usr/bin/ffmpeg")
    monkeypatch.setattr(camera, "open_external_mjpeg_stream", opener)
    old_values, old_svc = _install_app_state(config=cfg, video_supported=False, videoqueue=None)
    client = app.test_client()
    try:
        a = client.get("/api/camera/stream", headers={"X-Api-Key": API_KEY}, buffered=False)
        b = client.get("/api/camera/stream", headers={"X-Api-Key": API_KEY}, buffered=False)
        head = client.head("/api/camera/stream", headers={"X-Api-Key": API_KEY})
        head.close()
        assert a.status_code == b.status_code == 200
        assert next(a.response).startswith(b"--frame") and next(b.response).startswith(b"--frame")
        assert len(opened) == 1
        a.close()
        b.close()
    finally:
        _restore_app_state(old_values, old_svc)
    assert opened[0].terminated.wait(2)


class _SlowToStop(FakeFfmpeg):
    def terminate(self):
        time.sleep(0.2)
        self.terminated.set()


def test_ffmpeg_is_reaped_before_viewers_see_the_end(registry):
    """A viewer whose stream ended must find ffmpeg already stopped (the route's caller checks
    for it as soon as the response is read)."""
    proc = _SlowToStop(frames=1, interval=0.5)
    sub = registry.acquire("k", lambda: proc)
    frames = list(sub.frames())
    assert frames
    assert proc.terminated.is_set()
