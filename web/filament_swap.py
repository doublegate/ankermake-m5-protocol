"""Filament service: settings normalisation, the advanced swap command config, hotend limits and
the guided filament swap (state registry, background unload/load workers, heat, motion and
homing waits). The filament routes and the settings routes call into this module.
"""

import json
import logging
import math
import os
import shutil
import subprocess
import threading
import time
from contextlib import suppress
from pathlib import Path

import cli.model
from cli.env import env_float, env_int
from cli.model import merge_dict_defaults
from web import runtime

log = logging.getLogger("web")


def _resolve_filament_service_settings(cfg):
    defaults = cli.model.default_filament_service_config()
    advanced_settings = _load_filament_swap_commands().get("settings") or {}
    for key in tuple(defaults):
        if key in advanced_settings:
            defaults[key] = advanced_settings[key]
    return merge_dict_defaults(
        getattr(cfg, "filament_service", None),
        defaults,
    )


FILAMENT_SERVICE_DEFAULT_LENGTH_MM = 40.0


FILAMENT_SERVICE_SWAP_PRIME_DEFAULT_LENGTH_MM = 10.0


FILAMENT_SERVICE_SWAP_UNLOAD_DEFAULT_LENGTH_MM = 40.0


FILAMENT_SERVICE_SWAP_LOAD_DEFAULT_LENGTH_MM = 120.0


FILAMENT_SERVICE_MAX_LENGTH_MM = 300.0


FILAMENT_SERVICE_FEEDRATE_MM_MIN = 240


FILAMENT_SERVICE_EXTRUDE_FEEDRATE_MM_MIN = 600


FILAMENT_SERVICE_RETRACT_FEEDRATE_MM_MIN = 2000


FILAMENT_SERVICE_SWAP_PRIME_FEEDRATE_MM_MIN = 240


FILAMENT_SERVICE_SWAP_UNLOAD_FEEDRATE_MM_MIN = FILAMENT_SERVICE_RETRACT_FEEDRATE_MM_MIN


FILAMENT_SERVICE_SWAP_LOAD_FEEDRATE_MM_MIN = 240


FILAMENT_SERVICE_SWAP_PARK_X_MM = 0.0


FILAMENT_SERVICE_SWAP_PARK_Y_MM = 230.0


FILAMENT_SERVICE_SWAP_Z_LIFT_MM = 50.0


FILAMENT_SERVICE_SWAP_PARK_FEEDRATE_MM_MIN = 3000


FILAMENT_SERVICE_SWAP_Z_FEEDRATE_MM_MIN = 600


FILAMENT_SERVICE_SWAP_HOME_READY_TEMP_C = env_int("FILAMENT_SWAP_HOME_READY_TEMP_C", 180)


FILAMENT_SERVICE_SWAP_HOME_SETTLE_S = env_float(
    "FILAMENT_SWAP_HOME_PAUSE_S",
    env_float("FILAMENT_SWAP_HOME_SETTLE_S", 70.0),
)


FILAMENT_SERVICE_SWAP_COOLDOWN_DELAY_S = env_float("FILAMENT_SWAP_COOLDOWN_DELAY_S", 0.75)


FILAMENT_SERVICE_SWAP_MOTION_SETTLE_S = env_float("FILAMENT_SWAP_MOTION_SETTLE_S", 1.0)


FILAMENT_SERVICE_SWAP_PARK_MIN_TRAVEL_MM = env_float("FILAMENT_SWAP_PARK_MIN_TRAVEL_MM", 250.0)


FILAMENT_SERVICE_SWAP_MAX_WAIT_S = 180.0


FILAMENT_SERVICE_TARGET_ACK_TIMEOUT_S = env_float("FILAMENT_SERVICE_TARGET_ACK_TIMEOUT_S", 3.0)


FILAMENT_SERVICE_HEAT_TIMEOUT_S = 240.0


FILAMENT_SERVICE_HEAT_POLL_S = 0.5


FILAMENT_SERVICE_HEAT_TOLERANCE_C = 5


FILAMENT_SERVICE_TEMP_MAX_AGE_S = env_float("FILAMENT_SERVICE_TEMP_MAX_AGE_S", 15.0)


FILAMENT_SERVICE_MANUAL_SWAP_DEFAULT_TEMP_C = 180


FILAMENT_SERVICE_MANUAL_SWAP_MIN_TEMP_C = 130


FILAMENT_SWAP_CANCEL_JOIN_TIMEOUT_S = 2.0


_FILAMENT_SWAP_RUNNING_PHASES = frozenset(
    {
        "homing",
        "heating_unload",
        "priming_unload",
        "unloading",
        "heating_load",
        "loading",
        "cooling_down",
    }
)


FILAMENT_SWAP_ADVANCED_CONFIG_NAME = "filament_swap_commands"


FILAMENT_SWAP_ADVANCED_CONFIG_DEFAULT = {
    "version": 1,
    "description": (
        "Advanced filament swap command templates and default settings. Edit only "
        "if you know your printer accepts the replacement G-code. Restart is not required."
    ),
    "settings": {
        "allow_legacy_swap": False,
        "manual_swap_preheat_temp_c": FILAMENT_SERVICE_MANUAL_SWAP_DEFAULT_TEMP_C,
        "quick_move_length_mm": FILAMENT_SERVICE_DEFAULT_LENGTH_MM,
        "swap_prime_length_mm": FILAMENT_SERVICE_SWAP_PRIME_DEFAULT_LENGTH_MM,
        "swap_unload_length_mm": FILAMENT_SERVICE_SWAP_UNLOAD_DEFAULT_LENGTH_MM,
        "swap_load_length_mm": FILAMENT_SERVICE_SWAP_LOAD_DEFAULT_LENGTH_MM,
        "swap_home_pause_s": FILAMENT_SERVICE_SWAP_HOME_SETTLE_S,
        "swap_home_ready_temp_c": FILAMENT_SERVICE_SWAP_HOME_READY_TEMP_C,
        "swap_z_lift_mm": FILAMENT_SERVICE_SWAP_Z_LIFT_MM,
        "swap_z_feedrate_mm_min": FILAMENT_SERVICE_SWAP_Z_FEEDRATE_MM_MIN,
        "swap_prime_feedrate_mm_min": FILAMENT_SERVICE_SWAP_PRIME_FEEDRATE_MM_MIN,
        "swap_unload_feedrate_mm_min": FILAMENT_SERVICE_SWAP_UNLOAD_FEEDRATE_MM_MIN,
        "swap_load_feedrate_mm_min": FILAMENT_SERVICE_SWAP_LOAD_FEEDRATE_MM_MIN,
        "swap_cooldown_delay_s": FILAMENT_SERVICE_SWAP_COOLDOWN_DELAY_S,
    },
    "commands": {
        "set_nozzle_temp": "M104 S{temp_c}",
        "cooldown_nozzle": "M104 S0",
        "home_all": "native:home_z",
        "relative_mode": "G91",
        "z_lift": "G1 Z{z_lift_mm} F{z_feedrate}",
        "wait_for_moves": "M400",
        "absolute_mode": "G90",
        "prime": "M83\nG1 E{prime_length_mm} F{prime_feedrate}\nM400\nM82",
        "unload": "M83\nG1 E-{unload_length_mm} F{unload_feedrate}\nM400\nM82",
        "load": "M83\nG1 E{load_length_mm} F{load_feedrate}\nM400\nM82",
    },
    "available_variables": {
        "set_nozzle_temp": ["temp_c"],
        "z_lift": ["z_lift_mm", "z_feedrate"],
        "prime": ["prime_length_mm", "prime_feedrate"],
        "unload": ["unload_length_mm", "unload_feedrate"],
        "load": ["load_length_mm", "load_feedrate"],
    },
}


def _printer_sn(cfg, printer_index):
    printers = getattr(cfg, "printers", None) or []
    if not (0 <= printer_index < len(printers)):
        return None
    return getattr(printers[printer_index], "sn", None)


def _hotend_all_metal_enabled(cfg, printer_index):
    printer_sn = _printer_sn(cfg, printer_index)
    if not printer_sn:
        return False
    fs_config = merge_dict_defaults(getattr(cfg, "filament_service", None), cli.model.default_filament_service_config())
    per_printer = fs_config.get("per_printer")
    if not isinstance(per_printer, dict):
        return False
    entry = per_printer.get(printer_sn)
    return bool(entry.get("all_metal_hotend")) if isinstance(entry, dict) else False


def _hotend_nozzle_max_c(cfg=None, printer_index=None):
    """Return the nozzle temperature ceiling for the given printer's hotend.

    260C for the stock hotend, 300C if the printer's all_metal_hotend
    per-printer setting is enabled or the model ships with an all-metal
    hotend (M5C). Falls back to the standard (lower, safer) ceiling if the
    printer/config can't be resolved.
    """
    printer_index = runtime._service_printer_index(printer_index)

    def _resolve(cfg):
        if not cfg:
            return cli.model.HOTEND_STANDARD_NOZZLE_MAX_C
        if _hotend_all_metal_enabled(cfg, printer_index):
            return cli.model.HOTEND_ALL_METAL_NOZZLE_MAX_C
        printers = getattr(cfg, "printers", None) or []
        if (
            0 <= printer_index < len(printers)
            and getattr(printers[printer_index], "model", None) in cli.model.ALL_METAL_HOTEND_MODELS
        ):
            return cli.model.HOTEND_ALL_METAL_NOZZLE_MAX_C
        return cli.model.HOTEND_STANDARD_NOZZLE_MAX_C

    if cfg is not None:
        return _resolve(cfg)
    config = runtime.app.config.get("config")
    if not config:
        return cli.model.HOTEND_STANDARD_NOZZLE_MAX_C
    with config.open() as opened_cfg:
        return _resolve(opened_cfg)


def _filament_service_temp(profile, printer_index=None):
    temp = (
        profile.get("nozzle_temp_other_layer")
        or profile.get("nozzle_temp_first_layer")
        or profile.get("nozzle_temp")
        or 0
    )
    try:
        temp = int(temp)
    except (TypeError, ValueError):
        temp = 0
    if temp <= 0:
        raise ValueError("Filament profile has no usable nozzle temperature")
    return max(0, min(temp, _hotend_nozzle_max_c(printer_index=printer_index)))


def _filament_service_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes", "on"}
    return bool(value)


def _filament_service_length(payload, key):
    raw = payload.get(key, FILAMENT_SERVICE_DEFAULT_LENGTH_MM)
    try:
        length_mm = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{key} must be a number") from exc
    if length_mm <= 0:
        raise ValueError(f"{key} must be greater than 0")
    if length_mm > FILAMENT_SERVICE_MAX_LENGTH_MM:
        raise ValueError(f"{key} must be <= {FILAMENT_SERVICE_MAX_LENGTH_MM:g}")
    return round(length_mm, 2)


def _filament_service_setting_length(settings, key, default=FILAMENT_SERVICE_DEFAULT_LENGTH_MM):
    try:
        return _filament_service_length({key: settings.get(key, default)}, key)
    except (AttributeError, ValueError):
        return round(default, 2)


def _filament_service_seconds(payload, key, default=FILAMENT_SERVICE_SWAP_HOME_SETTLE_S):
    raw = payload.get(key, default)
    try:
        seconds = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{key} must be a number") from exc
    if not math.isfinite(seconds):
        raise ValueError(f"{key} must be a finite number")
    if seconds < 0:
        raise ValueError(f"{key} must be >= 0")
    if seconds > FILAMENT_SERVICE_SWAP_MAX_WAIT_S:
        raise ValueError(f"{key} must be <= {FILAMENT_SERVICE_SWAP_MAX_WAIT_S:g}")
    return round(seconds, 2)


def _filament_service_setting_seconds(settings, key, default=FILAMENT_SERVICE_SWAP_HOME_SETTLE_S):
    try:
        return _filament_service_seconds({key: settings.get(key, default)}, key, default=default)
    except (AttributeError, ValueError):
        return round(default, 2)


def _normalize_filament_service_settings(settings, printer_index=None, cfg=None):
    normalized = dict(settings or {})
    normalized["allow_legacy_swap"] = _filament_service_bool(normalized.get("allow_legacy_swap"))
    normalized["manual_swap_preheat_temp_c"] = _filament_service_manual_swap_temp(
        normalized, printer_index=printer_index, cfg=cfg
    )
    normalized["quick_move_length_mm"] = _filament_service_setting_length(normalized, "quick_move_length_mm")
    normalized["swap_prime_length_mm"] = _filament_service_setting_length(
        normalized,
        "swap_prime_length_mm",
        FILAMENT_SERVICE_SWAP_PRIME_DEFAULT_LENGTH_MM,
    )
    normalized["swap_unload_length_mm"] = _filament_service_setting_length(
        normalized,
        "swap_unload_length_mm",
        FILAMENT_SERVICE_SWAP_UNLOAD_DEFAULT_LENGTH_MM,
    )
    normalized["swap_load_length_mm"] = _filament_service_setting_length(
        normalized,
        "swap_load_length_mm",
        FILAMENT_SERVICE_SWAP_LOAD_DEFAULT_LENGTH_MM,
    )
    normalized["swap_home_pause_s"] = _filament_service_setting_seconds(
        normalized,
        "swap_home_pause_s",
        FILAMENT_SERVICE_SWAP_HOME_SETTLE_S,
    )
    return normalized


def _filament_service_profile(payload, key):
    try:
        profile_id = int(payload.get(key))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{key} must be an integer") from exc
    profile = runtime.app.filaments.get(profile_id)
    if profile is None:
        raise LookupError(f"Filament profile {profile_id} not found")
    return profile


def _format_extrusion_mm(length_mm):
    text = f"{length_mm:.2f}".rstrip("0").rstrip(".")
    return text or "0"


def _filament_swap_advanced_config_path(config_manager=None):
    config_manager = config_manager or runtime.app.config.get("config")
    if not config_manager:
        return None
    config_path = getattr(config_manager, "config_path", None)
    if callable(config_path):
        return Path(config_path(FILAMENT_SWAP_ADVANCED_CONFIG_NAME))
    config_root = getattr(config_manager, "config_root", None)
    if config_root:
        return Path(config_root) / f"{FILAMENT_SWAP_ADVANCED_CONFIG_NAME}.json"
    return None


def _default_filament_swap_commands():
    return json.loads(json.dumps(FILAMENT_SWAP_ADVANCED_CONFIG_DEFAULT))


def _coerce_filament_swap_command(value):
    if isinstance(value, list):
        return "\n".join(str(item) for item in value if str(item).strip())
    return str(value or "")


def _coerce_filament_swap_setting(value, default):
    if isinstance(default, bool):
        return _filament_service_bool(value)
    if isinstance(default, int) and not isinstance(default, bool):
        return int(float(value))
    if isinstance(default, float):
        return float(value)
    return value


def _merge_filament_swap_advanced_config(loaded):
    defaults = _default_filament_swap_commands()
    if not isinstance(loaded, dict):
        return defaults, True

    merged = dict(loaded)
    changed = False
    for key, value in defaults.items():
        if key not in merged:
            merged[key] = value
            changed = True

    commands = dict(defaults.get("commands") or {})
    user_commands = loaded.get("commands") or {}
    if isinstance(user_commands, dict):
        for key, value in user_commands.items():
            coerced = _coerce_filament_swap_command(value)
            if key == "home_all" and coerced.strip().lower() in {"native:home_all", "native:all", "native:home_all "}:
                coerced = "native:home_z"
                changed = True
            commands[str(key)] = coerced
    else:
        changed = True
    if merged.get("commands") != commands:
        changed = True
    merged["commands"] = commands

    settings = dict(defaults.get("settings") or {})
    user_settings = loaded.get("settings") or {}
    if isinstance(user_settings, dict):
        for key, value in user_settings.items():
            key = str(key)
            if key in settings:
                try:
                    settings[key] = _coerce_filament_swap_setting(value, settings[key])
                except (TypeError, ValueError):
                    log.warning("Invalid filament swap advanced setting '%s'; using default", key)
                    changed = True
            else:
                settings[key] = value
    else:
        changed = True
    if merged.get("settings") != settings:
        changed = True
    merged["settings"] = settings

    return merged, changed


def _ensure_filament_swap_advanced_config():
    path = _filament_swap_advanced_config_path()
    defaults = _default_filament_swap_commands()
    if path is None:
        return defaults, None, False
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(json.dumps(defaults, indent=2) + "\n", encoding="utf-8")
        with suppress(OSError):
            path.chmod(0o600)
        return defaults, path, True
    loaded = _load_filament_swap_commands()
    try:
        raw_loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raw_loaded = None
    _, changed = _merge_filament_swap_advanced_config(raw_loaded)
    if changed:
        try:
            path.write_text(json.dumps(loaded, indent=2) + "\n", encoding="utf-8")
        except OSError as exc:
            log.warning("Could not update filament swap command config defaults: %s", exc)
    return loaded, path, False


def _load_filament_swap_commands():
    path = _filament_swap_advanced_config_path()
    defaults = _default_filament_swap_commands()
    if path is None or not path.exists():
        return defaults
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("Could not load filament swap command config; using defaults: %s", exc)
        return defaults
    merged, _ = _merge_filament_swap_advanced_config(loaded)
    return merged


def _filament_swap_advanced_settings():
    settings = _load_filament_swap_commands().get("settings") or {}
    return settings if isinstance(settings, dict) else {}


def _filament_swap_advanced_number(key, default, minimum=None, maximum=None, integer=False):
    raw = _filament_swap_advanced_settings().get(key, default)
    try:
        value = int(float(raw)) if integer else float(raw)
    except (TypeError, ValueError):
        log.warning("Invalid filament swap advanced setting '%s'; using default", key)
        value = default
    if minimum is not None and value < minimum:
        log.warning("Filament swap advanced setting '%s' is below minimum; using default", key)
        value = default
    if maximum is not None and value > maximum:
        log.warning("Filament swap advanced setting '%s' is above maximum; using default", key)
        value = default
    return value


def _filament_swap_command_template(command_name):
    commands = _load_filament_swap_commands().get("commands") or {}
    default_commands = FILAMENT_SWAP_ADVANCED_CONFIG_DEFAULT["commands"]
    return _coerce_filament_swap_command(commands.get(command_name, default_commands.get(command_name, "")))


def _format_filament_swap_command(command_name, required=False, **values):
    template = _filament_swap_command_template(command_name)
    if not template.strip():
        if not required:
            return ""
        template = FILAMENT_SWAP_ADVANCED_CONFIG_DEFAULT["commands"].get(command_name, "")
        if not template.strip():
            return ""
    try:
        return template.format(**values)
    except (KeyError, IndexError, ValueError) as exc:
        log.warning("Invalid filament swap command template '%s': %s; using default", command_name, exc)
        default_template = FILAMENT_SWAP_ADVANCED_CONFIG_DEFAULT["commands"].get(command_name, "")
        return default_template.format(**values)


def _open_file_with_default_app(path):
    path = Path(path)
    if os.name == "nt" and hasattr(os, "startfile"):
        os.startfile(str(path))  # type: ignore[attr-defined]  # noqa: S606 -- opens a local file the user asked to open, with the OS handler
        return True
    opener = shutil.which("xdg-open") or shutil.which("open")
    if not opener:
        return False
    subprocess.Popen([opener, str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa: S603 -- argument list, no shell: xdg-open/open and a local path
    return True


def _build_filament_move_gcode(delta_mm, feedrate_mm_min=FILAMENT_SERVICE_FEEDRATE_MM_MIN):
    extrusion = _format_extrusion_mm(delta_mm)
    return "\n".join(
        [
            "M83",
            f"G1 E{extrusion} F{int(feedrate_mm_min)}",
            "M400",
            "M82",
        ]
    )


def _build_filament_swap_z_lift_gcode(
    z_lift_mm=FILAMENT_SERVICE_SWAP_Z_LIFT_MM,
    z_feedrate_mm_min=FILAMENT_SERVICE_SWAP_Z_FEEDRATE_MM_MIN,
):
    return _format_filament_swap_command(
        "z_lift",
        z_lift_mm=_format_extrusion_mm(z_lift_mm),
        z_feedrate=int(z_feedrate_mm_min),
    )


def _serialize_filament_swap_state(state):
    if not state:
        return {"pending": False, "swap": None}
    home_pause_until = state.get("home_pause_until")
    home_pause_remaining_s = None
    if home_pause_until:
        try:
            home_pause_remaining_s = max(0, round(float(home_pause_until) - time.time(), 1))
        except (TypeError, ValueError):
            home_pause_until = None
    return {
        "pending": True,
        "swap": {
            "token": state["token"],
            "created_at": state["created_at"],
            "printer_index": runtime._service_printer_index(state.get("printer_index")),
            "mode": state.get("mode", "legacy"),
            "phase": state.get("phase", "await_manual_swap"),
            "message": state.get("message"),
            "error": state.get("error"),
            "unload_profile_id": state["unload_profile_id"],
            "unload_profile_name": state["unload_profile_name"],
            "load_profile_id": state["load_profile_id"],
            "load_profile_name": state["load_profile_name"],
            "unload_temp_c": state["unload_temp_c"],
            "load_temp_c": state["load_temp_c"],
            "prime_length_mm": state.get("prime_length_mm"),
            "unload_length_mm": state["unload_length_mm"],
            "load_length_mm": state["load_length_mm"],
            "z_lift_mm": state.get("z_lift_mm"),
            "park_x_mm": state.get("park_x_mm"),
            "park_y_mm": state.get("park_y_mm"),
            "home_pause_s": state.get("home_pause_s"),
            "home_pause_started_at": state.get("home_pause_started_at"),
            "home_pause_until": home_pause_until,
            "home_pause_remaining_s": home_pause_remaining_s,
            "manual_swap_preheat_temp_c": state.get("manual_swap_preheat_temp_c"),
        },
    }


def _filament_swap_states_locked():
    states = runtime.app.filament_swap_state
    if states is None:
        runtime.app.filament_swap_state = {}
        return runtime.app.filament_swap_state

    if isinstance(states, dict) and "token" in states:
        printer_index = runtime._service_printer_index(states.get("printer_index"))
        states["printer_index"] = printer_index
        runtime.app.filament_swap_state = {printer_index: states}
        return runtime.app.filament_swap_state

    if not isinstance(states, dict):
        runtime.app.filament_swap_state = {}
        return runtime.app.filament_swap_state

    normalized = {}
    changed = False
    for raw_printer_index, state in list(states.items()):
        if not isinstance(state, dict):
            changed = True
            continue
        printer_index = runtime._service_printer_index(raw_printer_index)
        state["printer_index"] = printer_index
        normalized[printer_index] = state
        changed = changed or printer_index != raw_printer_index

    if changed:
        runtime.app.filament_swap_state = normalized
        return runtime.app.filament_swap_state
    return states


def _filament_swap_state_by_token_locked(states, token, printer_index=None):
    if token is None:
        return None, None

    if printer_index is not None:
        resolved_index = runtime._service_printer_index(printer_index)
        state = states.get(resolved_index)
        if state is not None and state.get("token") == token:
            return resolved_index, state
        return None, None

    for resolved_index, state in states.items():
        if state is not None and state.get("token") == token:
            return resolved_index, state
    return None, None


def _filament_swap_state_get(token=None, printer_index=None):
    with runtime.app.filament_swap_lock:
        states = _filament_swap_states_locked()
        if token is not None:
            _, state = _filament_swap_state_by_token_locked(states, token, printer_index=printer_index)
            return dict(state) if state is not None else None

        state = states.get(runtime._service_printer_index(printer_index))
        if state is None:
            return None
        return dict(state)


def _filament_swap_state_set_if_absent(state):
    with runtime.app.filament_swap_lock:
        states = _filament_swap_states_locked()
        state = dict(state)
        printer_index = runtime._service_printer_index(state.get("printer_index"))
        if states.get(printer_index) is not None:
            return None
        thread = runtime.app.filament_swap_threads.get(printer_index)
        if thread is not None and thread.is_alive():
            return None
        state["printer_index"] = printer_index
        states[printer_index] = state
        return dict(state)


def _filament_swap_state_update(token, printer_index=None, **updates):
    with runtime.app.filament_swap_lock:
        states = _filament_swap_states_locked()
        _, state = _filament_swap_state_by_token_locked(states, token, printer_index=printer_index)
        if state is None:
            return None
        if updates.get("phase") != "homing":
            updates.setdefault("home_pause_started_at", None)
            updates.setdefault("home_pause_until", None)
        state.update(updates)
        return dict(state)


def _filament_swap_state_clear(token=None, printer_index=None):
    with runtime.app.filament_swap_lock:
        states = _filament_swap_states_locked()
        if token is not None:
            resolved_index, state = _filament_swap_state_by_token_locked(
                states,
                token,
                printer_index=printer_index,
            )
        else:
            resolved_index = runtime._service_printer_index(printer_index)
            state = states.get(resolved_index)
        if state is None:
            return None
        states.pop(resolved_index, None)
        return dict(state)


def _filament_swap_claim_stage(token, printer_index=None, **updates):
    """Atomically move a swap out of a waiting phase into a running one.

    Returns the updated state, or None when the swap is gone, a stage is
    already running, or a previous worker thread is still alive. Doing the
    check and the update under one lock keeps two concurrent confirms from
    both starting a load worker.
    """
    with runtime.app.filament_swap_lock:
        states = _filament_swap_states_locked()
        resolved_index, state = _filament_swap_state_by_token_locked(
            states,
            token,
            printer_index=printer_index,
        )
        if state is None or state.get("phase") in _FILAMENT_SWAP_RUNNING_PHASES:
            return None
        thread = runtime.app.filament_swap_threads.get(resolved_index)
        if thread is not None and thread.is_alive():
            return None
        if updates.get("phase") != "homing":
            updates.setdefault("home_pause_started_at", None)
            updates.setdefault("home_pause_until", None)
        state.update(updates)
        return dict(state)


def _filament_swap_cooldown(printer_index):
    """Best-effort nozzle heater off; used on every non-success worker exit."""
    try:
        with runtime.borrow_mqtt(printer_index) as mqtt:
            if mqtt:
                mqtt.send_gcode(_format_filament_swap_command("cooldown_nozzle", required=True))
    except Exception as exc:
        log.warning("Filament swap: could not send nozzle cooldown: %s", exc)


def _filament_swap_start_background(target, token, printer_index):
    thread = threading.Thread(target=target, args=(token,), daemon=True)
    # Register before start so a cancel or a new start never misses a live worker.
    with runtime.app.filament_swap_lock:
        runtime.app.filament_swap_threads[runtime._service_printer_index(printer_index)] = thread
    thread.start()
    return thread


def _send_filament_service_gcode(gcode, printer_index=None):
    with runtime.borrow_mqtt(printer_index) as mqtt:
        if not mqtt:
            raise ConnectionError("MQTT service unavailable")
        if mqtt.is_printing:
            raise RuntimeError("Filament service commands are blocked while a print is active")
        mqtt.send_gcode(gcode)


def _assert_filament_service_ready(mqtt):
    if not mqtt:
        raise ConnectionError("MQTT service unavailable")
    if mqtt.is_printing:
        raise RuntimeError("Filament service commands are blocked while a print is active")


class _FilamentSwapCancelled(Exception):
    pass


def _wait_for_filament_swap_delay(delay_s, should_continue=None):
    deadline = time.monotonic() + max(0.0, float(delay_s or 0.0))
    while time.monotonic() < deadline:
        if should_continue is not None and not should_continue():
            raise _FilamentSwapCancelled()
        time.sleep(min(0.25, max(0.0, deadline - time.monotonic())))


def _wait_for_filament_swap_home(should_continue=None, pause_s=None):
    delay_s = FILAMENT_SERVICE_SWAP_HOME_SETTLE_S if pause_s is None else pause_s
    _wait_for_filament_swap_delay(delay_s, should_continue=should_continue)


def _filament_swap_motion_wait_s(length_mm, feedrate_mm_min):
    try:
        length = abs(float(length_mm))
        feedrate = max(1.0, float(feedrate_mm_min))
    except (TypeError, ValueError):
        return FILAMENT_SERVICE_SWAP_MOTION_SETTLE_S
    return max(0.5, (length / feedrate * 60.0) + FILAMENT_SERVICE_SWAP_MOTION_SETTLE_S)


def _wait_for_filament_swap_motion(length_mm, feedrate_mm_min, should_continue=None):
    _wait_for_filament_swap_delay(
        _filament_swap_motion_wait_s(length_mm, feedrate_mm_min),
        should_continue=should_continue,
    )


def _wait_for_filament_swap_z_lift(
    z_lift_mm,
    z_feedrate_mm_min=FILAMENT_SERVICE_SWAP_Z_FEEDRATE_MM_MIN,
    should_continue=None,
):
    try:
        z_seconds = abs(float(z_lift_mm)) / max(1.0, float(z_feedrate_mm_min)) * 60.0
    except (TypeError, ValueError):
        z_seconds = 0.0
    _wait_for_filament_swap_delay(
        z_seconds + FILAMENT_SERVICE_SWAP_MOTION_SETTLE_S,
        should_continue=should_continue,
    )


def _send_filament_swap_z_lift(
    mqtt,
    z_lift_mm,
    z_feedrate_mm_min=FILAMENT_SERVICE_SWAP_Z_FEEDRATE_MM_MIN,
    should_continue=None,
):
    for command_name in ("relative_mode", "z_lift", "wait_for_moves", "absolute_mode"):
        if command_name == "z_lift":
            gcode = _build_filament_swap_z_lift_gcode(z_lift_mm, z_feedrate_mm_min)
        else:
            gcode = _format_filament_swap_command(command_name)
        if gcode.strip():
            mqtt.send_gcode(gcode)
    _wait_for_filament_swap_z_lift(
        z_lift_mm,
        z_feedrate_mm_min=z_feedrate_mm_min,
        should_continue=should_continue,
    )


def _send_filament_swap_home_all(mqtt, should_continue=None, pause_s=None):
    home_command = _format_filament_swap_command("home_all").strip()
    native_prefix = "native:"
    if home_command.lower().startswith(native_prefix):
        axis = home_command[len(native_prefix) :].strip().lower()
        axis = axis.removeprefix("home_") or "all"
        send_home = getattr(mqtt, "send_home", None)
        if callable(send_home):
            send_home(axis)
        else:
            mqtt.send_gcode("G28")
    elif home_command:
        mqtt.send_gcode(home_command)
    else:
        mqtt.send_gcode("G28")
    _wait_for_filament_swap_home(should_continue=should_continue, pause_s=pause_s)


def _wait_for_filament_service_nozzle(
    mqtt, target_temp_c, should_continue=None, tolerance_c=FILAMENT_SERVICE_HEAT_TOLERANCE_C
):
    deadline = time.monotonic() + FILAMENT_SERVICE_HEAT_TIMEOUT_S
    next_query = 0.0
    last_temp = mqtt.nozzle_temp
    target_ready = int(target_temp_c) - max(0, int(tolerance_c))
    require_fresh_temp = hasattr(mqtt, "nozzle_temp_updated_at")

    while time.monotonic() < deadline:
        if should_continue is not None and not should_continue():
            raise _FilamentSwapCancelled()
        now = time.monotonic()
        if now >= next_query:
            request_status = getattr(mqtt, "request_status", None)
            if callable(request_status):
                request_status()
            next_query = now + 2.0

        current_temp = mqtt.nozzle_temp
        if current_temp is not None:
            last_temp = current_temp
            temp_updated_at = getattr(mqtt, "nozzle_temp_updated_at", 0.0)
            fresh_enough = (
                not require_fresh_temp
                or not temp_updated_at
                or time.time() - temp_updated_at <= FILAMENT_SERVICE_TEMP_MAX_AGE_S
            )
            if current_temp >= target_ready and fresh_enough:
                return current_temp

        time.sleep(FILAMENT_SERVICE_HEAT_POLL_S)

    raise TimeoutError(
        f"Nozzle did not reach {int(target_temp_c)}°C within {int(FILAMENT_SERVICE_HEAT_TIMEOUT_S)}s "
        f"(last seen: {last_temp if last_temp is not None else 'unknown'}°C)"
    )


def _wait_for_filament_service_nozzle_target(mqtt, target_temp_c, should_continue=None):
    if not hasattr(mqtt, "nozzle_temp_target"):
        _wait_for_filament_swap_delay(0.25, should_continue=should_continue)
        return None

    target_temp_c = int(target_temp_c)
    deadline = time.monotonic() + FILAMENT_SERVICE_TARGET_ACK_TIMEOUT_S
    next_query = 0.0
    last_target = getattr(mqtt, "nozzle_temp_target", None)

    while time.monotonic() < deadline:
        if should_continue is not None and not should_continue():
            raise _FilamentSwapCancelled()

        now = time.monotonic()
        if now >= next_query:
            request_status = getattr(mqtt, "request_status", None)
            if callable(request_status):
                request_status()
            next_query = now + 0.5

        current_target = getattr(mqtt, "nozzle_temp_target", None)
        if current_target is not None:
            last_target = current_target
            try:
                if round(float(current_target)) == target_temp_c:
                    return current_target
            except (TypeError, ValueError):
                pass

        time.sleep(0.25)

    log.warning(
        "Filament swap: nozzle target %sC was not observed during swap (last target: %s); continuing",
        target_temp_c,
        last_target if last_target is not None else "unknown",
    )
    return last_target


def _filament_service_nozzle_target_matches(observed_target, target_temp_c):
    if observed_target is None:
        return False
    try:
        return round(float(observed_target)) == int(target_temp_c)
    except (TypeError, ValueError):
        return False


def _send_filament_service_nozzle_target(mqtt, target_temp_c, should_continue=None, attempts=3):
    target_temp_c = int(target_temp_c)
    last_target = None
    can_observe_target = hasattr(mqtt, "nozzle_temp_target")
    for _ in range(max(1, int(attempts))):
        if should_continue is not None and not should_continue():
            raise _FilamentSwapCancelled()
        mqtt.send_gcode(_format_filament_swap_command("set_nozzle_temp", required=True, temp_c=target_temp_c))
        last_target = _wait_for_filament_service_nozzle_target(
            mqtt,
            target_temp_c,
            should_continue=should_continue,
        )
        if not can_observe_target or _filament_service_nozzle_target_matches(last_target, target_temp_c):
            return last_target
        _wait_for_filament_swap_delay(0.75, should_continue=should_continue)
    return last_target


def _filament_service_manual_swap_temp(settings, printer_index=None, cfg=None):
    raw_temp = settings.get("manual_swap_preheat_temp_c", FILAMENT_SERVICE_MANUAL_SWAP_DEFAULT_TEMP_C)
    try:
        temp_c = int(raw_temp)
    except (TypeError, ValueError):
        temp_c = FILAMENT_SERVICE_MANUAL_SWAP_DEFAULT_TEMP_C
    return max(
        FILAMENT_SERVICE_MANUAL_SWAP_MIN_TEMP_C, min(_hotend_nozzle_max_c(cfg, printer_index=printer_index), temp_c)
    )


def _run_legacy_swap_unload(token):
    state = _filament_swap_state_get(token)
    if not state:
        return

    printer_index = runtime._service_printer_index(state.get("printer_index"))

    def should_continue():
        return _filament_swap_state_get(token, printer_index=printer_index) is not None

    def ensure_continue():
        if not should_continue():
            raise _FilamentSwapCancelled()

    try:
        prime_length_mm = state.get("prime_length_mm", FILAMENT_SERVICE_SWAP_PRIME_DEFAULT_LENGTH_MM)
        unload_length_mm = state["unload_length_mm"]
        prime_feedrate_mm_min = state.get(
            "prime_feedrate_mm_min",
            FILAMENT_SERVICE_SWAP_PRIME_FEEDRATE_MM_MIN,
        )
        unload_feedrate_mm_min = state.get(
            "unload_feedrate_mm_min",
            FILAMENT_SERVICE_SWAP_UNLOAD_FEEDRATE_MM_MIN,
        )
        home_pause_s = state.get("home_pause_s", FILAMENT_SERVICE_SWAP_HOME_SETTLE_S)
        prime_gcode = _format_filament_swap_command(
            "prime",
            prime_length_mm=_format_extrusion_mm(prime_length_mm),
            prime_feedrate=int(prime_feedrate_mm_min),
        )
        unload_gcode = _format_filament_swap_command(
            "unload",
            unload_length_mm=_format_extrusion_mm(unload_length_mm),
            unload_feedrate=int(unload_feedrate_mm_min),
        )
        home_preheat_temp_c = min(
            int(state["unload_temp_c"]),
            int(state.get("manual_swap_preheat_temp_c") or FILAMENT_SERVICE_SWAP_HOME_READY_TEMP_C),
        )
        home_ready_temp_c = home_preheat_temp_c
        with runtime.borrow_mqtt(printer_index) as mqtt:
            _assert_filament_service_ready(mqtt)

            _filament_swap_state_update(
                token,
                printer_index=printer_index,
                phase="heating_unload",
                message=f"Heating nozzle to {home_preheat_temp_c}°C before homing...",
                error=None,
            )
            mqtt.send_gcode(_format_filament_swap_command("set_nozzle_temp", required=True, temp_c=home_preheat_temp_c))
            _wait_for_filament_service_nozzle(
                mqtt,
                home_ready_temp_c,
                should_continue=should_continue,
                tolerance_c=0,
            )
            ensure_continue()

            _filament_swap_state_update(
                token,
                printer_index=printer_index,
                phase="heating_unload",
                message=f"Setting nozzle target to {state['unload_temp_c']}C for unload...",
                error=None,
            )
            _send_filament_service_nozzle_target(
                mqtt,
                state["unload_temp_c"],
                should_continue=should_continue,
            )
            ensure_continue()

            home_pause_started_at = time.time()
            _filament_swap_state_update(
                token,
                printer_index=printer_index,
                phase="homing",
                message=(f"Homing all axes before filament swap. Waiting {home_pause_s:g}s before raising Z."),
                home_pause_started_at=home_pause_started_at,
                home_pause_until=home_pause_started_at + max(0.0, float(home_pause_s or 0.0)),
                error=None,
            )
            _send_filament_swap_home_all(mqtt, should_continue=should_continue, pause_s=home_pause_s)
            ensure_continue()

            _filament_swap_state_update(
                token,
                printer_index=printer_index,
                phase="heating_unload",
                message=f"Reapplying nozzle target {state['unload_temp_c']}C after homing...",
                error=None,
            )
            _send_filament_service_nozzle_target(
                mqtt,
                state["unload_temp_c"],
                should_continue=should_continue,
            )
            ensure_continue()

            _filament_swap_state_update(
                token,
                printer_index=printer_index,
                phase="homing",
                message=(f"Raising Z {state.get('z_lift_mm', FILAMENT_SERVICE_SWAP_Z_LIFT_MM)} mm..."),
                home_pause_started_at=None,
                home_pause_until=None,
                error=None,
            )
            _send_filament_swap_z_lift(
                mqtt,
                state.get("z_lift_mm", FILAMENT_SERVICE_SWAP_Z_LIFT_MM),
                z_feedrate_mm_min=state.get("z_feedrate_mm_min", FILAMENT_SERVICE_SWAP_Z_FEEDRATE_MM_MIN),
                should_continue=should_continue,
            )
            ensure_continue()

            _send_filament_service_nozzle_target(
                mqtt,
                state["unload_temp_c"],
                should_continue=should_continue,
            )
            ensure_continue()

            _filament_swap_state_update(
                token,
                printer_index=printer_index,
                phase="heating_unload",
                message=f"Waiting for nozzle to reach {state['unload_temp_c']}°C for unload...",
                error=None,
            )
            _wait_for_filament_service_nozzle(
                mqtt,
                state["unload_temp_c"],
                should_continue=should_continue,
            )
            ensure_continue()

            _filament_swap_state_update(
                token,
                printer_index=printer_index,
                phase="priming_unload",
                message=(f"Extruding {prime_length_mm} mm before unloading {state['unload_profile_name']}..."),
                error=None,
            )
            mqtt.send_gcode(prime_gcode)
            _wait_for_filament_swap_motion(
                prime_length_mm,
                prime_feedrate_mm_min,
                should_continue=should_continue,
            )
            ensure_continue()

            _filament_swap_state_update(
                token,
                printer_index=printer_index,
                phase="unloading",
                message=f"Retracting {unload_length_mm} mm for {state['unload_profile_name']}...",
                error=None,
            )
            mqtt.send_gcode(unload_gcode)
            _wait_for_filament_swap_motion(
                unload_length_mm,
                unload_feedrate_mm_min,
                should_continue=should_continue,
            )
            ensure_continue()

        _filament_swap_state_update(
            token,
            printer_index=printer_index,
            phase="await_manual_swap",
            message=(
                "Unload finished. Replace the filament, feed the new filament into the extruder, "
                "then click Continue to load and purge."
            ),
            error=None,
        )
    except _FilamentSwapCancelled:
        _filament_swap_state_clear(token, printer_index=printer_index)
        # The cancel route also cools down, but only after a bounded join; the
        # worker's own last command must never leave the heater on.
        _filament_swap_cooldown(printer_index)
    except (RuntimeError, TimeoutError, ConnectionError) as exc:
        _filament_swap_state_update(
            token,
            printer_index=printer_index,
            phase="error",
            message=f"Automatic unload failed: {exc}",
            error=str(exc),
        )
        _filament_swap_cooldown(printer_index)
    except Exception as exc:
        log.exception("Filament swap unload worker crashed unexpectedly")
        _filament_swap_state_update(
            token,
            printer_index=printer_index,
            phase="error",
            message=f"Automatic unload failed: {exc}",
            error=str(exc),
        )
        _filament_swap_cooldown(printer_index)


def _run_legacy_swap_load(token):
    state = _filament_swap_state_get(token)
    if not state:
        return

    printer_index = runtime._service_printer_index(state.get("printer_index"))

    def should_continue():
        return _filament_swap_state_get(token, printer_index=printer_index) is not None

    def ensure_continue():
        if not should_continue():
            raise _FilamentSwapCancelled()

    try:
        load_length_mm = state["load_length_mm"]
        load_feedrate_mm_min = state.get("load_feedrate_mm_min", FILAMENT_SERVICE_FEEDRATE_MM_MIN)
        load_gcode = _format_filament_swap_command(
            "load",
            load_length_mm=_format_extrusion_mm(load_length_mm),
            load_feedrate=int(load_feedrate_mm_min),
        )
        purge_started = False
        with runtime.borrow_mqtt(printer_index) as mqtt:
            _assert_filament_service_ready(mqtt)
            _filament_swap_state_update(
                token,
                printer_index=printer_index,
                phase="heating_load",
                message=f"Heating nozzle to {state['load_temp_c']}°C for load / purge...",
                error=None,
            )
            _send_filament_service_nozzle_target(
                mqtt,
                state["load_temp_c"],
                should_continue=should_continue,
            )
            _wait_for_filament_service_nozzle(
                mqtt,
                state["load_temp_c"],
                should_continue=should_continue,
            )
            ensure_continue()

            _filament_swap_state_update(
                token,
                printer_index=printer_index,
                phase="loading",
                message=(f"Loading / purging {state['load_profile_name']} ({load_length_mm} mm)..."),
                error=None,
            )
            try:
                mqtt.send_gcode(load_gcode)
                purge_started = True
                _wait_for_filament_swap_motion(
                    load_length_mm,
                    load_feedrate_mm_min,
                    should_continue=should_continue,
                )
                ensure_continue()
            finally:
                if purge_started:
                    _filament_swap_state_update(
                        token,
                        printer_index=printer_index,
                        phase="cooling_down",
                        message="Load / purge finished. Sending nozzle cooldown...",
                        error=None,
                    )
                    _wait_for_filament_swap_delay(
                        state.get("cooldown_delay_s", FILAMENT_SERVICE_SWAP_COOLDOWN_DELAY_S),
                        should_continue=None,
                    )
                    mqtt.send_gcode(_format_filament_swap_command("cooldown_nozzle", required=True))

        _filament_swap_state_clear(token, printer_index=printer_index)
    except _FilamentSwapCancelled:
        _filament_swap_state_clear(token, printer_index=printer_index)
        # The cancel route also cools down, but only after a bounded join; the
        # worker's own last command must never leave the heater on.
        _filament_swap_cooldown(printer_index)
    except (RuntimeError, TimeoutError, ConnectionError) as exc:
        _filament_swap_state_update(
            token,
            printer_index=printer_index,
            phase="error",
            message=f"Automatic load / purge failed: {exc}",
            error=str(exc),
        )
        _filament_swap_cooldown(printer_index)
    except Exception as exc:
        log.exception("Filament swap load worker crashed unexpectedly")
        _filament_swap_state_update(
            token,
            printer_index=printer_index,
            phase="error",
            message=f"Automatic load / purge failed: {exc}",
            error=str(exc),
        )
        _filament_swap_cooldown(printer_index)
