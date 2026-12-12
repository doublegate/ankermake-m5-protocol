"""Printer operations behind the web routes (the service layer of ARCH-02).

One-shot printer queries over a short-lived MQTT connection (the bed leveling grid via M420 V,
the storage file list, the G-code reports such as M115 and M503, the settings summary) and the
Z-offset helpers that go through the printer's MqttQueue. Route handlers call these functions
instead of opening MQTT connections themselves; every short-lived client is disconnected.
"""

import json
import logging
import math
import os
import time

import cli.mqtt
from web import runtime

log = logging.getLogger("web")


Z_OFFSET_STEP_MM = 0.01


Z_OFFSET_REFRESH_TIMEOUT_S = 5.0


Z_OFFSET_CONFIRM_TIMEOUT_S = 8.0


# No documented safe range exists; +/-2mm is a conservative bound that still
# covers any realistic first-layer correction while preventing bed crashes.
Z_OFFSET_MIN_MM = -2.0


Z_OFFSET_MAX_MM = 2.0


def _z_offset_steps_to_mm(steps):
    if steps is None:
        return None
    return round(int(steps) * Z_OFFSET_STEP_MM, 2)


def _z_offset_mm_to_steps(mm_value):
    return round(mm_value / Z_OFFSET_STEP_MM)


def _format_signed_mm(mm_value):
    return f"{mm_value:+.2f}"


def _serialize_z_offset_state(state):
    state = dict(state or {})
    mm_value = state.get("mm")
    if mm_value is None:
        steps = state.get("steps")
        mm_value = _z_offset_steps_to_mm(steps)
        state["mm"] = mm_value
    state["display"] = f"{mm_value:.2f} mm" if mm_value is not None else "unknown"
    state.pop("seq", None)
    return state


def _parse_z_offset_mm(payload, key):
    if not isinstance(payload, dict) or key not in payload:
        raise ValueError(f"Missing {key}")
    try:
        value = float(payload[key])
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{key} must be a number") from exc
    if not math.isfinite(value):
        raise ValueError(f"{key} must be finite")
    return round(value, 2)


def _set_printer_z_offset(mqtt, target_mm, current=None):
    if not (Z_OFFSET_MIN_MM <= target_mm <= Z_OFFSET_MAX_MM):
        raise ValueError(f"target_mm must be between {Z_OFFSET_MIN_MM} and {Z_OFFSET_MAX_MM} mm")
    target_steps = _z_offset_mm_to_steps(target_mm)
    if current is None:
        current = mqtt.refresh_z_offset(timeout=Z_OFFSET_REFRESH_TIMEOUT_S)
    current_steps = current["steps"]
    current_mm = current["mm"]
    delta_steps = target_steps - current_steps
    delta_mm = _z_offset_steps_to_mm(delta_steps)

    if delta_steps == 0:
        return {
            "status": "ok",
            "message": f"Z-offset already at {target_mm:.2f} mm.",
            "changed": False,
            "current": _serialize_z_offset_state(current),
            "target": {
                "steps": target_steps,
                "mm": _z_offset_steps_to_mm(target_steps),
                "display": f"{target_mm:.2f} mm",
            },
            "delta": {
                "steps": 0,
                "mm": 0.0,
                "display": "+0.00 mm",
            },
        }

    mqtt.send_gcode(f"M290 Z{_format_signed_mm(delta_mm)}")
    confirmed = mqtt.wait_for_z_offset_target(
        target_steps,
        after_seq=current["seq"],
        timeout=Z_OFFSET_CONFIRM_TIMEOUT_S,
    )
    mqtt.send_gcode("M500")

    return {
        "status": "ok",
        "message": (
            f"Z-offset moved from {current_mm:.2f} mm to {confirmed['mm']:.2f} mm "
            f"via M290 Z{_format_signed_mm(delta_mm)} and saved with M500."
        ),
        "changed": True,
        "current": _serialize_z_offset_state(current),
        "target": {
            "steps": target_steps,
            "mm": _z_offset_steps_to_mm(target_steps),
            "display": f"{target_mm:.2f} mm",
        },
        "delta": {
            "steps": delta_steps,
            "mm": delta_mm,
            "display": f"{delta_mm:+.2f} mm",
        },
        "confirmed": _serialize_z_offset_state(confirmed),
    }


def _read_bed_leveling_grid(printer_index=None):
    """Read the bilinear bed leveling grid from the printer via M420 V.

    Opens a short-lived MQTT connection, sends M420 V with a 4-second
    drain window, parses BL-Grid lines from the combined response, and
    returns the grid as a 2-D JSON array together with min/max statistics.

    Returns:
        (data_dict, None) on success where data_dict contains grid/min/max/rows/cols.
        (None, (error_dict, http_status)) on failure.
    """
    import re

    import cli.mqtt as cli_mqtt

    config = runtime.app.config.get("config")
    if not config:
        return None, ({"error": "No configuration loaded"}, 503)

    with config.open() as cfg:
        if not cfg:
            return None, ({"error": "No printers configured"}, 503)

    printer_index = runtime._service_printer_index(printer_index)
    insecure = runtime.app.config.get("insecure", False)

    try:
        client = cli_mqtt.mqtt_open(config, printer_index, insecure)
    except Exception as exc:
        log.warning(f"bed-leveling: MQTT connect failed: {exc}")
        return None, ({"error": f"MQTT connection failed: {exc}"}, 503)

    try:
        msgs = cli_mqtt.mqtt_gcode_dump(client, "M420 V", collect_window=4.0)
    except Exception as exc:
        log.warning(f"bed-leveling: gcode dump failed: {exc}")
        return None, ({"error": f"GCode dump failed: {exc}"}, 503)
    finally:
        _disconnect_mqtt_client(client)

    # Combine all resData fields into one text block for parsing
    combined = "\n".join(msg.get("resData", "") for msg in msgs if isinstance(msg, dict))

    # Parse lines like: " BL-Grid-0 -0.767 -0.642 ..."
    bl_pattern = re.compile(r"BL-Grid-\d+\s+([-\d.\s]+)")
    grid = []
    for line in combined.splitlines():
        match = bl_pattern.search(line)
        if match:
            try:
                values = [float(v) for v in match.group(1).split() if v]
            except ValueError:
                # Truncated MQTT responses can glue values together (e.g. "-0.767-0.642")
                log.warning(f"bed-leveling: could not parse grid row: {line!r}")
                continue
            if values:
                grid.append(values)

    if not grid:
        log.warning("bed-leveling: no BL-Grid data found in MQTT response")
        return None, ({"error": "No bed leveling data received from printer"}, 504)

    all_values = [v for row in grid for v in row]
    data = {
        "grid": grid,
        "min": min(all_values),
        "max": max(all_values),
        "rows": len(grid),
        "cols": max(len(row) for row in grid),
        "printer_index": printer_index,
    }

    # Persist grid to log directory as a timestamped, printer-scoped .bed file
    if runtime._log_dir:
        bed_dir = os.path.join(runtime._log_dir, "bed_leveling")
        try:
            from datetime import datetime

            os.makedirs(bed_dir, exist_ok=True)
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            bed_path = os.path.join(bed_dir, f"{ts}_p{printer_index}.bed")
            with open(bed_path, "w") as f:
                json.dump(data, f)
            log.info(f"bed-leveling: saved grid to {bed_path}")
        except Exception as exc:
            log.warning(f"bed-leveling: could not save grid: {exc}")

    return data, None


_PRINTER_REPORT_COMMANDS = {
    "firmware": {
        "label": "Firmware / Capabilities",
        "gcode": "M115",
        "window": 2.0,
        "drain": 2,
    },
    "settings": {
        "label": "Stored Settings",
        "gcode": "M503",
        "window": 4.0,
        "drain": 8,
    },
    "probe_offset": {
        "label": "Probe Offset",
        "gcode": "M851",
        "window": 2.0,
        "drain": 2,
    },
    "babystep": {
        "label": "Babystep / Z-Offset",
        "gcode": "M290 R",
        "window": 2.0,
        "drain": 2,
    },
    "bed_mesh": {
        "label": "Bed Mesh",
        "gcode": "M420 V",
        "window": 4.0,
        "drain": 6,
    },
}


_SUMMARY_COMMAND_GROUPS = {
    "leveling": ("M851", "M420", "M290"),
    "motion": ("M201", "M203", "M204", "M205", "M206"),
    "thermal": ("M301", "M145"),
    "motors": ("M907",),
    "tooling": ("M218",),
}


def _disconnect_mqtt_client(client):
    mqtt_client = getattr(client, "_mqtt", None)
    if mqtt_client is None:
        return
    try:
        mqtt_client.disconnect()
    except Exception as exc:
        log.debug(f"MQTT client disconnect failed: {exc}")


def _probe_printer_storage_files(
    source="onboard", source_value=None, timeout=5.0, collect_window=1.0, printer_index=None
):
    config = runtime.app.config.get("config")
    if not config:
        return None, ({"error": "No configuration loaded"}, 503)

    with config.open() as cfg:
        if not cfg:
            return None, ({"error": "No printers configured"}, 503)

    try:
        source_value = cli.mqtt.mqtt_file_list_source_value(source=source, value=source_value)
    except (TypeError, ValueError):
        return None, ({"error": "Invalid storage source"}, 400)

    printer_index = runtime._service_printer_index(printer_index)
    insecure = runtime.app.config.get("insecure", False)

    client = None
    try:
        client = cli.mqtt.mqtt_open(config, printer_index, insecure)
        result = cli.mqtt.mqtt_file_list_probe(
            client,
            source=source,
            source_value=source_value,
            timeout=timeout,
            collect_window=collect_window,
        )
    except Exception as exc:
        log.warning(f"storage-file-list: MQTT probe failed: {exc}")
        return None, ({"error": f"MQTT storage probe failed: {exc}"}, 503)
    finally:
        if client is not None:
            _disconnect_mqtt_client(client)

    if not result.get("replies"):
        return None, ({"error": f"No response from printer for storage source '{source}'"}, 504)

    return result, None


def _clean_printer_report_output(raw_output):
    import re

    if not raw_output:
        return ""

    text = re.sub(r"\x1b\[[0-9;]*m", "", raw_output).replace("\r", "\n")
    lines = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped == "ok" or stripped.startswith("+ringbuf") or stripped == "+rin":
            continue
        if stripped.startswith("Unknown com") or (stripped.startswith("X:") and "Count" in stripped):
            continue
        lines.append(stripped)
    return "\n".join(lines)


def _collect_printer_gcode_output(client, gcode, *, window, drain):
    import cli.mqtt as cli_mqtt

    chunks = []
    msgs = cli_mqtt.mqtt_gcode_dump(client, gcode, collect_window=window)
    if not msgs:
        raise TimeoutError(f"No response from printer for {gcode}")

    for msg in msgs:
        chunks.append(msg.get("resData", ""))

    for probe_num in range(max(0, int(drain))):
        time.sleep(0.3)
        probe_msgs = cli_mqtt.mqtt_gcode_dump(client, "M114", collect_window=1.0)
        if not probe_msgs:
            break
        chunk = probe_msgs[0].get("resData", "")
        chunks.append(chunk)
        ringbuf_pos = probe_msgs[0].get("resLen", 0)
        if probe_num > 0 and ringbuf_pos <= 64 and "echo:" not in chunk and "z1:" not in chunk:
            break

    raw_output = "".join(chunks)
    cleaned_output = _clean_printer_report_output(raw_output)
    return {
        "raw_output": raw_output,
        "cleaned_output": cleaned_output,
        "chunks": chunks,
        "chunk_count": len(chunks),
    }


def _read_printer_report(name, printer_index=None, client=None):
    import cli.mqtt as cli_mqtt

    if name not in _PRINTER_REPORT_COMMANDS:
        raise KeyError(name)

    report = _PRINTER_REPORT_COMMANDS[name]
    owns_client = client is None

    if owns_client:
        config = runtime.app.config.get("config")
        if not config:
            raise ConnectionError("No configuration loaded")
        printer_index = runtime._service_printer_index(printer_index)
        insecure = runtime.app.config.get("insecure", False)

    try:
        if owns_client:
            client = cli_mqtt.mqtt_open(config, printer_index, insecure)
        output = _collect_printer_gcode_output(
            client,
            report["gcode"],
            window=report["window"],
            drain=report["drain"],
        )
    finally:
        if owns_client and client is not None:
            _disconnect_mqtt_client(client)

    return {
        "name": name,
        "label": report["label"],
        "gcode": report["gcode"],
        **output,
    }


def _extract_report_commands(*texts):
    import re

    pattern = re.compile(r"(M(?:92|145|201|203|204|205|206|218|290|301|420|425|665|851|907)\b[^\r\n+]*)")

    commands = {}
    for text in texts:
        if not text:
            continue
        for match in pattern.findall(text):
            command = match.strip()
            prefix = command.split()[0]
            commands.setdefault(prefix, command)
    return commands


def _build_command_group(commands, keys):
    return [{"command": key, "value": commands[key]} for key in keys if key in commands]


def _read_printer_settings_summary(printer_index=None):
    printer_index = runtime._service_printer_index(printer_index)
    with runtime.borrow_mqtt(printer_index) as mqtt:
        live_z_offset = mqtt.get_z_offset_state()
        if not live_z_offset.get("available"):
            try:
                live_z_offset = mqtt.refresh_z_offset(timeout=Z_OFFSET_REFRESH_TIMEOUT_S)
            except TimeoutError:
                live_z_offset = mqtt.get_z_offset_state()

    import cli.mqtt as cli_mqtt

    # One shared connection for all three reports instead of paying the full
    # connect/login handshake per report. If the shared open fails, fall back
    # to per-report connections so error handling matches previous behavior.
    shared_client = None
    config = runtime.app.config.get("config")
    if config:
        try:
            shared_client = cli_mqtt.mqtt_open(config, printer_index, runtime.app.config.get("insecure", False))
        except Exception as exc:
            log.debug(f"Shared MQTT connection for the settings reports failed, using one per report: {exc}")
            shared_client = None

    reports = {}
    try:
        for name in ("settings", "probe_offset", "babystep"):
            try:
                reports[name] = _read_printer_report(name, printer_index=printer_index, client=shared_client)
            except Exception as exc:
                reports[name] = {"name": name, "error": str(exc)}
    finally:
        if shared_client is not None:
            _disconnect_mqtt_client(shared_client)

    commands = _extract_report_commands(
        reports.get("settings", {}).get("cleaned_output", ""),
        reports.get("probe_offset", {}).get("cleaned_output", ""),
        reports.get("babystep", {}).get("cleaned_output", ""),
    )

    highlights = []
    if live_z_offset.get("available"):
        highlights.append(
            {
                "label": "Live Z-Offset",
                "command": "MQTT 1021",
                "value": f"{live_z_offset['mm']:.2f} mm",
            }
        )
    if "M851" in commands:
        highlights.append(
            {
                "label": "Stored Probe Offset",
                "command": "M851",
                "value": commands["M851"],
            }
        )
    if "M420" in commands:
        highlights.append(
            {
                "label": "Bed Leveling",
                "command": "M420",
                "value": commands["M420"],
            }
        )
    if "M301" in commands:
        highlights.append(
            {
                "label": "Hotend PID",
                "command": "M301",
                "value": commands["M301"],
            }
        )

    groups = {name: _build_command_group(commands, keys) for name, keys in _SUMMARY_COMMAND_GROUPS.items()}

    return {
        "status": "ok",
        "live_z_offset": _serialize_z_offset_state(live_z_offset),
        "highlights": highlights,
        "groups": groups,
        "reports": {
            key: {
                "name": value.get("name", key),
                "label": value.get("label"),
                "gcode": value.get("gcode"),
                "available": "error" not in value,
                "error": value.get("error"),
            }
            for key, value in reports.items()
        },
    }
