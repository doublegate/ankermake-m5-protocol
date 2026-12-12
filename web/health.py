"""Readiness details and Prometheus metrics (T-07.2-02, FEAT-11).

``GET /api/health`` stays the public liveness probe. ``GET /api/health/details`` (JSON) and
``GET /metrics`` (Prometheus text format 0.0.4) report what monitoring needs without
``ANKERCTL_DEV_MODE``: service states, per-printer link age, print progress and temperatures,
free disk space, memory and uptime. Both require the API key like any other non-public read
(web/auth.py). They name printers by index and disks by role, never by serial, address, path
or file name, and carry no print or account details.
"""

import logging
import os
import shutil
import sys
import threading
import time
from typing import Any

import cli.broker
import cli.version
import web.octoprint
from cli.env import env_path
from web import runtime

log = logging.getLogger(__name__)

_STARTED = time.monotonic()

_TEMPERATURES = ("nozzle", "nozzle_target", "bed", "bed_target")


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return value


def _rss_bytes() -> int | None:
    """Resident memory of this process: VmRSS on Linux, else the peak (ru_maxrss)."""
    try:
        with open("/proc/self/status", encoding="ascii", errors="replace") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    try:
        import resource  # not on Windows
    except ImportError:
        return None
    try:
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    except (OSError, ValueError):
        return None
    return peak if sys.platform == "darwin" else peak * 1024  # bytes on macOS, KiB elsewhere


def _disk(path: object) -> dict[str, int] | None:
    if not path:
        return None
    try:
        usage = shutil.disk_usage(os.fspath(path))  # type: ignore[call-overload]  # str or PathLike
    except (OSError, TypeError):
        return None
    return {"free_bytes": usage.free, "total_bytes": usage.total}


def _captures_dirs(svcs: dict[str, Any], config_root: object) -> list[str]:
    """The timelapse output folders in use: each printer's (a saved per-printer output folder
    wins over TIMELAPSE_CAPTURES_DIR), else the environment or default folder."""
    dirs = []
    for name, svc in svcs.items():
        if name == runtime.LEGACY_MQTT_SERVICE_NAME or name.startswith(runtime.MQTT_SERVICE_PREFIX):
            path = getattr(getattr(svc, "timelapse", None), "captures_dir", None)
            if isinstance(path, str) and path not in dirs:
                dirs.append(path)
    if not dirs:
        default = env_path("TIMELAPSE_CAPTURES_DIR") or (
            os.path.join(os.fspath(config_root), "captures") if config_root else None  # type: ignore[call-overload]  # str or PathLike
        )
        if default:
            dirs.append(default)
    return dirs


def _volumes(svcs: dict[str, Any]) -> dict[str, dict[str, int]]:
    """Free and total bytes of the filesystems ankerctl writes to, keyed by role. With several
    timelapse folders, ``captures`` is the one with the least free space (it fills first)."""
    manager = runtime.app.config.get("config")
    config_root = getattr(manager, "config_root", None)
    volumes = {}
    config_usage = _disk(config_root) if config_root and os.path.isdir(config_root) else None
    if config_usage:
        volumes["config"] = config_usage
    measured = [_disk(path) for path in _captures_dirs(svcs, config_root) if os.path.isdir(path)]
    captures = [usage for usage in measured if usage]
    if captures:
        volumes["captures"] = min(captures, key=lambda usage: usage["free_bytes"])
    return volumes


def _printer_index(service_name: str) -> str:
    _, _, index = service_name.partition(":")
    return index if index.isdigit() else "0"


def _printer(mqtt: Any, now: float) -> dict[str, Any]:
    state_obj = getattr(mqtt, "state", None)
    info: dict[str, Any] = {"mqtt": getattr(state_obj, "name", None)}
    last = _number(getattr(mqtt, "last_message_time", None))
    info["last_message_age_sec"] = round(max(0.0, now - last), 1) if last else None
    # The printer is talking to the broker ankerctl uses when its messages are recent (the
    # same rule as the OctoPrint-compatible API's "operational").
    info["online"] = last is not None and last > 0 and now - last < web.octoprint.ONLINE_TIMEOUT_SEC
    try:
        state = mqtt.get_state()
    except Exception as err:  # a monitoring read must not fail on one printer's state
        log.debug(f"Health: printer state unavailable: {err}")
        state = None
    state = state if isinstance(state, dict) else {}
    job = state.get("print")
    job = job if isinstance(job, dict) else {}
    temps = state.get("temperature")
    temps = temps if isinstance(temps, dict) else {}
    info["printing"] = bool(job.get("active"))
    progress = _number(job.get("last_progress"))
    info["progress"] = progress if progress is not None and 0 <= progress <= 100 else None
    info["temperatures"] = {key: temps[key] for key in _TEMPERATURES if _number(temps.get(key)) is not None}
    return info


def collect() -> tuple[dict[str, Any], int]:
    """The readiness report and its HTTP status: 200 when ready, 503 when unconfigured or stopping."""
    app = runtime.app
    manager = getattr(app, "svc", None)
    svcs = getattr(manager, "svcs", None)
    svcs = svcs if isinstance(svcs, dict) else {}
    now = time.time()

    if getattr(manager, "shutting_down", False):
        status = "stopping"
    elif not app.config.get("login"):
        status = "not_configured"
    else:
        status = "ok"

    services = {}
    for name, svc in list(svcs.items()):
        state = getattr(svc, "state", None)
        services[name] = {"state": getattr(state, "name", None), "wanted": bool(getattr(svc, "wanted", False))}

    printers = {}
    for name, mqtt in list(svcs.items()):
        if name == runtime.LEGACY_MQTT_SERVICE_NAME or name.startswith(runtime.MQTT_SERVICE_PREFIX):
            printers[_printer_index(name)] = _printer(mqtt, now)

    report = {
        "status": status,
        "ready": status == "ok",
        "version": cli.version.__version__,
        "uptime_sec": round(time.monotonic() - _STARTED, 1),
        "services": services,
        "printers": printers,
        "mqtt_broker": cli.broker.summary(app.config.get("mqtt_ca_cert")),
        "ffmpeg": runtime._ffmpeg_available(),
        "disk": _volumes(svcs),
        "process": {"rss_bytes": _rss_bytes(), "threads": threading.active_count()},
    }
    return report, 200 if status == "ok" else 503


# --- Prometheus text exposition format 0.0.4 ---

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


def _label(value: object) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _value(value: float | int | bool) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return repr(value) if isinstance(value, float) else str(value)


class _Families:
    def __init__(self) -> None:
        self._order: list[str] = []
        self._meta: dict[str, tuple[str, str]] = {}
        self._samples: dict[str, list[str]] = {}

    def add(self, name: str, kind: str, help_text: str, value: object, **labels: object) -> None:
        number = _number(value) if not isinstance(value, bool) else value
        if number is None:
            return
        if name not in self._meta:
            self._order.append(name)
            self._meta[name] = (kind, help_text)
            self._samples[name] = []
        label_text = ",".join(f'{key}="{_label(val)}"' for key, val in labels.items())
        self._samples[name].append(f"{name}{{{label_text}}} {_value(number)}" if labels else f"{name} {_value(number)}")

    def render(self) -> str:
        lines = []
        for name in self._order:
            kind, help_text = self._meta[name]
            lines += [f"# HELP {name} {help_text}", f"# TYPE {name} {kind}", *self._samples[name]]
        return "\n".join(lines) + "\n"


def metrics() -> str:
    report, _status = collect()
    out = _Families()
    out.add("ankerctl_up", "gauge", "1 while ankerctl answers.", 1)
    out.add("ankerctl_ready", "gauge", "1 when configured and not stopping (/api/health/details).", report["ready"])
    out.add("ankerctl_info", "gauge", "ankerctl's version.", 1, version=report["version"])
    out.add("ankerctl_uptime_seconds", "gauge", "Seconds since ankerctl started.", report["uptime_sec"])
    rss = report["process"]["rss_bytes"]
    out.add("ankerctl_process_resident_memory_bytes", "gauge", "Resident memory of the ankerctl process.", rss)
    out.add("ankerctl_threads", "gauge", "Threads in the ankerctl process.", report["process"]["threads"])
    out.add("ankerctl_ffmpeg_available", "gauge", "1 when ffmpeg was found (snapshots, timelapses).", report["ffmpeg"])
    for name, svc in sorted(report["services"].items()):
        out.add(
            "ankerctl_service_running",
            "gauge",
            "1 while the service is running, 0 otherwise.",
            svc["state"] == "Running",
            service=name,
        )
    for index, printer in sorted(report["printers"].items()):
        out.add(
            "ankerctl_printer_mqtt_last_message_age_seconds",
            "gauge",
            "Seconds since the printer's last MQTT message.",
            printer["last_message_age_sec"],
            printer=index,
        )
        out.add("ankerctl_printer_printing", "gauge", "1 while a print is active.", printer["printing"], printer=index)
        progress = printer["progress"]
        out.add(
            "ankerctl_printer_print_progress_ratio",
            "gauge",
            "Progress of the current print, 0 to 1.",
            None if progress is None else round(progress / 100, 4),
            printer=index,
        )
        for sensor in ("nozzle", "bed"):
            temps = printer["temperatures"]
            out.add(
                "ankerctl_printer_temperature_celsius",
                "gauge",
                "Current temperature.",
                temps.get(sensor),
                printer=index,
                sensor=sensor,
            )
            out.add(
                "ankerctl_printer_target_temperature_celsius",
                "gauge",
                "Target temperature.",
                temps.get(f"{sensor}_target"),
                printer=index,
                sensor=sensor,
            )
    for volume, usage in sorted(report["disk"].items()):
        out.add(
            "ankerctl_disk_free_bytes", "gauge", "Free bytes on the filesystem.", usage["free_bytes"], volume=volume
        )
        out.add("ankerctl_disk_size_bytes", "gauge", "Size of the filesystem.", usage["total_bytes"], volume=volume)
    return out.render()
