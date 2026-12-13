"""Payload builders and path rules of the OctoPrint-compatible layer (ADR 0013).

The routes are in `web/routes/octoprint.py`; this module builds what they answer, as OctoPrint
2.0.3 answers clients that send no ``X-OctoPrint-Api-Version`` header (the pre-2.0 shapes).
"""

import math
import os
import re
import shutil
import threading
import time
import uuid
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import cli.util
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
    "/downloads/files/local/",
)


# The webcam GET routes, where a webcam token in the URL is accepted (ADR 0014).
WEBCAM_PATHS = frozenset({"/webcam/", "/downloads/camera/current"})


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


_FLAG_NAMES = (
    "operational",
    "printing",
    "cancelling",
    "pausing",
    "resuming",
    "finishing",
    "closedOrError",
    "error",
    "paused",
    "ready",
    "sdReady",
)


def state_flags(text: str) -> dict[str, bool]:
    """OctoPrint's eleven state flags for a state text; transitions the M5 does not report stay False."""
    online = text != "Offline"
    flags = dict.fromkeys(_FLAG_NAMES, False)
    flags.update(
        operational=online,
        printing=text == "Printing",
        paused=text == "Paused",
        ready=text == "Operational",
        closedOrError=not online,
    )
    return flags


def printer_payload(
    state: Mapping[str, Any], online: bool, exclude: Iterable[str] = (), history: bool = False
) -> dict[str, Any]:
    """``GET /api/printer``. No ``sd`` key: the M5 has no SD card OctoPrint could drive."""
    text = _state_text(state, online)
    temps = state.get("temperature", {})
    temperature: dict[str, Any] = {
        tool: {"actual": temps.get(key), "target": temps.get(f"{key}_target"), "offset": 0}
        for tool, key in (("tool0", "nozzle"), ("bed", "bed"))
    }
    if history:
        temperature["history"] = []  # ankerctl keeps no temperature history for this API
    payload: dict[str, Any] = {
        "temperature": temperature,
        "state": {"text": text, "flags": state_flags(text), "error": ""},
    }
    for key in exclude:
        payload.pop(key, None)
    return payload


def job_payload(
    state: Mapping[str, Any],
    online: bool,
    file_info: Mapping[str, Any] | None = None,
    selected: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """``GET /api/job``; ``file_info`` (size, date) comes from the archive when the file is known.

    ``selected`` (an archive item) is the selected file, shown while no print runs, as OctoPrint
    shows its selection.
    """
    text = _state_text(state, online)
    current = state.get("print", {}) if text in ("Printing", "Paused") else {}
    name = current.get("last_filename")
    if not current and selected is not None:
        return _selected_job(text, selected)
    elapsed, remaining = current.get("elapsed"), current.get("remaining")
    total = elapsed + remaining if elapsed is not None and remaining is not None else None
    file_info = file_info or {}
    return {
        "job": {
            "file": {
                "name": name,
                "path": name,
                "display": name,
                "origin": "local" if name else None,
                "size": file_info.get("size"),
                "date": file_info.get("date"),
                # OctoPrint's "printing while the upload still streams" flag; never the case here.
                "upload": False if name else None,
            },
            "estimatedPrintTime": total,
            "filament": None,
            "user": None,
            "lastPrintTime": None,
        },
        "progress": {
            "completion": current.get("last_progress"),
            "filepos": None,
            "printTime": elapsed,
            "printTimeLeft": remaining,
            "printTimeLeftOrigin": "estimate" if remaining is not None else None,
        },
        "state": text,
        "error": None,
    }


def _selected_job(text: str, item: Mapping[str, Any]) -> dict[str, Any]:
    payload = job_payload({}, text != "Offline")
    payload["state"] = text
    payload["job"]["file"] = {
        "name": item["relpath"],
        "path": item["relpath"],
        "display": item.get("filename") or item["relpath"],
        "origin": "local",
        "size": item.get("size"),
        "date": epoch(item.get("started_at")),
        "upload": False,
    }
    return payload


def epoch(value: Any) -> int | None:
    """Seconds since the epoch for a stored timestamp (naive values are UTC), or None."""
    if value in (None, ""):
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return int(parsed.timestamp())


def server_payload() -> dict[str, Any]:
    return {"version": COMPAT_SERVER_VERSION, "safemode": None}


PROFILE_ID = "_default"
PROFILE_NAME = "AnkerMake M5"


def port_name(printer_index: int) -> str:
    return f"ankermake-{printer_index}"


def connection_payload(state_text: str, printer_index: int, printer_count: int) -> dict[str, Any]:
    """``GET /api/connection``: one "port" per configured printer; ankerctl owns the connection."""
    online = state_text != "Offline"
    return {
        "current": {
            "state": state_text,
            "port": port_name(printer_index) if online else None,
            "baudrate": None,
            "printerProfile": PROFILE_ID if online else None,
        },
        "options": {
            "ports": [port_name(i) for i in range(printer_count)],
            "baudrates": [],
            "printerProfiles": [{"id": PROFILE_ID, "name": PROFILE_NAME}],
            "portPreference": port_name(printer_index),
            "baudratePreference": None,
            "printerProfilePreference": PROFILE_ID,
            "autoconnect": True,
        },
    }


def printer_profile(resource: str) -> dict[str, Any]:
    """The AnkerMake M5 as OctoPrint's single printer profile (235 x 235 x 250 mm, heated bed)."""
    return {
        "id": PROFILE_ID,
        "name": PROFILE_NAME,
        "model": "AnkerMake M5",
        "color": "default",
        "current": True,
        "default": True,
        "resource": resource,
        "heatedBed": True,
        "heatedChamber": False,
        "volume": {
            "formFactor": "rectangular",
            "origin": "lowerleft",
            "width": 235.0,
            "depth": 235.0,
            "height": 250.0,
            "custom_box": False,
        },
        "axes": {
            "x": {"speed": 6000, "inverted": False},
            "y": {"speed": 6000, "inverted": False},
            "z": {"speed": 200, "inverted": False},
            "e": {"speed": 300, "inverted": False},
        },
        "extruder": {
            "count": 1,
            "offsets": [[0.0, 0.0]],
            "nozzleDiameter": 0.4,
            "sharedNozzle": False,
            "defaultExtrusionLength": 5,
        },
    }


def settings_payload(webcam: Mapping[str, Any], upnp_uuid: str) -> dict[str, Any]:
    """``GET /api/settings``: the fixed subset clients read (ADR 0013); never a key."""
    return {
        "api": {"allowCrossOrigin": False},
        "feature": {"sdSupport": False},
        "gcodeAnalysis": {"runAt": "never"},
        "plugins": {"discovery": {"upnpUuid": upnp_uuid}},
        "webcam": dict(webcam),
    }


def webcam_settings(enabled: bool, token: str | None, printer_index: int | None = None) -> dict[str, Any]:
    """The webcam block; ``printer_index`` keeps a named printer's camera in the URLs."""
    query = f"&printer_index={printer_index}" if printer_index is not None else ""
    query += f"&token={token}" if token else ""
    return {
        "webcamEnabled": bool(enabled),
        "timelapseEnabled": False,
        "streamUrl": f"/webcam/?action=stream{query}" if enabled else "",
        "snapshotUrl": f"/webcam/?action=snapshot{query}" if enabled else "",
        "flipH": False,
        "flipV": False,
        "rotate90": False,
        "streamRatio": "16:9",
    }


ALL_SCOPES = ("read", "files", "control")


def user_payload(name: str, permissions: list[str]) -> dict[str, Any]:
    return {"name": name, "permissions": permissions, "groups": []}


def upnp_uuid(config_root: Path) -> str:
    """The installation's UUID for Home Assistant's unique ID, created once and kept."""
    path = Path(config_root) / "octoprint_upnp_uuid"
    try:
        value = path.read_text(encoding="utf-8").strip()
        return str(uuid.UUID(value))
    except (OSError, ValueError):
        pass
    value = str(uuid.uuid4())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value + "\n", encoding="utf-8")
    return value


# --- files: the print archive as OctoPrint's "local" storage ----------------------------------------

_TIME_MARKER = re.compile(rb"^;TIME:(\d+)", re.MULTILINE)
_HEAD_BYTES = 64 * 1024
_estimate_cache: dict[tuple[str, int, int], int | None] = {}


def estimated_print_time(path: str) -> int | None:
    """The ``;TIME:`` estimate ankerctl writes near the top of every upload, or None."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (path, st.st_mtime_ns, st.st_size)
    if key not in _estimate_cache:
        try:
            with open(path, "rb") as fh:
                match = _TIME_MARKER.search(fh.read(_HEAD_BYTES))
        except OSError:
            match = None
        if len(_estimate_cache) > 256:
            _estimate_cache.clear()
        _estimate_cache[key] = int(match.group(1)) if match else None
    return _estimate_cache[key]


def file_entry(item: Mapping[str, Any], resource: str, download: str, estimate: int | None) -> dict[str, Any]:
    """One archived file as OctoPrint lists it. ``path`` is the stored (unique) name."""
    entry: dict[str, Any] = {
        "name": item["relpath"],
        "display": item.get("filename") or item["relpath"],
        "path": item["relpath"],
        "origin": "local",
        "type": "machinecode",
        "typePath": ["machinecode", "gcode"],
        "size": item.get("size"),
        "date": epoch(item.get("started_at")),
        "refs": {"resource": resource, "download": download},
        # Present in OctoPrint's entries; ankerctl keeps no per-file print statistics or owner.
        "user": None,
        "statistics": {"averagePrintTime": {}, "lastPrintTime": {}},
    }
    if estimate is not None:
        entry["gcodeAnalysis"] = {"estimatedPrintTime": estimate}
    return entry


def storage_space(archive_dir: str | None, quota: int, used: int) -> tuple[int | None, int | None]:
    """(free, total) bytes: the archive quota when one is set, else the file system's."""
    if quota > 0:
        return max(0, quota - used), quota
    if not archive_dir:
        return None, None
    try:
        usage = shutil.disk_usage(archive_dir)
    except OSError:
        return None, None
    return usage.free, usage.total


# --- the write side: request parsing for job and printer control (T-09.3-01) ---------------------------


class CommandError(Exception):
    """A request the layer refuses: ``status`` (400, 409, 501) and an ``{"error": ...}`` message."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def not_supported(what: str) -> CommandError:
    return CommandError(501, f"{what} is not supported by ankerctl")


def command_of(body: Any, known: Iterable[str], unsupported: Iterable[str] = ()) -> str:
    """The ``command`` of a JSON command body; 400 for anything else, 501 for a known unsupported one."""
    if not isinstance(body, dict):
        raise CommandError(400, "Expected a JSON object with a command")
    command = body.get("command")
    if isinstance(command, str) and command in unsupported:
        raise not_supported(f"The {command!r} command")
    if not isinstance(command, str) or command not in known:
        raise CommandError(400, "command is invalid")
    return command


def _number(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise CommandError(400, f"{what} must be a number")
    return float(value)


def target_temperature(value: Any, ceiling: int, what: str) -> int:
    """A target in whole degrees Celsius, clamped to 0..``ceiling`` as ankerctl's filament paths clamp."""
    return max(0, min(round(_number(value, what)), int(ceiling)))


def tool_target(body: Mapping[str, Any]) -> Any:
    """The requested ``tool0`` target of ``/api/printer/tool``; the M5 has one extruder."""
    targets = body.get("targets")
    if not isinstance(targets, dict) or not targets:
        raise CommandError(400, 'targets must be an object such as {"tool0": 200}')
    unknown = sorted(set(targets) - {"tool0"})
    if unknown:
        raise CommandError(400, f"Unknown tool(s) {unknown}: the printer has one extruder, tool0")
    return targets["tool0"]


# Homing on the M5: its native XY home moves both axes, and its Z home homes every axis.
def home_axis(axes: Any) -> str:
    """The native home command (``xy`` or ``all``) for OctoPrint's ``axes`` list."""
    if not isinstance(axes, list) or not axes or not all(isinstance(a, str) for a in axes):
        raise CommandError(400, "axes must be a non-empty list of x, y and z")
    chosen = {a.lower() for a in axes}
    if not chosen <= {"x", "y", "z"}:
        raise CommandError(400, "axes must be a non-empty list of x, y and z")
    return "all" if "z" in chosen else "xy"


# Bounds for jogs: no move longer than the build volume, speeds as the printer profile allows.
JOG_MAX_MM = 300.0
JOG_MAX_SPEED = 30000.0


def _mm(value: float) -> str:
    return (f"{value:.3f}".rstrip("0").rstrip(".")) or "0"


def jog_gcode(body: Mapping[str, Any]) -> str:
    """G-code for a jog, as ankerctl's own jog buttons send it (G91, G0, G90)."""
    moves = []
    for axis in ("x", "y", "z"):
        if axis in body:
            value = _number(body[axis], axis)
            if abs(value) > JOG_MAX_MM:
                raise CommandError(400, f"{axis} must be within ±{JOG_MAX_MM:g} mm")
            moves.append(f"{axis.upper()}{_mm(value)}")
    if not moves:
        raise CommandError(400, "A jog needs at least one of x, y and z")
    absolute = body.get("absolute", False)
    if not isinstance(absolute, bool):
        raise CommandError(400, "absolute must be true or false")
    if "speed" in body:
        speed = _number(body["speed"], "speed")
        if not 0 < speed <= JOG_MAX_SPEED:
            raise CommandError(400, f"speed must be above 0 and at most {JOG_MAX_SPEED:g} mm/min")
        feed = round(speed)
    else:
        feed = 600 if "z" in body else 3000
    move = f"G0 {' '.join(moves)} F{feed}"
    return f"G90\n{move}" if absolute else f"G91\n{move}\nG90"


def command_lines(body: Any) -> list[str]:
    """The G-code lines of ``/api/printer/command``: exactly one of ``command`` or ``commands``."""
    if not isinstance(body, dict):
        raise CommandError(400, "Expected a JSON object")
    given = [key for key in ("command", "commands", "script") if key in body]
    if not given:
        raise CommandError(400, "Need one of 'command', 'commands' or 'script'")
    if len(given) > 1:
        raise CommandError(400, f"{' and '.join(repr(k) for k in given)} are mutually exclusive")
    if given == ["script"]:
        raise not_supported("Running OctoPrint G-code scripts")
    if "command" in body:
        if not isinstance(body["command"], str):
            raise CommandError(400, "command must be a string")
        text = body["command"]
    else:
        commands = body["commands"]
        if not isinstance(commands, list) or not all(isinstance(c, str) for c in commands):
            raise CommandError(400, "commands must be a list of strings")
        text = "\n".join(commands)
    lines = cli.util.normalize_gcode_lines(text)
    if not lines:
        raise CommandError(400, "No executable G-code lines found")
    return lines


# --- files: selection and upload names (T-09.3-03) -----------------------------------------------------

# The selected file per printer index (the archive's stored name), as OctoPrint keeps its
# selection: in memory, until unselected, deleted or replaced.
_selection: dict[int, str] = {}
_selection_lock = threading.Lock()


def _index(printer_index: int | None) -> int:
    return int(printer_index or 0)


def select_file(printer_index: int | None, relpath: str) -> None:
    with _selection_lock:
        _selection[_index(printer_index)] = relpath


def selected_file(printer_index: int | None) -> str | None:
    with _selection_lock:
        return _selection.get(_index(printer_index))


def clear_selection(printer_index: int | None = None, relpath: str | None = None) -> None:
    """Unselect one printer's file, every printer's selection of ``relpath``, or (no arguments) all."""
    with _selection_lock:
        for index in list(_selection):
            if (printer_index is None or index == _index(printer_index)) and (relpath in (None, _selection[index])):
                del _selection[index]


_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def upload_name_error(value: str, what: str, allow_absolute: bool = False) -> str | None:
    """Why ``value`` is refused as an upload's ``path`` or file name, or None (OctoPrint 2.0.3's fix).

    Control characters (CR, LF, NUL, ...), a ``..`` component and, unless ``allow_absolute``, an
    absolute path (``/x``, ``\\\\server``, ``C:``) are refused.
    """
    if _CONTROL_CHARS.search(value):
        return f"{what} contains control characters"
    if ".." in re.split(r"[\\/]", value):
        return f"{what} must not contain '..'"
    if not allow_absolute and (value.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", value)):
        return f"{what} must be a relative path"
    return None


def upload_reply(
    relpath: str, display: str, resource: str, download: str, selected: bool, printed: bool
) -> dict[str, Any]:
    """OctoPrint's 201 upload reply (``files.local``, ``done``, ``effectiveSelect``, ``effectivePrint``)."""
    return {
        "files": {
            "local": {
                "name": relpath,
                "display": display,
                "origin": "local",
                "path": relpath,
                "refs": {"resource": resource, "download": download},
            }
        },
        "folder": None,
        "done": True,
        "effectiveSelect": selected,
        "effectivePrint": printed,
    }
