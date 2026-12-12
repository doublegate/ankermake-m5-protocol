"""Build artifacts and scratch files stay out of git (ARCH-08, QUAL-15).

Release source archives are built from the checkout (build-and-publish.yml), so anything
tracked ships to every user. Compiled Windows outputs and the camera/timelapse scratch
directory are rebuilt or recreated locally and are ignored by .gitignore.
"""

import shutil
import subprocess
from pathlib import Path, PurePosixPath

import pytest

ROOT = Path(__file__).resolve().parent.parent

BUILD_OUTPUT_SUFFIXES = {".obj", ".exe", ".exp", ".lib", ".pdb", ".ilk", ".pyc", ".o", ".so", ".dll"}
SCRATCH_DIRS = {".tmp", "tmp", "dist", "build", "htmlcov", "__pycache__"}


def _tracked_files():
    if shutil.which("git") is None or not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    result = subprocess.run(
        ["git", "ls-files", "-z"],  # noqa: S607 -- git from PATH, like the rest of the tooling
        cwd=ROOT,
        capture_output=True,
        check=True,
    )
    return [PurePosixPath(name) for name in result.stdout.decode().split("\0") if name]


def test_no_build_outputs_are_tracked():
    offenders = [str(p) for p in _tracked_files() if p.suffix.lower() in BUILD_OUTPUT_SUFFIXES]
    assert offenders == []


def test_no_scratch_directories_are_tracked():
    offenders = [str(p) for p in _tracked_files() if SCRATCH_DIRS.intersection(p.parts[:-1])]
    assert offenders == []


def test_build_outputs_are_ignored():
    """`git check-ignore` agrees: a rebuilt probe never shows up as an untracked file."""
    _tracked_files()  # skips outside a git checkout
    paths = ["ankernet_probe.obj", "examples/ankernet_probe.exe", "examples/ankernet_probe.lib", ".tmp/x.jpg"]
    result = subprocess.run(
        ["git", "check-ignore", "--no-index", *paths],  # noqa: S607 -- git from PATH
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert sorted(result.stdout.split()) == sorted(paths)
