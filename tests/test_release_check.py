"""scripts/release_check.py: a release tag must name the tree's version and sit on the right branch (OPS-13)."""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("release_check", ROOT / "scripts" / "release_check.py")
release_check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(release_check)


@pytest.mark.parametrize(
    ("tag", "version"),
    [("v1.17.0", "1.17.0"), ("v1.17.0-rc.1", "1.17.0rc1"), ("v2.0.0-beta.2", "2.0.0b2")],
)
def test_tag_matching_the_project_version_passes(tag, version):
    assert release_check.version_problem(tag, version) is None


@pytest.mark.parametrize(
    ("tag", "version"),
    [
        ("v1.17.1", "1.17.0"),  # forgot the version bump
        ("v1.17.0", "1.17.0rc1"),  # final tag on the release candidate's tree
        ("v1.17.0-rc.1", "1.17.0"),
        ("1.17.0", "1.17.0"),  # no v
        ("v1.17", "1.17.0"),
        ("v1.17.0-test", "1.17.0"),
    ],
)
def test_tag_not_matching_the_project_version_is_refused(tag, version):
    assert release_check.version_problem(tag, version)


def test_final_release_must_be_on_the_default_branch():
    assert release_check.branch_problem("v1.17.0", ["origin/main", "origin/dev/v1.17"], "main") is None
    problem = release_check.branch_problem("v1.17.0", ["origin/dev/v1.17"], "main")
    assert problem and "main" in problem and "dev/v1.17" in problem


def test_prerelease_may_come_from_an_integration_branch():
    assert release_check.branch_problem("v1.17.0-rc.1", ["origin/dev/v1.17"], "main") is None
    assert release_check.branch_problem("v1.17.0-rc.1", ["origin/main"], "main") is None


def test_feature_branches_and_other_remotes_never_count():
    assert release_check.branch_problem("v1.17.0-rc.1", ["origin/feat/x"], "main")
    # A branch named main on another remote (an upstream fetch) is not this repository's main.
    assert release_check.branch_problem("v1.17.0", ["django/main", "upstream/dev/v9"], "main")
    assert "no remote branch" in release_check.branch_problem("v1.17.0", [], "main")


def test_main_reports_every_problem(monkeypatch, capsys):
    monkeypatch.setattr(release_check, "_containing_branches", lambda: ["origin/feat/x"])
    assert release_check.main(["--tag", "v0.0.1", "--default-branch", "main"]) == 1
    out = capsys.readouterr().out
    assert out.count("::error::") == 2


def test_main_accepts_the_current_version_on_the_default_branch(monkeypatch, capsys):
    import tomllib

    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    tag = release_check.display_version(version)
    monkeypatch.setattr(release_check, "_containing_branches", lambda: ["origin/main"])
    assert release_check.main(["--tag", tag, "--default-branch", "main"]) == 0
    assert "allowed branch" in capsys.readouterr().out
