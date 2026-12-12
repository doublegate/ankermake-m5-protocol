"""The systemd unit and logrotate configuration in packaging/linux/ (T-07.1-01, T-07.1-03, T-07.1-04).

The unit's stop settings must fit the server's own timeouts, or systemd's SIGKILL lands in the
middle of the services' shutdown.
"""

import configparser
from pathlib import Path

from web import server as web_server
from web.lib.service import SHUTDOWN_TIMEOUT_SECONDS

PACKAGING = Path(__file__).resolve().parents[1] / "packaging" / "linux"


def _unit() -> configparser.ConfigParser:
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = str  # keys are case-sensitive in systemd
    parser.read(PACKAGING / "ankerctl.service", encoding="utf-8")
    return parser


def _seconds(value: str) -> float:
    return float(value.removesuffix("s"))


def test_unit_runs_the_production_server():
    service = _unit()["Service"]
    assert "webserver run --server gunicorn" in service["ExecStart"]
    # -q is a group option and must come before the subcommand.
    assert service["ExecStart"].index(" -q ") < service["ExecStart"].index(" webserver ")
    assert service["EnvironmentFile"] == "/etc/ankerctl.env"
    assert service["Restart"] == "on-failure"


def test_unit_stops_gracefully_within_its_timeouts():
    service = _unit()["Service"]
    assert service["KillSignal"] == "SIGTERM"
    # Only gunicorn's master gets SIGTERM; it stops its worker.
    assert service["KillMode"] == "mixed"
    stop = _seconds(service["TimeoutStopSec"])
    assert SHUTDOWN_TIMEOUT_SECONDS < web_server.GRACEFUL_TIMEOUT_SECONDS < stop


def test_unit_limits_memory_cpu_and_tasks():
    service = _unit()["Service"]
    assert service["MemoryHigh"] == "448M"
    assert service["MemoryMax"] == "640M"
    assert service["CPUQuota"] == "300%"
    assert int(service["TasksMax"]) >= 4 * web_server.DEFAULT_THREADS
    assert service["UMask"] == "0077"
    assert service["NoNewPrivileges"] == "true"


def test_logrotate_copies_and_truncates():
    text = (PACKAGING / "ankerctl.logrotate").read_text(encoding="utf-8")
    # ankerctl cannot reopen its log files, so rotation must not move them away underneath it.
    assert "copytruncate" in text
    assert "/var/log/ankerctl/*.log {" in text
    assert "su ankerctl ankerctl" in text
