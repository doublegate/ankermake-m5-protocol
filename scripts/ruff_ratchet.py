#!/usr/bin/env python3
"""Ruff ratchet: new code must be clean, existing findings may only go down.

The code base predates its ruff configuration, and reformatting every file at once would
conflict with work in flight on other branches. So the findings that exist today are recorded
in ruff-baseline.json, per file and rule, together with the files ruff would still reformat.

    python scripts/ruff_ratchet.py            # check (CI)
    python scripts/ruff_ratchet.py --update   # rewrite the baseline after an improvement

The check fails when a file has more findings of a rule than recorded, when a file that was
formatted stops being formatted, and when the baseline is stale (something improved: run
--update and commit it, so the improvement cannot quietly regress later).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT / "ruff-baseline.json"


def _ruff(*args: str) -> subprocess.CompletedProcess:
    # The ruff on PATH (CI pins its version), with fixed arguments: no untrusted input.
    return subprocess.run(["ruff", *args], cwd=ROOT, capture_output=True, text=True, check=False)  # noqa: S603, S607


def current() -> dict:
    lint = _ruff("check", "--output-format", "json", "--exit-zero", ".")
    if lint.returncode != 0:
        sys.exit(f"ruff check failed to run:\n{lint.stderr}")
    findings = Counter()
    for item in json.loads(lint.stdout or "[]"):
        path = Path(item["filename"]).resolve().relative_to(ROOT).as_posix()
        findings[f"{path}::{item['code'] or 'syntax'}"] += 1
    fmt = _ruff("format", "--check", ".")
    # Each file ruff would reformat is reported as "unformatted: ..." followed by " --> path:line".
    # Only Python files count: ruff also checks code blocks in Markdown.
    unformatted = sorted(
        {
            line.split("-->", 1)[1].strip().rsplit(":", 2)[0]
            for line in (fmt.stdout + fmt.stderr).splitlines()
            if line.lstrip().startswith("-->") and ".py:" in line
        }
    )
    return {"lint": dict(sorted(findings.items())), "unformatted": unformatted}


def compare(base: dict, now: dict) -> tuple[list[str], list[str]]:
    worse, better = [], []
    for key, count in now["lint"].items():
        allowed = base["lint"].get(key, 0)
        if count > allowed:
            worse.append(f"{key}: {count} finding(s), baseline allows {allowed}")
    for key, allowed in base["lint"].items():
        if now["lint"].get(key, 0) < allowed:
            better.append(f"{key}: {now['lint'].get(key, 0)} (baseline {allowed})")
    for path in sorted(set(now["unformatted"]) - set(base["unformatted"])):
        worse.append(f"{path}: not formatted (run `ruff format {path}`)")
    for path in sorted(set(base["unformatted"]) - set(now["unformatted"])):
        better.append(f"{path}: now formatted")
    return worse, better


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--update", action="store_true", help="rewrite ruff-baseline.json")
    args = parser.parse_args(argv)
    now = current()
    if args.update:
        BASELINE.write_text(json.dumps(now, indent=1, sort_keys=True) + "\n")
        print(f"baseline: {sum(now['lint'].values())} findings, {len(now['unformatted'])} unformatted files")
        return 0
    base = json.loads(BASELINE.read_text())
    worse, better = compare(base, now)
    for line in worse:
        print(f"worse:  {line}")
    for line in better:
        print(f"better: {line}")
    if worse:
        print("ruff ratchet: new findings or newly unformatted files (see above)")
        return 1
    if better:
        print("ruff ratchet: improvements found; run `python scripts/ruff_ratchet.py --update` and commit it")
        return 1
    print(f"ruff ratchet: no regressions ({sum(now['lint'].values())} recorded findings remain)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
