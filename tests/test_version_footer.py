"""The web footer shows ankerctl's release version, kept in step with pyproject.toml."""

import re
import tomllib
from pathlib import Path

import pytest

from cli import version

ROOT = Path(__file__).resolve().parent.parent


def test_version_matches_pyproject():
    # The Docker image and the native bundles do not ship pyproject.toml, so the version lives
    # in cli/version.py too; a release bump that misses one of them fails here.
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert version.__version__ == project["version"]


@pytest.mark.parametrize(
    ("pep440", "shown"),
    [
        ("1.15.0", "v1.15.0"),
        ("1.15.0rc1", "v1.15.0-rc.1"),
        ("1.16.0rc12", "v1.16.0-rc.12"),
        ("2.0.0a2", "v2.0.0-alpha.2"),
        ("2.0.0b3", "v2.0.0-beta.3"),
        ("1.14.0.dev0", "v1.14.0.dev0"),
    ],
)
def test_display_version_matches_release_tags(pep440, shown):
    assert version.display_version(pep440) == shown


def test_footer_shows_version_copyright_and_repo_link():
    from flask import render_template_string

    from web import app

    with app.test_request_context("/"):
        html = render_template_string('{% import "macro.html" as macro %}{% include "footer.html" %}')
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))
    shown = version.display_version()
    assert f"ankerctl {shown} — Copyright ©2026 — DoubleGate" in text.replace("&copy;", "©")
    link = re.search(r'<a[^>]*href="([^"]+)"[^>]*>\s*ankerctl\s*</a>', html)
    assert link and link.group(1) == "https://github.com/doublegate/ankermake-m5-protocol"
    assert "Thanks to the original Ankermgmt team for the foundation of this project." in text
