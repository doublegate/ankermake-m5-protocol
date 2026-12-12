"""scripts/source_archives.py: source releases hold tracked files only, never compiled binaries (OPS-23)."""

import importlib.util
import shutil
import subprocess
import tarfile
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("source_archives", ROOT / "scripts" / "source_archives.py")
source_archives = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(source_archives)

# The armv7 job runs the suite in python:3.13-slim-trixie, which has no git; the release workflow,
# where the archives are built, has it.
NEEDS_GIT = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


@pytest.mark.parametrize(
    ("name", "head"),
    [
        ("ankernet_probe.obj", b"\x64\x86\x0c\x00"),  # the object the audit found
        ("probe.bin", b"\x64\x86\x0c\x00"),  # same, renamed
        ("tool.exe", b"MZ\x90\x00"),
        ("lib.bin", b"\x7fELF\x02\x01"),
        ("mac", b"\xcf\xfa\xed\xfe"),
        ("x.so", b"anything"),
    ],
)
def test_compiled_binaries_are_recognised(name, head):
    assert source_archives.binary_kind(name, head)


@pytest.mark.parametrize(
    ("name", "head"),
    [
        ("ankerctl.py", b"#!/usr/bin/env python3"),
        ("static/img/logo.png", b"\x89PNG\r\n\x1a\n"),
        ("ssl/ca.crt", b"-----BEGIN"),
        ("static/vendor/font.woff2", b"wOF2\x00\x01"),
        ("empty.txt", b""),
    ],
)
def test_sources_and_assets_pass(name, head):
    assert source_archives.binary_kind(name, head) is None


@pytest.fixture
def repo(tmp_path):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)  # noqa: S607 -- git from PATH

    git("init", "-q")
    (tmp_path / "keep.py").write_text("print('x')\n")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "data.txt").write_text("data\n")
    git("add", ".")
    (tmp_path / "untracked.obj").write_bytes(b"\x64\x86junk")  # never archived: not tracked
    (tmp_path / ".env").write_text("SECRET=1\n")
    return tmp_path


@NEEDS_GIT
def test_archives_hold_exactly_the_tracked_files(repo, tmp_path_factory):
    names = source_archives.tracked_files(repo)
    assert names == ["keep.py", "sub/data.txt"]
    assert source_archives.check(repo, names) == []
    out = tmp_path_factory.mktemp("out")
    zip_path, tar_path = source_archives.write_archives(repo, names, "ankerctl-vX", out)
    with zipfile.ZipFile(zip_path) as zf:
        assert sorted(zf.namelist()) == names
    with tarfile.open(tar_path) as tf:
        assert sorted(tf.getnames()) == names
        assert {m.uid for m in tf.getmembers()} == {0}


@NEEDS_GIT
def test_a_tracked_binary_fails_the_check(repo):
    (repo / "probe.obj").write_bytes(b"\x64\x86junk")
    subprocess.run(["git", "add", "probe.obj"], cwd=repo, check=True)  # noqa: S607 -- git from PATH
    names = source_archives.tracked_files(repo)
    assert source_archives.check(repo, names) == ["probe.obj: compiled binary (.obj)"]


@NEEDS_GIT
def test_this_repository_has_no_tracked_binaries():
    names = source_archives.tracked_files()
    assert "ankerctl.py" in names
    assert source_archives.check(ROOT, names) == []
