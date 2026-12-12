#!/usr/bin/env python3
"""Check that requirements.lock agrees with requirements.txt.

The lock is re-resolved into a temporary copy of itself, so uv keeps the locked versions as
preferences: the check fails when requirements.txt and the lock disagree (a pin changed, a
package was added or removed), not merely because a newer transitive release exists.

    python scripts/lock_check.py        # what `make lock-check` and CI run
    UV=/path/to/uv python scripts/lock_check.py   # a specific uv (as `make lock UV=...` does)
"""

from __future__ import annotations

import difflib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import lock_hashes  # noqa: E402 -- scripts/ is not a package; after the path set-up above

LOCK = ROOT / "requirements.lock"
# Keep in step with LOCK_ARGS in the Makefile.
ARGS = [
    "pip", "compile", "requirements.txt", "--universal", "--python-version", "3.13",
    "--annotation-style", "line", "--generate-hashes", "--custom-compile-command", "make lock",
    "--quiet",
]  # fmt: skip


def main() -> int:
    # The same uv `make lock` uses: $UV (the Makefile passes its UV through), else uv on PATH.
    uv = shutil.which(os.environ.get("UV") or "uv")
    if uv is None:
        sys.exit("uv is not installed (pip install uv), or $UV does not name an executable")
    with tempfile.TemporaryDirectory() as tmp:
        candidate = Path(tmp) / "requirements.lock"
        shutil.copyfile(LOCK, candidate)
        # uv from PATH with fixed arguments: no untrusted input.
        result = subprocess.run([uv, *ARGS, "-o", str(candidate)], cwd=ROOT, check=False)  # noqa: S603
        if result.returncode != 0:
            return result.returncode
        # The piwheels hashes `make lock` adds after uv (scripts/lock_hashes.py).
        candidate.write_text(lock_hashes.add_hashes(candidate.read_text(), lock_hashes.fetch_piwheels))
        want, got = LOCK.read_text().splitlines(), candidate.read_text().splitlines()
    if want == got:
        print("requirements.lock is consistent with requirements.txt")
        return 0
    sys.stdout.writelines(
        f"{line}\n" for line in difflib.unified_diff(want, got, "requirements.lock", "resolved", lineterm="")
    )
    print("requirements.lock is out of date: run `make lock` and commit it")
    return 1


if __name__ == "__main__":
    sys.exit(main())
