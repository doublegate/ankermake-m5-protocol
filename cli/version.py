"""ankerctl's release version.

Kept here as well as in pyproject.toml because the Docker image and the native bundles do not
ship pyproject.toml; tests/test_version_footer.py fails if the two disagree, so a release bump
updates both.
"""

import re

__version__ = "1.15.0rc1"

_PRE = {"a": "alpha", "b": "beta", "rc": "rc"}


def display_version(version: str = __version__) -> str:
    """Return the version as the release tag spells it: "1.15.0rc1" -> "v1.15.0-rc.1"."""
    m = re.fullmatch(r"(\d+(?:\.\d+)*)(a|b|rc)(\d+)", version)
    if m:
        return f"v{m.group(1)}-{_PRE[m.group(2)]}.{m.group(3)}"
    return f"v{version}"
