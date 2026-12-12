"""Timelapse assembly on a Pi (T-05.4-03): a fast x264 preset, a thread cap that leaves cores
for ankerctl, and a timeout long enough for a long print; all three configurable."""

import subprocess
from types import SimpleNamespace

import pytest
from test_timelapse_service import FakeConfigManager

import web.service.timelapse as timelapse
from web.service.timelapse import TimelapseService


@pytest.fixture
def assemble(tmp_path, monkeypatch):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        out = cmd[-1]
        with open(out, "wb") as fh:
            fh.write(b"mp4")
        return SimpleNamespace(returncode=0, stderr=b"")

    monkeypatch.setattr(timelapse.subprocess, "run", fake_run)
    monkeypatch.setattr(timelapse, "_resolve_ffmpeg_path", lambda: "/usr/bin/ffmpeg")
    svc = TimelapseService(FakeConfigManager(tmp_path), captures_dir=tmp_path)
    svc._save_persistent = True
    frames = tmp_path / "frames"
    frames.mkdir()

    def run():
        calls.clear()
        assert svc._assemble_video_from(str(frames), "part.gcode", 480)
        return calls[-1]

    yield run
    svc.shutdown()


def _opt(cmd, name):
    return cmd[cmd.index(name) + 1]


def test_defaults_suit_a_pi(assemble, monkeypatch):
    for name in ("TIMELAPSE_FFMPEG_PRESET", "TIMELAPSE_FFMPEG_THREADS", "TIMELAPSE_ASSEMBLY_TIMEOUT_SEC"):
        monkeypatch.delenv(name, raising=False)
    cmd, kwargs = assemble()
    assert _opt(cmd, "-preset") == "veryfast"  # was x264's default, medium
    assert _opt(cmd, "-threads") == "2"  # was every core
    assert kwargs["timeout"] == 600  # was 120 s, too short for a long print on a Pi 3B


def test_the_settings_follow_the_environment(assemble, monkeypatch):
    monkeypatch.setenv("TIMELAPSE_FFMPEG_PRESET", "ultrafast")
    monkeypatch.setenv("TIMELAPSE_FFMPEG_THREADS", "0")
    monkeypatch.setenv("TIMELAPSE_ASSEMBLY_TIMEOUT_SEC", "1800")
    cmd, kwargs = assemble()
    assert _opt(cmd, "-preset") == "ultrafast"
    assert _opt(cmd, "-threads") == "0"  # 0: let x264 decide
    assert kwargs["timeout"] == 1800


@pytest.mark.parametrize("bad", ["fast -vf evil", "-x", "nonsense", ""])
def test_an_unknown_preset_falls_back(assemble, monkeypatch, bad):
    monkeypatch.setenv("TIMELAPSE_FFMPEG_PRESET", bad)
    cmd, _ = assemble()
    assert _opt(cmd, "-preset") == "veryfast"


def test_a_too_short_timeout_is_raised_to_the_minimum(assemble, monkeypatch):
    monkeypatch.setenv("TIMELAPSE_ASSEMBLY_TIMEOUT_SEC", "5")
    _, kwargs = assemble()
    assert kwargs["timeout"] == 60


def test_a_timeout_is_reported_and_cleans_up(tmp_path, monkeypatch):
    def slow(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(timelapse.subprocess, "run", slow)
    monkeypatch.setattr(timelapse, "_resolve_ffmpeg_path", lambda: "/usr/bin/ffmpeg")
    svc = TimelapseService(FakeConfigManager(tmp_path), captures_dir=tmp_path)
    svc._save_persistent = True
    try:
        assert svc._assemble_video_from(str(tmp_path), "part.gcode", 10) is None
    finally:
        svc.shutdown()
