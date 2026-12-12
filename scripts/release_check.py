#!/usr/bin/env python3
"""Refuse to publish a release tag that does not match the tree or the branch it was cut from.

The release workflow runs this before anything is built (OPS-13, ARCH-04):

- the tag spells pyproject.toml's version (``1.16.0`` -> ``v1.16.0``, ``1.17.0rc1`` ->
  ``v1.17.0-rc.1``), so an image or bundle is never published under another version's name;
- a final release (no hyphen) is on the default branch; a pre-release is on the default branch or
  on a ``dev/**`` integration branch. A tag pushed on a feature branch publishes nothing.

    python scripts/release_check.py --tag v1.17.0 --default-branch main

The branches are read from ``git branch -r --contains HEAD``, so the checkout needs the full
history (``fetch-depth: 0``).
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cli.version import display_version  # noqa: E402 -- after the path set-up above

_TAG = re.compile(r"^v\d+\.\d+\.\d+(?:-(?:alpha|beta|rc)\.\d+)?$")


def is_prerelease(tag: str) -> bool:
    """A tag with a hyphen (v1.17.0-rc.1) is a pre-release, as in the workflow's conditions."""
    return "-" in tag


def version_problem(tag: str, pep440_version: str) -> str | None:
    """Why the tag does not name pyproject.toml's version, or None when it does."""
    if not _TAG.match(tag):
        return f"tag {tag!r} is not a release tag (vX.Y.Z or vX.Y.Z-rc.N)"
    expected = display_version(pep440_version)
    if tag != expected:
        return f"tag {tag} does not match pyproject.toml version {pep440_version} (expected {expected})"
    return None


def branch_problem(tag: str, branches: list[str], default_branch: str, remote: str = "origin") -> str | None:
    """Why the tagged commit is on the wrong branch, or None when it is on an allowed one.

    ``branches`` are remote-tracking names as git prints them (``origin/main``).
    """
    names = {b.removeprefix(f"{remote}/") for b in branches if b.startswith(f"{remote}/")}
    if default_branch in names:
        return None
    if is_prerelease(tag) and any(n.startswith("dev/") for n in names):
        return None
    allowed = default_branch if not is_prerelease(tag) else f"{default_branch} or dev/**"
    found = ", ".join(sorted(names)) or "no remote branch"
    return f"{tag} must be tagged on a commit of {allowed}; it is on {found}"


def _containing_branches() -> list[str]:
    out = subprocess.run(
        ["git", "branch", "-r", "--contains", "HEAD", "--format=%(refname:short)"],  # noqa: S607
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [line.strip() for line in out.splitlines() if line.strip()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tag", required=True, help="the pushed tag, e.g. v1.17.0")
    parser.add_argument("--default-branch", required=True, help="the repository's default branch")
    args = parser.parse_args(argv)

    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    problems = [
        p
        for p in (
            version_problem(args.tag, version),
            branch_problem(args.tag, _containing_branches(), args.default_branch),
        )
        if p
    ]
    for problem in problems:
        print(f"::error::{problem}")
    if problems:
        return 1
    kind = "pre-release" if is_prerelease(args.tag) else "release"
    print(f"{args.tag}: {kind} of version {version}, on an allowed branch")
    return 0


if __name__ == "__main__":
    sys.exit(main())
