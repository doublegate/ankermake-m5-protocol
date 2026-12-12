"""Printer control and status routes (blueprint `printer`).

G-code console, homing, motion and light control, auto-leveling, the MQTT reconnect, Z-offset,
bed leveling, the settings summary, the runtime state and alerts, and the OctoPrint-compatible
`/api/printer` and `/api/job` status. Printer I/O goes through the MqttQueue or
`web/printer_ops.py`.
"""

import json
import os
import re
import threading
import time

from flask import Blueprint, jsonify, request
from flask.typing import ResponseReturnValue

import cli.util
import web.octoprint
from web import logbuffers, printer_ops, runtime

bp = Blueprint("printer", __name__)


GCODE_CONSOLE_MAX_LINES = 200


# G-code commands unsafe while a print is active: motion, homing, levelling, positioning
# mode, motor disable, emergency stop and EEPROM factory reset.
_UNSAFE_GCODES = {("G", n) for n in (0, 1, 2, 3, 28, 29, 90, 91, 92)} | {("M", n) for n in (18, 84, 112, 502)}


# Optional line number, then the command letter and number; Marlin accepts zero padding
# (G01) and no space before the first parameter (G1X10), so match on the parsed code (SEC-13).
# Fail closed: Marlin skips spaces between the letter and the number (G 28), and whatever
# follows the number (a subcode such as G28.1, a bare "G28.", junk) still runs the base
# command. \d+ is greedy, so G280 stays G280; only the first command on a line runs.
_GCODE_COMMAND_RE = re.compile(r"^\s*(?:N\s*\d+\s*)?([GM])\s*(\d+)(?:\.\d*)?(.*)$", re.IGNORECASE)


_M420_DISABLE_RE = re.compile(r"S\s*[+-]?(?:0+(?:\.0*)?|\.0+)(?![\d.])", re.IGNORECASE)


def _gcode_strip_comments(line):
    """The command text Marlin sees: a "(" comment runs to the first ")" (no nesting) or the end
    of the line and is dropped without a gap (G(x)28 is G28), and only outside one do ";"
    (comment) and "*" (checksum) end the line."""
    out = []
    in_paren = False
    for ch in line:
        if in_paren:
            in_paren = ch != ")"
        elif ch == "(":
            in_paren = True
        elif ch in ";*":
            break
        else:
            out.append(ch)
    return "".join(out)


def _gcode_unsafe_while_printing(line):
    code = _gcode_strip_comments(line)
    m = _GCODE_COMMAND_RE.match(code)
    if not m:
        return False
    letter, number, rest = m.group(1).upper(), int(m.group(2)), m.group(3)
    if (letter, number) in _UNSAFE_GCODES:
        return True
    # M420 S0 disables bed-mesh compensation mid-print; M420 V (query) is harmless and used
    # by the bed-leveling feature, so only the disable form is blocked.
    return (letter, number) == ("M", 420) and bool(_M420_DISABLE_RE.search(rest))


@bp.post("/api/printer/gcode")
def app_api_printer_gcode() -> ResponseReturnValue:
    printer_index = runtime._requested_printer_index()
    payload = request.get_json(silent=True)
    if not payload or "gcode" not in payload:
        return {"error": "Missing gcode"}, 400

    gcode = payload["gcode"]
    if not isinstance(gcode, str):
        return {"error": "gcode must be a string"}, 400

    lines = cli.util.normalize_gcode_lines(gcode)
    if not lines:
        return {"error": "No executable gcode lines found"}, 400
    if len(lines) > GCODE_CONSOLE_MAX_LINES:
        return {
            "error": (
                f"Too many gcode lines ({len(lines)}); use the file upload/print "
                f"feature for larger jobs (max {GCODE_CONSOLE_MAX_LINES} lines here)"
            )
        }, 400

    normalized_gcode = "\n".join(lines)

    with runtime.borrow_request_mqtt(printer_index) as mqtt:
        if mqtt.is_printing:
            unsafe = [line for line in lines if _gcode_unsafe_while_printing(line)]
            if unsafe:
                return {"error": "Motion commands blocked while printing"}, 409
        mqtt.send_gcode(normalized_gcode)

    return {"status": "ok"}


@bp.post("/api/printer/home")
def app_api_printer_home() -> ResponseReturnValue:
    printer_index = runtime._requested_printer_index()
    payload = request.get_json(silent=True) or {}
    axis = str(payload.get("axis", "all")).lower()
    if axis not in {"all", "xy", "z"}:
        return {"error": "Invalid home axis"}, 400

    with runtime.borrow_request_mqtt(printer_index) as mqtt:
        if mqtt.is_printing:
            return {"error": "Motion commands blocked while printing"}, 409
        mqtt.send_home(axis)

    return {"status": "ok", "axis": axis}


@bp.post("/api/printer/control")
def app_api_printer_control() -> ResponseReturnValue:
    printer_index = runtime._requested_printer_index()
    payload = request.get_json(silent=True)
    if not payload or "value" not in payload:
        return {"error": "Missing value"}, 400

    try:
        value = int(payload["value"])
    except (ValueError, TypeError):
        return {"error": "Value must be an integer"}, 400
    if value not in {0, 2, 3, 4}:
        return {"error": "Invalid control value"}, 400

    with runtime.borrow_request_mqtt(printer_index) as mqtt:
        if value == 0 and not (mqtt.is_printing or mqtt.has_pending_print_start or mqtt.is_preparing_print):
            return {"error": "No active print to restart"}, 409
        mqtt.send_print_control(value)

    return {"status": "ok"}


@bp.post("/api/printer/autolevel")
def app_api_printer_autolevel() -> ResponseReturnValue:
    printer_index = runtime._requested_printer_index()
    with runtime.borrow_request_mqtt(printer_index) as mqtt:
        if mqtt.is_printing:
            return {"error": "Auto-leveling blocked while printing"}, 409
        mqtt.send_auto_leveling()
    return {"status": "ok"}


# A /ws/mqtt connect may cancel the MQTT reconnect back-off at most this often per service.
# Every watchdog restart closes the page's socket and the page reconnects at once; without the
# limit those reconnects cancelled the back-off each time, so a switched-off printer was
# retried every 90 s for as long as a tab stayed open.
_VIEWER_BACKOFF_RESET_INTERVAL_S = 600.0


_VIEWER_BACKOFF_RESETS: dict[int, float] = {}


_VIEWER_BACKOFF_LOCK = threading.Lock()


def _reset_backoff_for_new_viewer(mqtt_svc):
    """Cancel the back-off for a new viewer, at most once per interval; True if it did."""
    if getattr(mqtt_svc, "_silent_reconnect_count", 0) < 3 or not hasattr(mqtt_svc, "reset_reconnect_backoff"):
        return False
    now = time.monotonic()
    with _VIEWER_BACKOFF_LOCK:
        last = _VIEWER_BACKOFF_RESETS.get(id(mqtt_svc))
        if last is not None and now - last < _VIEWER_BACKOFF_RESET_INTERVAL_S:
            return False
        _VIEWER_BACKOFF_RESETS[id(mqtt_svc)] = now
    mqtt_svc.reset_reconnect_backoff()
    return True


@bp.post("/api/mqtt/reconnect")
def app_api_mqtt_reconnect() -> ResponseReturnValue:
    """Cancel MQTT reconnect back-off and attempt connection immediately."""
    printer_index = runtime._requested_printer_index()
    mqtt_svc = runtime.get_mqtt_service(printer_index)
    if mqtt_svc is None:
        return jsonify({"status": "no_service"}), 404
    if hasattr(mqtt_svc, "reset_reconnect_backoff"):
        mqtt_svc.reset_reconnect_backoff()
    return jsonify({"status": "ok"})


@bp.get("/api/printer/z-offset")
def app_api_printer_z_offset() -> ResponseReturnValue:
    printer_index = runtime._requested_printer_index()
    with runtime.borrow_request_mqtt(printer_index) as mqtt:
        state = mqtt.get_z_offset_state()
        if not state.get("available"):
            try:
                state = mqtt.refresh_z_offset(timeout=printer_ops.Z_OFFSET_REFRESH_TIMEOUT_S)
            except TimeoutError:
                state = mqtt.get_z_offset_state()
        return {
            "status": "ok",
            "z_offset": printer_ops._serialize_z_offset_state(state),
        }


@bp.post("/api/printer/z-offset/refresh")
def app_api_printer_z_offset_refresh() -> ResponseReturnValue:
    printer_index = runtime._requested_printer_index()
    with runtime.borrow_request_mqtt(printer_index) as mqtt:
        if getattr(mqtt, "_silent_reconnect_count", 0) > 0:
            # The watchdog has seen at least one full silent period since the last message:
            # the printer is off or offline, so do not wait out the refresh timeout.
            return {"error": "The printer is not responding (no MQTT messages). Is it switched on?"}, 503
        try:
            state = mqtt.refresh_z_offset(timeout=printer_ops.Z_OFFSET_REFRESH_TIMEOUT_S)
        except TimeoutError as exc:
            return {"error": str(exc)}, 504
        return {
            "status": "ok",
            "message": f"Read live Z-offset {state['mm']:.2f} mm from MQTT 1021.",
            "z_offset": printer_ops._serialize_z_offset_state(state),
        }


@bp.post("/api/printer/z-offset")
def app_api_printer_z_offset_set() -> ResponseReturnValue:
    printer_index = runtime._requested_printer_index()
    payload = request.get_json(silent=True)
    try:
        target_mm = printer_ops._parse_z_offset_mm(payload, "target_mm")
    except ValueError as exc:
        return {"error": str(exc)}, 400

    with runtime.borrow_mqtt(printer_index) as mqtt:
        try:
            return printer_ops._set_printer_z_offset(mqtt, target_mm)
        except ValueError as exc:
            return {"error": str(exc)}, 400
        except TimeoutError as exc:
            return {"error": str(exc)}, 504


@bp.post("/api/printer/z-offset/nudge")
def app_api_printer_z_offset_nudge() -> ResponseReturnValue:
    printer_index = runtime._requested_printer_index()
    payload = request.get_json(silent=True)
    try:
        delta_mm = printer_ops._parse_z_offset_mm(payload, "delta_mm")
    except ValueError as exc:
        return {"error": str(exc)}, 400

    with runtime.borrow_request_mqtt(printer_index) as mqtt:
        try:
            current = mqtt.refresh_z_offset(timeout=printer_ops.Z_OFFSET_REFRESH_TIMEOUT_S)
            target_mm = round(current["mm"] + delta_mm, 2)
            result = printer_ops._set_printer_z_offset(mqtt, target_mm, current=current)
            result["nudge"] = {
                "mm": delta_mm,
                "display": f"{delta_mm:+.2f} mm",
            }
            return result
        except ValueError as exc:
            return {"error": str(exc)}, 400
        except TimeoutError as exc:
            return {"error": str(exc)}, 504


@bp.get("/api/printer/bed-leveling")
def app_api_printer_bed_leveling() -> ResponseReturnValue:
    """Read the bilinear bed leveling grid from the printer.

    Opens a short-lived MQTT connection, sends M420 V, parses the BL-Grid
    response and returns the grid with statistics. Takes up to ~15 seconds.
    Do not call this during an active print.
    """
    printer_index = runtime._requested_printer_index()
    # get_mqtt_service (not borrow_mqtt): read-only check that must not start
    # a stopped service or fail when no service is registered yet.
    mqtt_svc = runtime.get_mqtt_service(printer_index)
    if mqtt_svc is not None and getattr(mqtt_svc, "is_printing", False):
        return {"error": "Cannot read bed leveling data while printing"}, 409
    data, err = printer_ops._read_bed_leveling_grid(printer_index=printer_index)
    if err is not None:
        return err
    return data


@bp.get("/api/printer/settings-summary")
def app_api_printer_settings_summary() -> ResponseReturnValue:
    printer_index = runtime._requested_printer_index()
    mqtt_svc = runtime.get_mqtt_service(printer_index)
    if mqtt_svc is not None and getattr(mqtt_svc, "is_printing", False):
        return {"error": "Cannot read printer settings while printing"}, 409
    try:
        return printer_ops._read_printer_settings_summary(printer_index=printer_index)
    except TimeoutError as exc:
        return {"error": str(exc)}, 504
    except ConnectionError as exc:
        return {"error": str(exc)}, 503


def _octoprint_status():
    """(state, online) of the requested printer without waiting for its MQTT service."""
    mqtt = runtime.get_mqtt_service(runtime._requested_printer_index())
    if mqtt is None or not web.octoprint.is_online(mqtt.last_message_time):
        return {}, False
    return mqtt.get_state(), True


@bp.get("/api/printer")
def app_api_octoprint_printer() -> ResponseReturnValue:
    state, online = _octoprint_status()
    if not online:
        return {"error": "Printer is not operational"}, 409
    return web.octoprint.printer_payload(state, online)


@bp.get("/api/job")
def app_api_octoprint_job() -> ResponseReturnValue:
    return web.octoprint.job_payload(*_octoprint_status())


@bp.get("/api/printer/runtime-state")
def app_api_printer_runtime_state() -> ResponseReturnValue:
    printer_index = runtime._requested_printer_index()
    with runtime.borrow_mqtt(printer_index) as mqtt:
        if not mqtt:
            return {"error": "Service unavailable"}, 503
        state = runtime._build_runtime_state_payload(mqtt, printer_index=printer_index)
    return {"status": "ok", **state}


@bp.get("/api/printer/alerts")
def app_api_printer_alerts() -> ResponseReturnValue:
    buffer = logbuffers._get_printer_alert_buffer()
    limit = request.args.get("limit", 20, type=int)
    after = request.args.get("after", None, type=int)
    return buffer.snapshot(limit=limit, after_id=after)


@bp.get("/api/printer/bed-leveling/last")
def app_api_printer_bed_leveling_last() -> ResponseReturnValue:
    """Return the most recently saved bed leveling grid for the requested printer."""
    import glob
    import re

    if not runtime._log_dir:
        return {"error": "No log directory configured (set ANKERCTL_LOG_DIR)"}, 404
    printer_index = runtime._requested_printer_index()
    bed_dir = os.path.join(runtime._log_dir, "bed_leveling")
    files = sorted(glob.glob(os.path.join(bed_dir, f"*_p{printer_index}.bed")))
    if not files:
        # Legacy files predate per-printer tracking (no _pN suffix); keep them
        # visible as a fallback so pre-fix installs don't lose saved data.
        suffixed = re.compile(r"_p\d+\.bed$")
        files = sorted(f for f in glob.glob(os.path.join(bed_dir, "*.bed")) if not suffixed.search(f))
    if not files:
        return {"error": "No saved bed leveling data found"}, 404
    with open(files[-1]) as f:
        data = json.load(f)
    data["saved_at"] = re.sub(r"(?:_p\d+)?\.bed$", "", os.path.basename(files[-1]))
    return data
