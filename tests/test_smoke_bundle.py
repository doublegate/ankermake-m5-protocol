"""scripts/smoke_bundle.py: the release smoke test starts the web server, not just --help (OPS-23)."""

import importlib.util
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("smoke_bundle", ROOT / "scripts" / "smoke_bundle.py")
smoke_bundle = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(smoke_bundle)

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX wrapper scripts")


def _wrapper(tmp_path, body):
    path = tmp_path / "ankerctl"
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)
    return str(path)


def test_isolated_env_keeps_the_runner_config_out(tmp_path, monkeypatch):
    monkeypatch.setenv("ANKERCTL_API_KEY", "k" * 20)
    monkeypatch.setenv("FLASK_HOST", "0.0.0.0")
    env = smoke_bundle.isolated_env(tmp_path, 1234)
    assert "ANKERCTL_API_KEY" not in env
    assert env["FLASK_HOST"] == "127.0.0.1" and env["FLASK_PORT"] == "1234"
    assert env["HOME"] == str(tmp_path) and env["XDG_CONFIG_HOME"].startswith(str(tmp_path))


def test_a_bundle_whose_server_dies_fails(tmp_path):
    # What a bundle without Flask does: `webserver run` exits with an ImportError.
    exe = _wrapper(tmp_path, "echo 'ModuleNotFoundError: No module named flask' >&2; exit 1")
    assert smoke_bundle.smoke(exe, timeout=10) == ["web server exited with 1 before answering"]


def test_a_bundle_that_never_listens_fails(tmp_path):
    exe = _wrapper(tmp_path, "exec sleep 30")
    problems = smoke_bundle.smoke(exe, timeout=2)
    assert len(problems) == 1 and "no answer" in problems[0]


def test_the_source_tree_passes(tmp_path):
    exe = _wrapper(tmp_path, f'exec "{sys.executable}" "{ROOT / "ankerctl.py"}" "$@"')
    assert smoke_bundle.smoke(exe, timeout=60) == []
