"""Payload builders and path rules of the OctoPrint-compatible layer (ADR 0013).

The routes are in `web/routes/octoprint.py`; this module builds what they answer, as OctoPrint
2.0.3 answers clients that send no ``X-OctoPrint-Api-Version`` header (the pre-2.0 shapes).
"""

import time
from collections.abc import Mapping
from typing import Any

import cli.version

# The shapes served are OctoPrint's pre-2.0 ones, so the banner names the last 1.x release.
# OrcaSlicer and PrusaSlicer require ``api`` (a string) and a ``text`` starting with "OctoPrint".
COMPAT_API_VERSION = "0.1"
COMPAT_SERVER_VERSION = "1.11.8"

# OctoPrint's own paths. Native ankerctl routes share prefixes with them (/api/printer/*,
# /api/files/printer, /api/settings/*), so subpaths are listed one by one rather than by prefix.
_COMPAT_PATHS = frozenset(
    {
        "/api/version",
        "/api/server",
        "/api/connection",
        "/api/printer",
        "/api/printer/tool",
        "/api/printer/bed",
        "/api/printer/chamber",
        "/api/printer/printhead",
        "/api/printer/command",
        "/api/printer/sd",
        "/api/job",
        "/api/files",
        "/api/settings",
        "/api/printerprofiles",
        "/api/currentuser",
        "/api/login",
        "/api/logout",
        "/api/system/commands",
        "/webcam/",
        "/downloads/camera/current",
    }
)
_COMPAT_PREFIXES = (
    "/api/files/local/",
    "/api/files/sdcard",
    "/api/system/commands/",
    "/api/printerprofiles/",
    "/plugin/appkeys/",
    "/sockjs/",
)


def is_compat_path(path: str) -> bool:
    """True for a path of the OctoPrint-compatible layer, whether or not a route serves it."""
    return path in _COMPAT_PATHS or path == "/api/files/local" or path.startswith(_COMPAT_PREFIXES)


def required_scope(method: str, path: str) -> str:
    """The application-key scope a request needs (ADR 0014); views check finer rules themselves.

    Every read needs ``read``; an upload or file operation ``files`` (the upload view also asks
    for ``control`` when it would start a print); passive login and logout ``read``; any other
    write ``control``.
    """
    if method in ("GET", "HEAD", "OPTIONS") or path in ("/api/login", "/api/logout"):
        return "read"
    if path == "/api/files/local" or path.startswith("/api/files/local/"):
        return "files"
    return "control"


def version_payload() -> dict[str, str]:
    return {
        "api": COMPAT_API_VERSION,
        "server": COMPAT_SERVER_VERSION,
        "text": f"OctoPrint {COMPAT_SERVER_VERSION} (ankerctl {cli.version.__version__})",
    }


# The printer answers status queries every few seconds; silence this long means it is gone.
ONLINE_TIMEOUT_SEC = 60.0


def _state_text(state, online):
    if not online:
        return "Offline"
    current = state.get("print", {})
    if current.get("print_state") == "paused":
        return "Paused"
    # Preparing counts as busy so that a dashboard does not dispatch another job.
    if current.get("print_state") in ("preparing", "pre_print", "printing") or current.get("preparing"):
        return "Printing"
    return "Operational"


def is_online(last_message_time: float) -> bool:
    return bool(last_message_time) and time.time() - last_message_time < ONLINE_TIMEOUT_SEC


def printer_payload(state: Mapping[str, Any], online: bool) -> dict[str, Any]:
    text = _state_text(state, online)
    temps = state.get("temperature", {})
    idle = text == "Operational"
    return {
        "temperature": {
            tool: {"actual": temps.get(key), "target": temps.get(f"{key}_target"), "offset": 0}
            for tool, key in (("tool0", "nozzle"), ("bed", "bed"))
        },
        "sd": {"ready": False},
        "state": {
            "text": text,
            "flags": {
                "operational": online,
                "printing": text == "Printing",
                "paused": text == "Paused",
                "pausing": False,
                "cancelling": False,
                "sdReady": False,
                "error": False,
                "ready": idle,
                "closedOrError": not online,
            },
        },
    }


def job_payload(state: Mapping[str, Any], online: bool) -> dict[str, Any]:
    text = _state_text(state, online)
    current = state.get("print", {}) if text in ("Printing", "Paused") else {}
    name = current.get("last_filename")
    elapsed, remaining = current.get("elapsed"), current.get("remaining")
    total = elapsed + remaining if elapsed is not None and remaining is not None else None
    return {
        "job": {
            "file": {"name": name, "path": name, "origin": "local", "size": None, "date": None},
            "estimatedPrintTime": total,
            "filament": None,
        },
        "progress": {
            "completion": current.get("last_progress"),
            "filepos": None,
            "printTime": elapsed,
            "printTimeLeft": remaining,
        },
        "state": text,
    }
