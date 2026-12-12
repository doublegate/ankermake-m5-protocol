#!/usr/bin/env python3
"""Add the piwheels wheels' hashes to requirements.lock (SEC-15 residual, T-07.3-05).

``uv pip compile --generate-hashes`` records the hashes of every file PyPI has for each locked
version. The reference Raspberry Pi (32-bit Raspberry Pi OS, armv7) installs from piwheels
first, and piwheels serves its own builds, even of pure-Python packages, so their hashes differ
from PyPI's: ``pip install --require-hashes`` would refuse them. This adds, for each locked
version, the sha256 of the piwheels wheels an armv7 CPython 3.13 can install
(``cp313-cp313-linux_armv7l``, ``abi3-linux_armv7l``, ``none-any``), read from piwheels' simple
index. `make lock` runs it after uv; `make lock-check` runs both and compares.

    python scripts/lock_hashes.py requirements.lock
"""

from __future__ import annotations

import argparse
import re
import sys
import urllib.request
from collections.abc import Callable
from pathlib import Path

PIWHEELS = "https://www.piwheels.org/simple"
_REQ = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)")
_HREF = re.compile(r'href="[^"]*/([^/"#]+)#sha256=([0-9a-f]{64})"')


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def armv7_cp313_wheel(filename: str) -> bool:
    """True for a wheel pip on armv7l CPython 3.13 (glibc) may pick."""
    if not filename.endswith(".whl"):
        return False
    parts = filename[:-4].split("-")
    if len(parts) < 5:
        return False
    pythons, abi, platform = parts[-3], parts[-2], parts[-1]
    if platform == "any":
        return abi == "none" and any(p in ("py3", "py2.py3") or p == "py313" for p in pythons.split("."))
    if platform != "linux_armv7l":
        return False
    if abi == "abi3":
        return any(re.fullmatch(r"cp3(\d+)", p) and int(p[3:]) <= 13 for p in pythons.split("."))
    return pythons == "cp313" and abi == "cp313"


def index_hashes(html: str, name: str, version: str) -> list[str]:
    """sha256 of the armv7/cp313 wheels of ``name==version`` in a simple-index page."""
    found = set()
    for filename, digest in _HREF.findall(html):
        # A wheel's name is {distribution}-{version}(-{build})?-{python}-{abi}-{platform}.whl,
        # and the distribution part never contains a hyphen.
        dist, _, rest = filename.partition("-")
        if normalize(dist) == normalize(name) and rest.split("-", 1)[0] == version and armv7_cp313_wheel(filename):
            found.add(digest)
    return sorted(found)


def add_hashes(lock_text: str, fetch: Callable[[str], str]) -> str:
    """The lock with the piwheels hashes added to each requirement's hash list (sorted)."""
    lines = lock_text.splitlines()
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        match = _REQ.match(line)
        if not match:
            out.append(line)
            i += 1
            continue
        name, version = match.groups()
        j = i + 1
        hashes = []
        while j < len(lines) and lines[j].strip().startswith("--hash=sha256:"):
            hashes.append(lines[j].strip().removeprefix("--hash=sha256:").rstrip(" \\"))
            j += 1
        windows_only = "sys_platform == 'win32'" in line
        if hashes and not windows_only:
            hashes = sorted(set(hashes) | set(index_hashes(fetch(normalize(name)), name, version)))
        out.append(line if line.endswith("\\") or not hashes else f"{line} \\")
        out.extend(f"    --hash=sha256:{h}" + (" \\" if k < len(hashes) - 1 else "") for k, h in enumerate(hashes))
        i = j
    return "\n".join(out) + "\n"


def fetch_piwheels(project: str) -> str:
    url = f"{PIWHEELS}/{project}/"
    with urllib.request.urlopen(url, timeout=60) as resp:  # noqa: S310 -- fixed https index URL
        return resp.read().decode("utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("lock", type=Path, help="the lock file to update in place")
    args = parser.parse_args(argv)
    before = args.lock.read_text(encoding="utf-8")
    after = add_hashes(before, fetch_piwheels)
    args.lock.write_text(after, encoding="utf-8")
    added = after.count("--hash=") - before.count("--hash=")
    print(f"{args.lock}: {added} piwheels hashes added")
    return 0


if __name__ == "__main__":
    sys.exit(main())
