"""Helpers for the tests that check the web UI's JavaScript (static/js, ES modules).

``source()`` reads one module or, without arguments, every module; ``run_module()`` runs an ES
module script in node, which can import the page's own modules by URL: the modules only
declare things at import time (their DOM work runs in ``init()``, called by ``main.js`` on DOM
ready), so node can load them without a browser.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

JS_DIR = Path(__file__).resolve().parent.parent / "static" / "js"


def modules():
    return sorted(JS_DIR.rglob("*.js"))


def source(*names):
    """The text of the named modules (paths relative to static/js), or of all modules."""
    paths = [JS_DIR / name for name in names] if names else modules()
    return "\n".join(path.read_text(encoding="utf-8") for path in paths)


def module_url(name):
    return (JS_DIR / name).as_uri()


def run_module(script):
    """Run ``script`` as an ES module in node; skip when node is not installed."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    return subprocess.run(
        [node, "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    ).stdout
