"""The version manifests agree (ARCH-09).

pyproject.toml, cli/version.py (tests/test_version_footer.py), the Home Assistant add-on manifest
and CHANGELOG.md each carry the release version. The audit found them drifted apart
(pyproject 1.11.0, add-on 1.11.1, CHANGELOG headings out of order); `make check` (CI) runs this.
"""

import re
import tomllib
from pathlib import Path

from cli.version import display_version

ROOT = Path(__file__).resolve().parent.parent
_SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-(alpha|beta|rc)\.(\d+))?$")
_PRE_RANK = {"alpha": 0, "beta": 1, "rc": 2, None: 3}


def _key(version):
    """Sort key of a SemVer release (a pre-release sorts before its final)."""
    match = _SEMVER.match(version)
    assert match, f"not a release version: {version!r}"
    major, minor, patch, pre, number = match.groups()
    return int(major), int(minor), int(patch), _PRE_RANK[pre], int(number or 0)


def _project_version():
    """pyproject.toml's version as the release tag spells it (1.16.0rc1 -> 1.16.0-rc.1)."""
    pep440 = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    return display_version(pep440).removeprefix("v")


def _changelog_versions():
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    return re.findall(r"^## \[(\d[^\]]*)\]", text, re.M)


def _addon_version():
    text = (ROOT / "hassio-addon" / "config.yaml").read_text(encoding="utf-8")
    match = re.search(r'^version:\s*"?([^"\s]+)"?\s*$', text, re.M)
    assert match, "hassio-addon/config.yaml has no version"
    return match.group(1)


def test_changelog_latest_release_is_the_project_version():
    assert _changelog_versions()[0] == _project_version()


def test_changelog_releases_are_newest_first():
    keys = [_key(v) for v in _changelog_versions()]
    out_of_order = [
        f"{_changelog_versions()[i]} above {_changelog_versions()[i + 1]}"
        for i in range(len(keys) - 1)
        if keys[i] < keys[i + 1]
    ]
    assert out_of_order == []


def test_addon_manifest_is_the_project_version():
    """The release commit bumps hassio-addon/config.yaml with pyproject.toml (pre-releases too,
    as for 1.14.0-rc.1 and 1.15.0-rc.1); build-and-publish.yml re-writes it only for final tags."""
    assert _addon_version() == _project_version()
