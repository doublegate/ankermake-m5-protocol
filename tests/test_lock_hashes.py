"""requirements.lock is hash-pinned for PyPI and for the Pi's piwheels wheels (SEC-15, T-07.3-05)."""

import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("lock_hashes", ROOT / "scripts" / "lock_hashes.py")
lock_hashes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lock_hashes)

A, B, C, D = ("a" * 64, "b" * 64, "c" * 64, "d" * 64)


@pytest.mark.parametrize(
    ("filename", "ok"),
    [
        ("markupsafe-3.0.4-cp313-cp313-linux_armv7l.whl", True),
        ("pycryptodomex-3.24.2-cp37-abi3-linux_armv7l.whl", True),
        ("flask-3.1.3-py3-none-any.whl", True),
        ("six-1.17.0-py2.py3-none-any.whl", True),
        ("markupsafe-3.0.4-cp313-cp313-linux_armv6l.whl", False),  # armv6 (Pi Zero/1)
        ("markupsafe-3.0.4-cp311-cp311-linux_armv7l.whl", False),  # another Python
        ("x-1.0-cp314-abi3-linux_armv7l.whl", False),  # abi3 newer than 3.13
        ("x-1.0.tar.gz", False),
        ("x-1.0-cp313-cp313-manylinux_2_17_aarch64.whl", False),
    ],
)
def test_armv7_cp313_wheel(filename, ok):
    assert lock_hashes.armv7_cp313_wheel(filename) is ok


def test_index_hashes_picks_the_locked_version_and_platform():
    html = (
        f'<a href="/simple/markupsafe/markupsafe-3.0.4-cp313-cp313-linux_armv7l.whl#sha256={A}">x</a>'
        f'<a href="/simple/markupsafe/markupsafe-3.0.4-cp313-cp313-linux_armv6l.whl#sha256={B}">x</a>'
        f'<a href="/simple/markupsafe/markupsafe-3.0.3-cp313-cp313-linux_armv7l.whl#sha256={C}">x</a>'
        f'<a href="/simple/markupsafe/MarkupSafe-3.0.4-cp313-cp313-linux_armv7l.whl#sha256={D}">x</a>'
    )
    assert lock_hashes.index_hashes(html, "markupsafe", "3.0.4") == [A, D]
    assert lock_hashes.index_hashes(html, "MarkupSafe", "3.0.4") == [A, D]


def test_add_hashes_merges_sorted_and_keeps_layout():
    lock = (
        "# header\n"
        "flask==3.1.3 \\\n"
        f"    --hash=sha256:{D} \\\n"
        f"    --hash=sha256:{B}\n"
        "    # via -r requirements.txt\n"
        "colorama==0.4.6 ; sys_platform == 'win32' \\\n"
        f"    --hash=sha256:{C}\n"
        "    # via tqdm\n"
    )
    pages = {"flask": f'<a href="/simple/flask/flask-3.1.3-py3-none-any.whl#sha256={A}">', "colorama": "unused"}
    fetched = []

    def fetch(project):
        fetched.append(project)
        return pages[project]

    out = lock_hashes.add_hashes(lock, fetch)
    assert out == (
        "# header\n"
        "flask==3.1.3 \\\n"
        f"    --hash=sha256:{A} \\\n"
        f"    --hash=sha256:{B} \\\n"
        f"    --hash=sha256:{D}\n"
        "    # via -r requirements.txt\n"
        "colorama==0.4.6 ; sys_platform == 'win32' \\\n"
        f"    --hash=sha256:{C}\n"
        "    # via tqdm\n"
    )
    assert fetched == ["flask"]  # a Windows-only requirement never reaches the Pi
    assert lock_hashes.add_hashes(out, fetch) == out  # idempotent


def test_the_lock_is_fully_hash_pinned():
    """Every requirement in requirements.lock has hashes, so `pip --require-hashes` accepts it."""
    text = (ROOT / "requirements.lock").read_text()
    reqs = re.findall(r"^[A-Za-z0-9][^\s]*==", text, re.M)
    assert reqs
    blocks = re.split(r"^(?=[A-Za-z0-9])", text, flags=re.M)[1:]
    unhashed = [b.split()[0] for b in blocks if "--hash=sha256:" not in b]
    assert unhashed == []


def test_installs_require_hashes():
    """CI, the release workflow and the Docker build install the lock in hash-checking mode."""
    for name in (
        ".github/workflows/ci.yml",
        ".github/workflows/build-and-publish.yml",
        ".github/workflows/armv7.yml",
        "Dockerfile",
    ):
        text = re.sub(r"\\\n\s*", " ", (ROOT / name).read_text())  # join continued lines
        installs = [line for line in text.splitlines() if "-r requirements.lock" in line]
        assert installs, name
        assert all("--require-hashes" in line for line in installs), (name, installs)
