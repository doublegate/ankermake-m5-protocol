"""Filament routes (blueprint `filaments`): filament profiles (list, create, update, delete,
duplicate, apply) and the filament service (preheat, move, guided swap start, confirm, cancel).
"""

import logging
import time
from secrets import token_urlsafe as token

from flask import Blueprint, request
from flask.typing import ResponseReturnValue

import cli.model
from web import filament_swap, runtime

log = logging.getLogger("web")
bp = Blueprint("filaments", __name__)


@bp.get("/api/filaments")
def app_api_filaments_list() -> ResponseReturnValue:
    """List all filament profiles."""
    return {"filaments": runtime.app.filaments.list_all()}


@bp.post("/api/filaments")
def app_api_filaments_create() -> ResponseReturnValue:
    """Create a new filament profile."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return {"error": "Invalid JSON payload"}, 400
    try:
        profile = runtime.app.filaments.create(data)
    except ValueError as exc:
        return {"error": str(exc)}, 400
    return profile, 201


@bp.put("/api/filaments/<int:profile_id>")
def app_api_filaments_update(profile_id: int) -> ResponseReturnValue:
    """Update an existing filament profile."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return {"error": "Invalid JSON payload"}, 400
    try:
        profile = runtime.app.filaments.update(profile_id, data)
    except ValueError as exc:
        return {"error": str(exc)}, 400
    if profile is None:
        return {"error": "Profile not found"}, 404
    return profile


@bp.delete("/api/filaments/<int:profile_id>")
def app_api_filaments_delete(profile_id: int) -> ResponseReturnValue:
    """Delete a filament profile."""
    deleted = runtime.app.filaments.delete(profile_id)
    if not deleted:
        return {"error": "Profile not found"}, 404
    return {"status": "ok"}


@bp.post("/api/filaments/<int:profile_id>/apply")
def app_api_filaments_apply(profile_id: int) -> ResponseReturnValue:
    """Send M104/M140 GCode to the printer for the given filament profile."""
    printer_index = runtime._requested_printer_index()
    profile = runtime.app.filaments.get(profile_id)
    if profile is None:
        return {"error": "Profile not found"}, 404
    nozzle = (
        profile.get("nozzle_temp_first_layer")
        or profile.get("nozzle_temp_other_layer")
        or profile.get("nozzle_temp", 0)
    )
    bed = profile.get("bed_temp_first_layer") or profile.get("bed_temp_other_layer") or profile.get("bed_temp", 0)
    try:
        nozzle = max(0, min(int(nozzle), filament_swap._hotend_nozzle_max_c(printer_index=printer_index)))
        bed = max(0, min(int(bed), cli.model.HOTEND_BED_MAX_C))
    except (TypeError, ValueError):
        return {"error": "Invalid temperature values in filament profile"}, 422
    gcode = f"M104 S{nozzle}\nM140 S{bed}"
    try:
        with runtime.borrow_request_mqtt(printer_index) as mqtt:
            filament_swap._assert_filament_service_ready(mqtt)
            mqtt.send_gcode(gcode)
    except RuntimeError as exc:
        return {"error": str(exc)}, 409
    except ConnectionError as exc:
        return {"error": str(exc)}, 503
    return {"status": "ok", "gcode": gcode}


@bp.post("/api/filaments/<int:profile_id>/duplicate")
def app_api_filaments_duplicate(profile_id: int) -> ResponseReturnValue:
    """Duplicate a filament profile."""
    profile = runtime.app.filaments.duplicate(profile_id)
    if profile is None:
        return {"error": "Profile not found"}, 404
    return profile, 201


@bp.get("/api/filaments/service/swap")
def app_api_filament_service_swap_state() -> ResponseReturnValue:
    printer_index = runtime._requested_printer_index()
    return filament_swap._serialize_filament_swap_state(
        filament_swap._filament_swap_state_get(printer_index=printer_index)
    )


@bp.post("/api/filaments/service/preheat")
def app_api_filament_service_preheat() -> ResponseReturnValue:
    printer_index = runtime._requested_printer_index()
    payload = request.get_json(silent=True) or {}
    try:
        profile = filament_swap._filament_service_profile(payload, "profile_id")
        temp_c = filament_swap._filament_service_temp(profile, printer_index=printer_index)
        gcode = f"M104 S{temp_c}"
        with runtime.borrow_request_mqtt(printer_index) as mqtt:
            filament_swap._assert_filament_service_ready(mqtt)
            mqtt.send_gcode(gcode)
    except ValueError as exc:
        return {"error": str(exc)}, 400
    except LookupError as exc:
        return {"error": str(exc)}, 404
    except RuntimeError as exc:
        return {"error": str(exc)}, 409
    except ConnectionError as exc:
        return {"error": str(exc)}, 503

    return {
        "status": "ok",
        "action": "preheat",
        "profile_id": profile["id"],
        "profile_name": profile["name"],
        "target_temp_c": temp_c,
        "gcode": gcode,
    }


@bp.post("/api/filaments/service/move")
def app_api_filament_service_move() -> ResponseReturnValue:
    printer_index = runtime._requested_printer_index()
    payload = request.get_json(silent=True) or {}
    action = str(payload.get("action", "")).strip().lower()
    if action not in {"extrude", "retract"}:
        return {"error": "action must be 'extrude' or 'retract'"}, 400

    try:
        config = runtime.app.config["config"]
        with config.open() as cfg:
            filament_settings = filament_swap._normalize_filament_service_settings(
                filament_swap._resolve_filament_service_settings(cfg)
                if cfg
                else cli.model.default_filament_service_config(),
                printer_index=printer_index,
                cfg=cfg,
            )
        profile = filament_swap._filament_service_profile(payload, "profile_id")
        temp_c = filament_swap._filament_service_temp(profile, printer_index=printer_index)
        raw_length_mm = payload.get("length_mm", filament_settings["quick_move_length_mm"])
        length_mm = filament_swap._filament_service_length({"length_mm": raw_length_mm}, "length_mm")
        delta_mm = length_mm if action == "extrude" else -length_mm
        feedrate_mm_min = (
            filament_swap.FILAMENT_SERVICE_EXTRUDE_FEEDRATE_MM_MIN
            if action == "extrude"
            else filament_swap.FILAMENT_SERVICE_RETRACT_FEEDRATE_MM_MIN
        )
        gcode = filament_swap._build_filament_move_gcode(
            delta_mm,
            feedrate_mm_min=feedrate_mm_min,
        )
        with runtime.borrow_request_mqtt(printer_index) as mqtt:
            filament_swap._assert_filament_service_ready(mqtt)
            current_temp = mqtt.nozzle_temp
            wait_for_heat = current_temp is None or current_temp < (
                temp_c - filament_swap.FILAMENT_SERVICE_HEAT_TOLERANCE_C
            )
            if wait_for_heat:
                mqtt.send_gcode(f"M104 S{temp_c}")
                current_temp = filament_swap._wait_for_filament_service_nozzle(mqtt, temp_c)
            mqtt.send_gcode(gcode)
    except ValueError as exc:
        return {"error": str(exc)}, 400
    except LookupError as exc:
        return {"error": str(exc)}, 404
    except RuntimeError as exc:
        return {"error": str(exc)}, 409
    except TimeoutError as exc:
        return {"error": str(exc)}, 504
    except ConnectionError as exc:
        return {"error": str(exc)}, 503

    return {
        "status": "ok",
        "action": action,
        "profile_id": profile["id"],
        "profile_name": profile["name"],
        "target_temp_c": temp_c,
        "current_temp_c": current_temp,
        "length_mm": length_mm,
        "gcode": gcode,
    }


def _swap_mode(payload, filament_settings, printer_index):
    """(guided legacy swap?, manual preheat temperature): the settings, overridden by the request."""
    allow_legacy_swap = filament_swap._filament_service_bool(filament_settings.get("allow_legacy_swap"))
    if "allow_legacy_swap" in payload:
        allow_legacy_swap = filament_swap._filament_service_bool(payload.get("allow_legacy_swap"))
    manual_swap_preheat_temp_c = filament_swap._filament_service_manual_swap_temp(
        filament_settings, printer_index=printer_index
    )
    if "manual_swap_preheat_temp_c" in payload:
        manual_swap_preheat_temp_c = filament_swap._filament_service_manual_swap_temp(
            payload, printer_index=printer_index
        )
    return allow_legacy_swap, manual_swap_preheat_temp_c


def _swap_motion_settings():
    """(Z lift mm, Z feedrate mm/min, cooldown delay s) from the advanced settings."""
    z_lift_mm = filament_swap._filament_swap_advanced_number(
        "swap_z_lift_mm",
        filament_swap.FILAMENT_SERVICE_SWAP_Z_LIFT_MM,
        minimum=0.0,
        maximum=filament_swap.FILAMENT_SERVICE_MAX_LENGTH_MM,
    )
    z_feedrate_mm_min = filament_swap._filament_swap_advanced_number(
        "swap_z_feedrate_mm_min",
        filament_swap.FILAMENT_SERVICE_SWAP_Z_FEEDRATE_MM_MIN,
        minimum=1.0,
        integer=True,
    )
    cooldown_delay_s = filament_swap._filament_swap_advanced_number(
        "swap_cooldown_delay_s",
        filament_swap.FILAMENT_SERVICE_SWAP_COOLDOWN_DELAY_S,
        minimum=0.0,
        maximum=filament_swap.FILAMENT_SERVICE_SWAP_MAX_WAIT_S,
    )
    return z_lift_mm, z_feedrate_mm_min, cooldown_delay_s


def _legacy_swap_inputs(payload, filament_settings, printer_index, home_pause_s):
    """The guided swap's profiles, temperatures, lengths and home pause from the request (and
    the settings). Raises ValueError (400) or LookupError (404) for a bad request."""
    unload_profile = filament_swap._filament_service_profile(payload, "unload_profile_id")
    load_profile = filament_swap._filament_service_profile(payload, "load_profile_id")
    unload_temp_c = filament_swap._filament_service_temp(unload_profile, printer_index=printer_index)
    load_temp_c = filament_swap._filament_service_temp(load_profile, printer_index=printer_index)
    prime_length_mm = filament_swap._filament_service_length(
        {"prime_length_mm": payload.get("prime_length_mm", filament_settings["swap_prime_length_mm"])},
        "prime_length_mm",
    )
    unload_length_mm = filament_swap._filament_service_length(
        {"unload_length_mm": payload.get("unload_length_mm", filament_settings["swap_unload_length_mm"])},
        "unload_length_mm",
    )
    load_length_mm = filament_swap._filament_service_length(
        {"load_length_mm": payload.get("load_length_mm", filament_settings["swap_load_length_mm"])},
        "load_length_mm",
    )
    home_pause_s = filament_swap._filament_service_seconds(
        {"home_pause_s": payload.get("home_pause_s", home_pause_s)},
        "home_pause_s",
        default=home_pause_s,
    )
    return (
        unload_profile,
        load_profile,
        unload_temp_c,
        load_temp_c,
        prime_length_mm,
        unload_length_mm,
        load_length_mm,
        home_pause_s,
    )


def _legacy_swap_feedrates():
    """(unload, load, prime) feedrates in mm/min for the guided swap, from the advanced settings."""
    unload_feedrate_mm_min = filament_swap._filament_swap_advanced_number(
        "swap_unload_feedrate_mm_min",
        filament_swap.FILAMENT_SERVICE_SWAP_UNLOAD_FEEDRATE_MM_MIN,
        minimum=1.0,
        integer=True,
    )
    load_feedrate_mm_min = filament_swap._filament_swap_advanced_number(
        "swap_load_feedrate_mm_min",
        filament_swap.FILAMENT_SERVICE_SWAP_LOAD_FEEDRATE_MM_MIN,
        minimum=1.0,
        integer=True,
    )
    prime_feedrate_mm_min = filament_swap._filament_swap_advanced_number(
        "swap_prime_feedrate_mm_min",
        filament_swap.FILAMENT_SERVICE_SWAP_PRIME_FEEDRATE_MM_MIN,
        minimum=1.0,
        integer=True,
    )
    return unload_feedrate_mm_min, load_feedrate_mm_min, prime_feedrate_mm_min


@bp.post("/api/filaments/service/swap/start")
def app_api_filament_service_swap_start() -> ResponseReturnValue:
    printer_index = runtime._requested_printer_index()
    payload = request.get_json(silent=True) or {}

    config = runtime.app.config["config"]
    with config.open() as cfg:
        if not cfg:
            return {"error": "No printers configured"}, 400
        filament_settings = filament_swap._normalize_filament_service_settings(
            filament_swap._resolve_filament_service_settings(cfg), printer_index=printer_index, cfg=cfg
        )

    allow_legacy_swap, manual_swap_preheat_temp_c = _swap_mode(payload, filament_settings, printer_index)

    unload_profile = None
    load_profile = None
    unload_temp_c = manual_swap_preheat_temp_c
    load_temp_c = manual_swap_preheat_temp_c
    prime_length_mm = filament_swap.FILAMENT_SERVICE_SWAP_PRIME_DEFAULT_LENGTH_MM
    unload_length_mm = 0.0
    load_length_mm = 0.0
    unload_feedrate_mm_min = filament_swap.FILAMENT_SERVICE_FEEDRATE_MM_MIN
    load_feedrate_mm_min = filament_swap.FILAMENT_SERVICE_FEEDRATE_MM_MIN
    prime_feedrate_mm_min = filament_swap.FILAMENT_SERVICE_SWAP_PRIME_FEEDRATE_MM_MIN
    home_pause_s = filament_settings.get("swap_home_pause_s", filament_swap.FILAMENT_SERVICE_SWAP_HOME_SETTLE_S)
    z_lift_mm, z_feedrate_mm_min, cooldown_delay_s = _swap_motion_settings()

    if allow_legacy_swap:
        try:
            (
                unload_profile,
                load_profile,
                unload_temp_c,
                load_temp_c,
                prime_length_mm,
                unload_length_mm,
                load_length_mm,
                home_pause_s,
            ) = _legacy_swap_inputs(payload, filament_settings, printer_index, home_pause_s)
        except ValueError as exc:
            return {"error": str(exc)}, 400
        except LookupError as exc:
            return {"error": str(exc)}, 404
        unload_feedrate_mm_min, load_feedrate_mm_min, prime_feedrate_mm_min = _legacy_swap_feedrates()

    swap_state = {
        "token": token(12),
        "created_at": int(time.time()),
        "printer_index": printer_index,
        "mode": "legacy" if allow_legacy_swap else "manual",
        "phase": "homing" if allow_legacy_swap else "await_manual_swap",
        "message": None,
        "error": None,
        "unload_profile_id": unload_profile["id"] if unload_profile else None,
        "unload_profile_name": unload_profile["name"] if unload_profile else None,
        "load_profile_id": load_profile["id"] if load_profile else None,
        "load_profile_name": load_profile["name"] if load_profile else None,
        "unload_temp_c": unload_temp_c,
        "load_temp_c": load_temp_c,
        "prime_length_mm": prime_length_mm,
        "unload_length_mm": unload_length_mm,
        "load_length_mm": load_length_mm,
        "z_lift_mm": z_lift_mm,
        "z_feedrate_mm_min": z_feedrate_mm_min,
        "park_x_mm": filament_swap.FILAMENT_SERVICE_SWAP_PARK_X_MM,
        "park_y_mm": filament_swap.FILAMENT_SERVICE_SWAP_PARK_Y_MM,
        "home_pause_s": home_pause_s,
        "manual_swap_preheat_temp_c": manual_swap_preheat_temp_c,
        "prime_feedrate_mm_min": prime_feedrate_mm_min,
        "unload_feedrate_mm_min": unload_feedrate_mm_min,
        "load_feedrate_mm_min": load_feedrate_mm_min,
        "cooldown_delay_s": cooldown_delay_s,
    }

    if allow_legacy_swap:
        swap_state["message"] = (
            f"Guided automatic swap will preheat to {manual_swap_preheat_temp_c}°C, "
            f"set {unload_profile['name']} to {unload_temp_c}°C, then home, "  # type: ignore[index]  # set with allow_legacy_swap
            f"wait {home_pause_s:g}s, raise Z, "
            f"extrude {prime_length_mm} mm, and retract {unload_length_mm} mm."
        )
    else:
        swap_state["message"] = (
            f"Recommended method enabled: preheating nozzle to {manual_swap_preheat_temp_c}°C. "
            "Release the extruder lever, remove the filament manually, insert the new filament, "
            "then confirm. Use Quick Extrude afterward if you need to purge."
        )

    if filament_swap._filament_swap_state_set_if_absent(swap_state) is None:
        return {"error": "A filament swap is already in progress"}, 409

    try:
        with runtime.borrow_request_mqtt(printer_index) as mqtt:
            filament_swap._assert_filament_service_ready(mqtt)
            if allow_legacy_swap:
                filament_swap._filament_swap_start_background(
                    filament_swap._run_legacy_swap_unload, swap_state["token"], printer_index
                )
            else:
                mqtt.send_gcode(f"M104 S{manual_swap_preheat_temp_c}")
    except RuntimeError as exc:
        filament_swap._filament_swap_state_clear(swap_state["token"], printer_index=printer_index)
        return {"error": str(exc)}, 409
    except TimeoutError as exc:
        filament_swap._filament_swap_state_clear(swap_state["token"], printer_index=printer_index)
        return {"error": str(exc)}, 504
    except ConnectionError as exc:
        filament_swap._filament_swap_state_clear(swap_state["token"], printer_index=printer_index)
        return {"error": str(exc)}, 503

    return {
        "status": "ok",
        "message": swap_state["message"],
        "gcode": f"M104 S{manual_swap_preheat_temp_c}" if not allow_legacy_swap else None,
        **filament_swap._serialize_filament_swap_state(swap_state),
    }


@bp.post("/api/filaments/service/swap/confirm")
def app_api_filament_service_swap_confirm() -> ResponseReturnValue:
    printer_index = runtime._requested_printer_index()
    payload = request.get_json(silent=True) or {}
    swap_state = filament_swap._filament_swap_state_get(printer_index=printer_index)
    if swap_state is None:
        return {"error": "No filament swap is in progress"}, 409
    provided_token = payload.get("token")
    if provided_token and provided_token != swap_state["token"]:
        return {"error": "Swap token mismatch"}, 409
    if swap_state.get("phase") in filament_swap._FILAMENT_SWAP_RUNNING_PHASES:
        return {"error": "Swap stage is still running; wait for it to finish first"}, 409
    printer_index = runtime._service_printer_index(swap_state.get("printer_index", printer_index))

    if swap_state.get("mode") == "manual":
        completed_swap = filament_swap._filament_swap_state_clear(swap_state["token"], printer_index=printer_index)
        return {
            "status": "ok",
            "message": ("Manual swap marked complete. If needed, use Quick Extrude to prime the new filament."),
            "completed_swap": completed_swap,
            "pending": False,
            "swap": None,
        }

    claimed = filament_swap._filament_swap_claim_stage(
        swap_state["token"],
        printer_index=printer_index,
        phase="heating_load",
        message=(
            f"Heating for automatic load / purge of {swap_state['load_profile_name']} at {swap_state['load_temp_c']}°C."
        ),
        error=None,
    )
    if claimed is None:
        return {"error": "Swap stage is still running; wait for it to finish first"}, 409
    try:
        with runtime.borrow_mqtt(printer_index) as mqtt:
            filament_swap._assert_filament_service_ready(mqtt)
    except RuntimeError as exc:
        filament_swap._filament_swap_state_update(
            swap_state["token"],
            printer_index=printer_index,
            phase="error",
            message=str(exc),
            error=str(exc),
        )
        return {"error": str(exc)}, 409
    except ConnectionError as exc:
        filament_swap._filament_swap_state_update(
            swap_state["token"],
            printer_index=printer_index,
            phase="error",
            message=str(exc),
            error=str(exc),
        )
        return {"error": str(exc)}, 503

    filament_swap._filament_swap_start_background(
        filament_swap._run_legacy_swap_load, swap_state["token"], printer_index
    )
    current_state = filament_swap._filament_swap_state_get(swap_state["token"], printer_index=printer_index)
    if current_state is None:
        return {
            "status": "ok",
            "message": "Filament changed. Nozzle heater turned off.",
            "pending": False,
            "swap": None,
        }
    return {
        "status": "ok",
        "message": current_state["message"],
        **filament_swap._serialize_filament_swap_state(current_state),
    }


@bp.post("/api/filaments/service/swap/cancel")
def app_api_filament_service_swap_cancel() -> ResponseReturnValue:
    printer_index = runtime._requested_printer_index()
    payload = request.get_json(silent=True) or {}
    swap_state = filament_swap._filament_swap_state_get(printer_index=printer_index)
    if swap_state is None:
        return {"status": "ok", "pending": False, "swap": None}
    provided_token = payload.get("token")
    if provided_token and provided_token != swap_state["token"]:
        return {"error": "Swap token mismatch"}, 409
    printer_index = runtime._service_printer_index(swap_state.get("printer_index", printer_index))
    cancelled_swap = filament_swap._filament_swap_state_clear(swap_state["token"], printer_index=printer_index)
    # Wait for the background worker to notice the cancellation so its final
    # GCode sends cannot interleave with a swap started right after this call.
    with runtime.app.filament_swap_lock:
        swap_thread = runtime.app.filament_swap_threads.get(printer_index)
    if swap_thread is not None:
        if swap_thread.is_alive():
            swap_thread.join(timeout=filament_swap.FILAMENT_SWAP_CANCEL_JOIN_TIMEOUT_S)
        if not swap_thread.is_alive():
            with runtime.app.filament_swap_lock:
                if runtime.app.filament_swap_threads.get(printer_index) is swap_thread:
                    runtime.app.filament_swap_threads.pop(printer_index, None)
    try:
        with runtime.borrow_mqtt(printer_index) as mqtt:
            if mqtt:
                mqtt.send_gcode("M104 S0")
    except Exception as exc:
        log.warning("Filament swap cancel: could not send nozzle cooldown: %s", exc)

    return {
        "status": "ok",
        "message": "Filament swap cancelled.",
        "cancelled_swap": cancelled_swap,
        "gcode": "M104 S0",
        "pending": False,
        "swap": None,
    }
