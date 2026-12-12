"""web.camera.iter_mjpeg_frames(): frames from an ffmpeg MJPEG pipe (pinned for T-07.6-02)."""

import threading
import time

import pytest

import web.camera as camera

A = b"\xff\xd8AAAA\xff\xd9"
B = b"\xff\xd8BB\xff\xd9"


class Pipe:
    def __init__(self, chunks, *, block=False):
        self.chunks = list(chunks)
        self.block = block

    def read(self, size):
        if self.chunks:
            item = self.chunks.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        if self.block:
            threading.Event().wait(5)
        return b""


class Proc:
    def __init__(self, chunks, *, block=False, exited=None):
        self.stdout = Pipe(chunks, block=block)
        self.exited = exited

    def poll(self):
        return self.exited


def frames(proc, **kw):
    return list(camera.iter_mjpeg_frames(proc, **kw))


def test_without_stdout_there_are_no_frames():
    assert frames(type("P", (), {"stdout": None})()) == []


def test_frames_are_cut_at_their_markers_across_chunks():
    assert frames(Proc([b"junk" + A[:3], A[3:] + B + b"\xff\xd8partial"])) == [A, B]


def test_a_buffer_without_a_start_marker_keeps_only_its_tail():
    assert frames(Proc([b"x" * 50 + b"\xff", b"\xd8CC\xff\xd9"]), max_buffer=16) == [b"\xff\xd8CC\xff\xd9"]


def test_a_frame_without_an_end_within_the_limit_is_dropped():
    assert frames(Proc([b"\xff\xd8" + b"y" * 40, A]), max_buffer=16) == [A]


def test_a_read_error_ends_the_stream_after_the_frames_before_it():
    assert frames(Proc([A, OSError("pipe broke"), B])) == [A]


def test_a_stalled_pipe_ends_the_stream(monkeypatch):
    started = time.monotonic()
    assert frames(Proc([A], block=True), stale_timeout=0.2) == [A]
    assert time.monotonic() - started < 3


def test_an_invalid_stale_timeout_falls_back_to_the_default(monkeypatch):
    monkeypatch.setattr(camera, "_MJPEG_STALE_READ_TIMEOUT_SEC", 0.2)
    assert frames(Proc([A], block=True), stale_timeout="soon") == [A]


@pytest.mark.parametrize("item", [b"", ValueError("odd")])
def test_an_empty_or_failed_read_ends_the_stream(item):
    assert frames(Proc([A, item, B])) == [A]


def test_the_reader_gives_up_on_a_full_queue_once_ffmpeg_exited(monkeypatch):
    monkeypatch.setattr(camera, "_MJPEG_READER_QUEUE_SIZE", 1)
    proc = Proc([A] * 50, exited=0)
    before = set(threading.enumerate())
    gen = camera.iter_mjpeg_frames(proc)
    assert next(gen) == A
    (reader,) = [t for t in threading.enumerate() if t not in before and t.name == "external-mjpeg-reader"]
    gen.close()
    reader.join(5)
    assert not reader.is_alive(), "the reader thread never gave up"
