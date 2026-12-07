"""The ruff ratchet (scripts/ruff_ratchet.py) fails on regressions and on a stale baseline."""

import importlib.util
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "ruff_ratchet.py"
SPEC = importlib.util.spec_from_file_location("ruff_ratchet", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
ratchet = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = ratchet
SPEC.loader.exec_module(ratchet)

BASE = {"lint": {"a.py::F401": 2, "b.py::E501": 1}, "unformatted": ["a.py"]}


def test_identical_state_is_clean():
    assert ratchet.compare(BASE, BASE) == ([], [])


def test_more_findings_or_a_new_rule_is_worse():
    now = {"lint": {"a.py::F401": 3, "b.py::E501": 1, "c.py::S307": 1}, "unformatted": ["a.py"]}
    worse, _ = ratchet.compare(BASE, now)
    assert any("a.py::F401" in w for w in worse)
    assert any("c.py::S307" in w for w in worse)


def test_a_newly_unformatted_file_is_worse():
    now = {"lint": BASE["lint"], "unformatted": ["a.py", "new.py"]}
    worse, _ = ratchet.compare(BASE, now)
    assert worse == ["new.py: not formatted (run `ruff format new.py`)"]


def test_improvements_are_reported_so_the_baseline_is_tightened():
    now = {"lint": {"a.py::F401": 1}, "unformatted": []}
    worse, better = ratchet.compare(BASE, now)
    assert worse == []
    assert len(better) == 3  # F401 down, E501 gone, a.py formatted
