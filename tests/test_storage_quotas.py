"""Disk-space limits (T-07.2-01, OPS-06, FEAT-05): the free-space floor, the G-code archive and
timelapse byte quotas, raw-frame retention and log rotation, on real files in tmp dirs."""

import contextlib
import errno
import logging
import logging.handlers
import os
import shutil
import sqlite3
import time
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

import web.lib.storage as storage
import web.service.timelapse as timelapse_module
from web.service.history import PrintHistory
from web.service.timelapse import _IN_PROGRESS_SUBDIR, TimelapseService

MB = 1024 * 1024


def _floor_above_free_space(path):
    """An ANKERCTL_MIN_FREE_MB value larger than the free space on ``path``'s filesystem."""
    return str(shutil.disk_usage(path).free // MB + 1024)


# --- web.lib.storage ---


def test_quota_and_floor_defaults(monkeypatch):
    monkeypatch.delenv("ANKERCTL_MIN_FREE_MB", raising=False)
    monkeypatch.delenv("PRINT_HISTORY_MAX_ARCHIVE_MB", raising=False)
    assert storage.min_free_bytes() == 64 * MB  # what the archive kept before it was configurable
    assert storage.archive_quota_bytes() == 0  # no quota: nothing deleted
    monkeypatch.setenv("PRINT_HISTORY_MAX_ARCHIVE_MB", "3")
    monkeypatch.setenv("ANKERCTL_MIN_FREE_MB", "0")
    assert storage.archive_quota_bytes() == 3 * MB
    assert storage.min_free_bytes() == 0
    monkeypatch.setenv("PRINT_HISTORY_MAX_ARCHIVE_MB", "-1")
    assert storage.archive_quota_bytes() == 0


def test_has_room_honours_the_floor(monkeypatch, tmp_path):
    monkeypatch.setenv("ANKERCTL_MIN_FREE_MB", "0")
    assert storage.has_room(tmp_path)
    monkeypatch.setenv("ANKERCTL_MIN_FREE_MB", _floor_above_free_space(tmp_path))
    assert not storage.has_room(tmp_path)
    # A filesystem that cannot be measured does not block writes.
    assert storage.has_room(tmp_path / "missing" / "dir")


def test_tree_size_counts_regular_files_without_following_links(tmp_path):
    (tmp_path / "a").write_bytes(b"x" * 100)
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b").write_bytes(b"x" * 50)
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    (outside / "big").write_bytes(b"x" * 1000)
    (tmp_path / "link").symlink_to(outside, target_is_directory=True)
    (tmp_path / "filelink").symlink_to(outside / "big")
    assert storage.tree_size(tmp_path) == 150
    assert storage.tree_size(tmp_path / "a") == 100
    assert storage.tree_size(tmp_path / "nothing") == 0


def test_low_space_notice_logs_once_and_on_recovery(monkeypatch, tmp_path, caplog):
    notice = storage.LowSpaceNotice(logging.getLogger("test.storage"), "Thing")
    monkeypatch.setenv("ANKERCTL_MIN_FREE_MB", _floor_above_free_space(tmp_path))
    with caplog.at_level(logging.INFO, logger="test.storage"):
        assert not notice.check(tmp_path)
        assert not notice.check(tmp_path)
        monkeypatch.setenv("ANKERCTL_MIN_FREE_MB", "0")
        assert notice.check(tmp_path)
        assert notice.check(tmp_path)
    messages = [r.getMessage() for r in caplog.records]
    assert len(messages) == 2
    assert messages[0].startswith("Thing: not writing")
    assert messages[1] == "Thing: free space recovered; writing again"


# --- G-code archive quota (PRINT_HISTORY_MAX_ARCHIVE_MB) ---


def _archive_print(history, name, task_id, *, finish=True, size=MB):
    info = history.archive_upload(name, b"G1 X1\n" + b";" * (size - 6))
    history.record_start(name, task_id=task_id, archive_relpath=info["archive_relpath"], archive_size=size)
    if finish:
        history.record_finish(task_id=task_id, progress=100)
    return info["archive_relpath"]


def _settled_history(db_path, **kwargs):
    """A fresh store on the same database, so no earlier store's background prune can race."""
    time.sleep(0.05)
    return PrintHistory(db_path=db_path, **kwargs)


def test_archive_quota_unset_keeps_every_archive(monkeypatch, tmp_path):
    monkeypatch.setenv("ANKERCTL_MIN_FREE_MB", "0")
    monkeypatch.delenv("PRINT_HISTORY_MAX_ARCHIVE_MB", raising=False)
    db = tmp_path / "history.db"
    history = PrintHistory(db_path=db)
    names = [_archive_print(history, f"part{i}.gcode", f"t{i}") for i in range(4)]

    settled = _settled_history(db)
    settled._prune()

    assert sorted(os.listdir(tmp_path / "gcode_archive")) == sorted(names)


def test_archive_quota_removes_the_oldest_archives_and_keeps_the_history(monkeypatch, tmp_path, caplog):
    monkeypatch.setenv("ANKERCTL_MIN_FREE_MB", "0")
    db = tmp_path / "history.db"
    history = PrintHistory(db_path=db)
    names = [_archive_print(history, f"part{i}.gcode", f"t{i}") for i in range(4)]

    monkeypatch.setenv("PRINT_HISTORY_MAX_ARCHIVE_MB", "2")
    settled = _settled_history(db)
    with caplog.at_level(logging.INFO, logger="history"):
        settled._prune()

    assert sorted(os.listdir(tmp_path / "gcode_archive")) == sorted(names[2:])
    entries = {e["filename"]: e for e in settled.get_history(limit=10)}
    assert len(entries) == 4  # the prints stay in the history, only the stored G-code goes
    assert entries["part0.gcode"]["archive_relpath"] is None
    assert entries["part1.gcode"]["archive_relpath"] is None
    assert entries["part3.gcode"]["archive_relpath"] == names[3]
    assert any("PRINT_HISTORY_MAX_ARCHIVE_MB" in r.getMessage() for r in caplog.records)


def test_archive_quota_never_removes_an_active_print(monkeypatch, tmp_path):
    monkeypatch.setenv("ANKERCTL_MIN_FREE_MB", "0")
    db = tmp_path / "history.db"
    other = PrintHistory(db_path=db, printer_index=1)
    active = _archive_print(other, "running.gcode", "run", finish=False)  # oldest, still printing
    history = PrintHistory(db_path=db, printer_index=0)
    done = [_archive_print(history, f"part{i}.gcode", f"t{i}") for i in range(2)]

    monkeypatch.setenv("PRINT_HISTORY_MAX_ARCHIVE_MB", "1")
    settled = _settled_history(db, printer_index=0)
    settled._prune()

    assert os.listdir(tmp_path / "gcode_archive") == [active]
    assert all(not (tmp_path / "gcode_archive" / name).exists() for name in done)


class _FailingCommit:
    """A connection whose commit fails, as on a full or failing disk."""

    def __init__(self, conn):
        self._conn = conn

    def commit(self):
        raise sqlite3.OperationalError("disk I/O error")

    def __getattr__(self, name):
        return getattr(self._conn, name)


def test_archive_quota_deletes_nothing_when_the_commit_fails(monkeypatch, tmp_path):
    monkeypatch.setenv("ANKERCTL_MIN_FREE_MB", "0")
    db = tmp_path / "history.db"
    history = PrintHistory(db_path=db)
    names = [_archive_print(history, f"part{i}.gcode", f"t{i}") for i in range(3)]
    old = time.time() - 2 * 3600  # past the grace period of the unreferenced-file sweep
    for name in names:
        os.utime(tmp_path / "gcode_archive" / name, (old, old))

    monkeypatch.setenv("PRINT_HISTORY_MAX_ARCHIVE_MB", "1")
    settled = _settled_history(db)
    real = settled._conn
    settled._conn = _FailingCommit(real)
    with pytest.raises(sqlite3.OperationalError):
        settled._prune_locked()
    settled._conn = real

    assert sorted(os.listdir(tmp_path / "gcode_archive")) == sorted(names)
    assert all(e["archive_relpath"] for e in settled.get_history(limit=10))


def test_archive_upload_refuses_below_the_free_space_floor(monkeypatch, tmp_path):
    history = PrintHistory(db_path=tmp_path / "history.db")
    monkeypatch.setenv("ANKERCTL_MIN_FREE_MB", _floor_above_free_space(tmp_path))
    with pytest.raises(OSError) as err:
        history.archive_upload("cube.gcode", b"G28\n")
    assert err.value.errno == errno.ENOSPC
    assert os.listdir(tmp_path / "gcode_archive") == []


# --- timelapse quota (TIMELAPSE_MAX_STORAGE_MB), raw frames, floor ---


class _Config:
    def __init__(self, root, max_videos=0):
        self.config_root = root
        self._cfg = SimpleNamespace(
            printers=[SimpleNamespace(sn="SN1", name="Printer", model="V8111")],
            timelapse={"enabled": True, "interval": 5, "max_videos": max_videos, "save_persistent": True},
        )

    @contextmanager
    def open(self):
        yield self._cfg


def _service(tmp_path):
    return TimelapseService(_Config(tmp_path), captures_dir=tmp_path / "captures")


def _stamp(path, when):
    os.utime(path, (when, when))


def _video(svc, name, when, size=MB):
    path = os.path.join(svc._captures_dir, f"{svc._printer_scope}_{name}.mp4")
    with open(path, "wb") as fh:
        fh.write(b"\0" * size)
    _stamp(path, when)
    return path


def _collection(svc, name, when, *, video=None, manual=False, size=MB):
    path = os.path.join(svc._snapshot_archive_base(), f"{svc._printer_scope}_{name}")
    os.makedirs(path)
    with open(os.path.join(path, "frame_00000.jpg"), "wb") as fh:
        fh.write(b"\0" * size)
    video_name = os.path.basename(video) if video else None
    svc._write_meta(path, name, 1, video_filename=video_name, status="manual" if manual else "archived")
    _stamp(path, when)
    return path


def _media(tmp_path):
    svc = _service(tmp_path)
    now = time.time()
    items = {"manual": _collection(svc, "manual", now - 500, manual=True)}
    for i in range(3):
        video = _video(svc, f"part{i}", now - 400 + 100 * i)
        items[f"video{i}"] = video
        items[f"frames{i}"] = _collection(svc, f"part{i}", now - 400 + 100 * i, video=video)
    in_progress = os.path.join(svc._captures_dir, _IN_PROGRESS_SUBDIR, f"{svc._printer_scope}_running")
    os.makedirs(in_progress)
    with open(os.path.join(in_progress, "frame_00000.jpg"), "wb") as fh:
        fh.write(b"\0" * 5 * MB)
    _stamp(in_progress, now - 1000)  # older than everything, still never touched
    items["in_progress"] = in_progress
    return svc, items


def test_timelapse_quota_unset_keeps_everything(monkeypatch, tmp_path):
    monkeypatch.delenv("TIMELAPSE_MAX_STORAGE_MB", raising=False)
    svc, items = _media(tmp_path)
    svc._prune_to_storage_quota()
    assert all(os.path.exists(path) for path in items.values())


def test_timelapse_quota_removes_oldest_media_first(monkeypatch, tmp_path):
    svc, items = _media(tmp_path)  # 7 MB of finished media, 5 MB in progress
    monkeypatch.setenv("TIMELAPSE_MAX_STORAGE_MB", "3")
    svc._prune_to_storage_quota()

    gone = {"manual", "video0", "frames0", "video1", "frames1"}
    for key, path in items.items():
        assert os.path.exists(path) == (key not in gone), key


def test_timelapse_quota_keeps_the_newest_video_and_frames_even_when_over(monkeypatch, tmp_path):
    svc, items = _media(tmp_path)
    monkeypatch.setenv("TIMELAPSE_MAX_STORAGE_MB", "1")
    svc._prune_to_storage_quota()
    assert sorted(k for k, p in items.items() if os.path.exists(p)) == ["frames2", "in_progress", "video2"]


def test_timelapse_quota_ignores_other_printers_media(monkeypatch, tmp_path):
    svc, items = _media(tmp_path)
    foreign = os.path.join(svc._captures_dir, "printer_OTHER_part.mp4")
    with open(foreign, "wb") as fh:
        fh.write(b"\0" * 4 * MB)
    _stamp(foreign, time.time() - 5000)
    monkeypatch.setenv("TIMELAPSE_MAX_STORAGE_MB", "100")
    svc._prune_to_storage_quota()
    assert os.path.exists(foreign)
    assert all(os.path.exists(path) for path in items.values())


def _in_progress_capture(svc, frames=2):
    path = os.path.join(svc._in_progress_base(), f"{svc._printer_scope}_cube")
    os.makedirs(path)
    for i in range(frames):
        with open(os.path.join(path, f"frame_{i:05d}.jpg"), "wb") as fh:
            fh.write(b"\xff\xd8frame")
    return path


def _fake_assembly(svc, monkeypatch, result="ok"):
    def assemble(dir_path, filename, frame_count, suffix=""):
        if result is None:
            return None
        name = f"{svc._printer_scope}_cube{suffix}.mp4"
        with open(os.path.join(svc._captures_dir, name), "wb") as fh:
            fh.write(b"video")
        return name

    monkeypatch.setattr(svc, "_assemble_video_from", assemble)


def test_raw_frames_are_kept_by_default(monkeypatch, tmp_path):
    monkeypatch.delenv("TIMELAPSE_KEEP_RAW_FRAMES", raising=False)
    svc = _service(tmp_path)
    _fake_assembly(svc, monkeypatch)
    capture = _in_progress_capture(svc)
    svc._finalize_capture_dir(capture, "cube.gcode", 2)
    assert len(os.listdir(svc._snapshot_archive_base())) == 1


def test_raw_frames_are_dropped_after_a_video_when_not_kept(monkeypatch, tmp_path):
    monkeypatch.setenv("TIMELAPSE_KEEP_RAW_FRAMES", "false")
    svc = _service(tmp_path)
    _fake_assembly(svc, monkeypatch)
    capture = _in_progress_capture(svc)
    video = svc._finalize_capture_dir(capture, "cube.gcode", 2)
    assert video and os.path.exists(os.path.join(svc._captures_dir, video))
    assert not os.path.exists(capture)
    assert os.listdir(svc._snapshot_archive_base()) == []


def test_raw_frames_stay_when_the_video_failed(monkeypatch, tmp_path):
    monkeypatch.setenv("TIMELAPSE_KEEP_RAW_FRAMES", "false")
    svc = _service(tmp_path)
    _fake_assembly(svc, monkeypatch, result=None)
    capture = _in_progress_capture(svc)
    assert svc._finalize_capture_dir(capture, "cube.gcode", 2) is None
    assert len(os.listdir(svc._snapshot_archive_base())) == 1


def test_finalize_applies_the_storage_quota(monkeypatch, tmp_path):
    svc, items = _media(tmp_path)
    monkeypatch.setenv("TIMELAPSE_MAX_STORAGE_MB", "3")
    _fake_assembly(svc, monkeypatch)
    capture = _in_progress_capture(svc)
    svc._finalize_capture_dir(capture, "cube.gcode", 2)
    assert not os.path.exists(items["manual"])
    assert not os.path.exists(items["video0"])
    assert os.path.exists(items["in_progress"])


def test_snapshot_is_skipped_below_the_free_space_floor(monkeypatch, tmp_path, caplog):
    svc = _service(tmp_path)
    capture = _in_progress_capture(svc, frames=0)
    svc._current_dir = capture
    svc._capture_camera = {"effective_source": "external"}
    calls = []
    monkeypatch.setattr(timelapse_module, "_resolve_ffmpeg_path", lambda: "/usr/bin/ffmpeg")
    monkeypatch.setattr(
        timelapse_module.web.snapshot,
        "capture_local_snapshot",
        lambda *args, **kwargs: calls.append(args),
    )
    monkeypatch.setenv("ANKERCTL_MIN_FREE_MB", _floor_above_free_space(tmp_path))
    with caplog.at_level(logging.WARNING, logger="timelapse"):
        svc._take_snapshot()
        svc._take_snapshot()
    assert calls == []
    assert sum("not writing" in r.getMessage() for r in caplog.records) == 1

    monkeypatch.setenv("ANKERCTL_MIN_FREE_MB", "0")
    svc._take_snapshot()
    assert len(calls) == 1


def test_assembly_is_skipped_below_the_free_space_floor(monkeypatch, tmp_path):
    svc = _service(tmp_path)
    capture = _in_progress_capture(svc)
    monkeypatch.setattr(timelapse_module, "_resolve_ffmpeg_path", lambda: "/usr/bin/ffmpeg")

    def no_ffmpeg(*args, **kwargs):
        raise AssertionError("ffmpeg must not run below the floor")

    monkeypatch.setattr(timelapse_module.subprocess, "run", no_ffmpeg)
    monkeypatch.setenv("ANKERCTL_MIN_FREE_MB", _floor_above_free_space(tmp_path))
    assert svc._assemble_video_from(capture, "cube.gcode", 2) is None
    assert len(os.listdir(capture)) == 2  # the frames are kept


def test_manual_snapshot_is_refused_below_the_free_space_floor(monkeypatch, tmp_path):
    svc = _service(tmp_path)
    source = tmp_path / "snap.jpg"
    source.write_bytes(b"\xff\xd8snap")
    monkeypatch.setenv("ANKERCTL_MIN_FREE_MB", _floor_above_free_space(tmp_path))
    with pytest.raises(OSError) as err:
        svc.save_manual_snapshot(str(source))
    assert err.value.errno == errno.ENOSPC
    assert os.listdir(svc._snapshot_archive_base()) == []


# --- log rotation (ANKERCTL_LOG_MAX_MB, ANKERCTL_LOG_BACKUPS) ---


_NAMED = ("mqtt", "web", "history", "timelapse", "homeassistant")


@contextmanager
def _logging_to(log_dir, monkeypatch):
    from cli import logfmt

    root = logging.getLogger()
    saved = (root.handlers[:], root.level, {n: logging.getLogger(n).handlers[:] for n in _NAMED})

    def fake_basic_config(*, handlers=None, level=None):
        root.handlers = list(handlers or [])
        root.setLevel(level)

    monkeypatch.setattr(logging, "basicConfig", fake_basic_config)
    root.handlers = []
    try:
        logfmt.setup_logging(level=logging.INFO, log_dir=str(log_dir))
        yield
    finally:
        loggers = [root, *(logging.getLogger(n) for n in _NAMED)]
        for logger in loggers:
            for handler in logger.handlers:
                with contextlib.suppress(Exception):
                    handler.close()
        root.handlers, level, named = saved
        root.setLevel(level)
        for name, handlers in named.items():
            logging.getLogger(name).handlers = handlers


def _file_handlers(log_dir, name=None):
    """The file handlers ``setup_logging`` attached for ``log_dir`` (other tests may leave theirs)."""
    logger = logging.getLogger(name)
    return [
        h
        for h in logger.handlers
        if isinstance(h, logging.FileHandler)
        and os.path.realpath(os.path.dirname(h.baseFilename)) == os.path.realpath(log_dir)
    ]


def test_log_files_rotate_by_default(monkeypatch, tmp_path):
    monkeypatch.delenv("ANKERCTL_LOG_MAX_MB", raising=False)
    monkeypatch.delenv("ANKERCTL_LOG_BACKUPS", raising=False)
    with _logging_to(tmp_path, monkeypatch):
        handlers = _file_handlers(tmp_path) + [h for n in _NAMED for h in _file_handlers(tmp_path, n)]
        assert len(handlers) == 6
        for handler in handlers:
            assert isinstance(handler, logging.handlers.RotatingFileHandler)
            assert handler.maxBytes == 10 * MB
            assert handler.backupCount == 4


def test_log_rotation_keeps_the_configured_backups(monkeypatch, tmp_path):
    monkeypatch.setenv("ANKERCTL_LOG_MAX_MB", "1")
    monkeypatch.setenv("ANKERCTL_LOG_BACKUPS", "2")
    with _logging_to(tmp_path, monkeypatch):
        logger = logging.getLogger("history")
        line = "x" * 1000
        for _ in range(4 * 1024):  # about 4 MB through history.log (and ankerctl.log)
            logger.info(line)
    names = set(os.listdir(tmp_path))
    assert {"history.log", "history.log.1", "history.log.2"} <= names
    assert "history.log.3" not in names
    for name in ("history.log", "history.log.1", "history.log.2"):
        assert os.path.getsize(tmp_path / name) <= MB + 2000


def test_log_rotation_can_be_switched_off(monkeypatch, tmp_path):
    monkeypatch.setenv("ANKERCTL_LOG_MAX_MB", "0")
    with _logging_to(tmp_path, monkeypatch):
        handlers = _file_handlers(tmp_path)
        assert handlers
        for handler in handlers:
            assert getattr(handler, "maxBytes", 0) == 0


def test_quota_never_removes_a_video_still_being_encoded(monkeypatch, tmp_path):
    """Recovery assemblies run concurrently; a prune must not unlink an output ffmpeg is writing
    (Codex on #96)."""
    svc, _items = _media(tmp_path)
    monkeypatch.setenv("TIMELAPSE_MAX_STORAGE_MB", "1")
    monkeypatch.setenv("ANKERCTL_MIN_FREE_MB", "0")
    monkeypatch.setattr(timelapse_module, "_resolve_ffmpeg_path", lambda: "/usr/bin/ffmpeg")
    capture = _in_progress_capture(svc)

    def encode(cmd, **kwargs):
        output = cmd[-1]
        with open(output, "wb") as fh:
            fh.write(b"\0" * MB)
        os.utime(output, (time.time() - 10_000, time.time() - 10_000))  # oldest media on disk
        svc._prune_to_storage_quota()  # another assembly finishing meanwhile
        svc._prune_old_videos()
        assert os.path.exists(output), "the output was removed while it was being encoded"
        return SimpleNamespace(returncode=0, stderr=b"")

    monkeypatch.setattr(timelapse_module.subprocess, "run", encode)
    video = svc._assemble_video_from(capture, "cube.gcode", 2)
    assert video and os.path.exists(os.path.join(svc._captures_dir, video))


def test_rotation_by_one_process_does_not_strand_the_other(monkeypatch, tmp_path):
    """Under gunicorn the master and its worker share the handlers across the fork; when one
    rotates, the other must follow to the new file (Codex on #96)."""
    from cli import logfmt

    monkeypatch.setenv("ANKERCTL_LOG_MAX_MB", "1")
    monkeypatch.setenv("ANKERCTL_LOG_BACKUPS", "2")
    path = str(tmp_path / "web.log")
    worker = logfmt._log_file_handler(path)
    master = logfmt._log_file_handler(path)  # its own descriptor, as after fork
    fmt = logging.Formatter("%(message)s")
    worker.setFormatter(fmt)
    master.setFormatter(fmt)

    def record(msg):
        return logging.LogRecord("web", logging.INFO, __file__, 1, msg, None, None)

    try:
        for _ in range(4 * 1100):  # the worker rotates several times
            worker.emit(record("x" * 1000))
        master.emit(record("from-the-master"))
        worker.emit(record("from-the-worker"))
    finally:
        worker.close()
        master.close()
    current = (tmp_path / "web.log").read_text()
    assert "from-the-master" in current
    assert "from-the-worker" in current
