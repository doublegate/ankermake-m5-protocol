"""POST /api/filaments/service/swap/start: answers and stored swap state (pinned for T-07.6-02).

Recorded from the route before its parameter handling moved into helpers: the manual and the
guided (legacy) start with settings and with request overrides, each refusal, and the errors
from the printer that must clear the swap again.
"""

from types import SimpleNamespace

import pytest
from test_filament_api import API_KEY, _install_state, _restore_state

import web as web_module
from web import app

VOLATILE = ("token", "created_at")


def _mqtt(sent, **extra):
    return SimpleNamespace(is_printing=False, nozzle_temp=150, send_gcode=sent.append, **extra)


def _start(tmp_path, monkeypatch, *, settings=None, payload=None, mqtt=None, profiles=False, no_config=False):
    sent = []
    started = []
    mqtt = mqtt if mqtt is not None else _mqtt(sent)
    monkeypatch.setattr(
        web_module.filament_swap,
        "_filament_swap_start_background",
        lambda target, token, index: started.append(target.__name__) or SimpleNamespace(),
    )
    state = _install_state(tmp_path, mqtt)
    try:
        app.config["config"].cfg.filament_service.update(settings or {})
        payload = dict(payload or {})
        if profiles:
            unload = app.filaments.create({"name": "PLA Black", "nozzle_temp_other_layer": 220})
            load = app.filaments.create({"name": "PETG White", "nozzle_temp_other_layer": 240})
            payload.setdefault("unload_profile_id", unload["id"])
            payload.setdefault("load_profile_id", load["id"])
        if no_config:
            app.config["config"].cfg = None
        resp = app.test_client().post("/api/filaments/service/swap/start", json=payload, headers={"X-Api-Key": API_KEY})
        stored = {k: v for k, v in (app.filament_swap_state.get(0) or {}).items() if k not in VOLATILE}
    finally:
        _restore_state(*state)
    body = resp.get_json()
    if body.get("swap"):
        body["swap"] = {k: v for k, v in body["swap"].items() if k not in VOLATILE}
    return resp.status_code, body, stored, sent, started


CASES = {
    "manual-default": {},
    "manual-temp-override": {"payload": {"manual_swap_preheat_temp_c": 205}},
    "legacy-from-settings": {
        "settings": {
            "allow_legacy_swap": True,
            "swap_prime_length_mm": 10,
            "swap_unload_length_mm": 55,
            "swap_load_length_mm": 65,
        },
        "profiles": True,
    },
    "legacy-from-request": {
        "payload": {"allow_legacy_swap": True, "prime_length_mm": 7, "home_pause_s": 3},
        "profiles": True,
    },
    "legacy-turned-off-by-request": {"settings": {"allow_legacy_swap": True}, "payload": {"allow_legacy_swap": False}},
    "legacy-bad-length": {"payload": {"allow_legacy_swap": True, "unload_length_mm": "far"}, "profiles": True},
    "legacy-unknown-profile": {
        "payload": {"allow_legacy_swap": True, "unload_profile_id": 999, "load_profile_id": 998}
    },
    "no-config": {"no_config": True},
}


@pytest.mark.parametrize("case", list(CASES))
def test_swap_start(tmp_path, monkeypatch, case):
    status, body, stored, sent, started = _start(tmp_path, monkeypatch, **CASES[case])
    assert (status, body, stored, sent, started) == EXPECTED[case]


@pytest.mark.parametrize(
    "error, status",
    [(RuntimeError("busy"), 409), (TimeoutError("slow"), 504), (ConnectionError("gone"), 503)],
)
def test_a_printer_error_clears_the_swap(tmp_path, monkeypatch, error, status):
    def fail(gcode):
        raise error

    mqtt = SimpleNamespace(is_printing=False, nozzle_temp=150, send_gcode=fail)
    got_status, body, stored, _sent, _started = _start(tmp_path, monkeypatch, mqtt=mqtt)
    assert (got_status, body, stored) == (status, {"error": str(error)}, {})


def test_a_busy_printer_refuses_the_swap(tmp_path, monkeypatch):
    mqtt = SimpleNamespace(is_printing=True, nozzle_temp=150, send_gcode=lambda gcode: None)
    status, body, stored, _sent, _started = _start(tmp_path, monkeypatch, mqtt=mqtt)
    assert (status, body, stored) == (
        409,
        {"error": "Filament service commands are blocked while a print is active"},
        {},
    )


# Recorded from the route before T-07.6-02: (status, answer, stored state, G-code sent, workers started).
EXPECTED: dict = {
    "manual-default": (
        200,
        {
            "gcode": "M104 S180",
            "message": "Recommended method enabled: preheating nozzle to 180°C. Release the "
            "extruder lever, remove the filament manually, insert the new filament, then "
            "confirm. Use Quick Extrude afterward if you need to purge.",
            "pending": True,
            "status": "ok",
            "swap": {
                "error": None,
                "home_pause_remaining_s": None,
                "home_pause_s": 70.0,
                "home_pause_started_at": None,
                "home_pause_until": None,
                "load_length_mm": 0.0,
                "load_profile_id": None,
                "load_profile_name": None,
                "load_temp_c": 180,
                "manual_swap_preheat_temp_c": 180,
                "message": "Recommended method enabled: preheating nozzle to 180°C. Release "
                "the extruder lever, remove the filament manually, insert the new "
                "filament, then confirm. Use Quick Extrude afterward if you need to "
                "purge.",
                "mode": "manual",
                "park_x_mm": 0.0,
                "park_y_mm": 230.0,
                "phase": "await_manual_swap",
                "prime_length_mm": 10.0,
                "printer_index": 0,
                "unload_length_mm": 0.0,
                "unload_profile_id": None,
                "unload_profile_name": None,
                "unload_temp_c": 180,
                "z_lift_mm": 50.0,
            },
        },
        {
            "printer_index": 0,
            "mode": "manual",
            "phase": "await_manual_swap",
            "message": "Recommended method enabled: preheating nozzle to 180°C. Release the "
            "extruder lever, remove the filament manually, insert the new filament, then "
            "confirm. Use Quick Extrude afterward if you need to purge.",
            "error": None,
            "unload_profile_id": None,
            "unload_profile_name": None,
            "load_profile_id": None,
            "load_profile_name": None,
            "unload_temp_c": 180,
            "load_temp_c": 180,
            "prime_length_mm": 10.0,
            "unload_length_mm": 0.0,
            "load_length_mm": 0.0,
            "z_lift_mm": 50.0,
            "z_feedrate_mm_min": 600,
            "park_x_mm": 0.0,
            "park_y_mm": 230.0,
            "home_pause_s": 70.0,
            "manual_swap_preheat_temp_c": 180,
            "prime_feedrate_mm_min": 240,
            "unload_feedrate_mm_min": 240,
            "load_feedrate_mm_min": 240,
            "cooldown_delay_s": 0.75,
        },
        ["M104 S180"],
        [],
    ),
    "manual-temp-override": (
        200,
        {
            "gcode": "M104 S205",
            "message": "Recommended method enabled: preheating nozzle to 205°C. Release the "
            "extruder lever, remove the filament manually, insert the new "
            "filament, then confirm. Use Quick Extrude afterward if you need to "
            "purge.",
            "pending": True,
            "status": "ok",
            "swap": {
                "error": None,
                "home_pause_remaining_s": None,
                "home_pause_s": 70.0,
                "home_pause_started_at": None,
                "home_pause_until": None,
                "load_length_mm": 0.0,
                "load_profile_id": None,
                "load_profile_name": None,
                "load_temp_c": 205,
                "manual_swap_preheat_temp_c": 205,
                "message": "Recommended method enabled: preheating nozzle to 205°C. "
                "Release the extruder lever, remove the filament manually, "
                "insert the new filament, then confirm. Use Quick Extrude "
                "afterward if you need to purge.",
                "mode": "manual",
                "park_x_mm": 0.0,
                "park_y_mm": 230.0,
                "phase": "await_manual_swap",
                "prime_length_mm": 10.0,
                "printer_index": 0,
                "unload_length_mm": 0.0,
                "unload_profile_id": None,
                "unload_profile_name": None,
                "unload_temp_c": 205,
                "z_lift_mm": 50.0,
            },
        },
        {
            "printer_index": 0,
            "mode": "manual",
            "phase": "await_manual_swap",
            "message": "Recommended method enabled: preheating nozzle to 205°C. Release the "
            "extruder lever, remove the filament manually, insert the new "
            "filament, then confirm. Use Quick Extrude afterward if you need to "
            "purge.",
            "error": None,
            "unload_profile_id": None,
            "unload_profile_name": None,
            "load_profile_id": None,
            "load_profile_name": None,
            "unload_temp_c": 205,
            "load_temp_c": 205,
            "prime_length_mm": 10.0,
            "unload_length_mm": 0.0,
            "load_length_mm": 0.0,
            "z_lift_mm": 50.0,
            "z_feedrate_mm_min": 600,
            "park_x_mm": 0.0,
            "park_y_mm": 230.0,
            "home_pause_s": 70.0,
            "manual_swap_preheat_temp_c": 205,
            "prime_feedrate_mm_min": 240,
            "unload_feedrate_mm_min": 240,
            "load_feedrate_mm_min": 240,
            "cooldown_delay_s": 0.75,
        },
        ["M104 S205"],
        [],
    ),
    "legacy-from-settings": (
        200,
        {
            "gcode": None,
            "message": "Guided automatic swap will preheat to 180°C, set PLA Black to 220°C, "
            "then home, wait 70s, raise Z, extrude 10.0 mm, and retract 55.0 mm.",
            "pending": True,
            "status": "ok",
            "swap": {
                "error": None,
                "home_pause_remaining_s": None,
                "home_pause_s": 70.0,
                "home_pause_started_at": None,
                "home_pause_until": None,
                "load_length_mm": 65.0,
                "load_profile_id": 11,
                "load_profile_name": "PETG White",
                "load_temp_c": 240,
                "manual_swap_preheat_temp_c": 180,
                "message": "Guided automatic swap will preheat to 180°C, set PLA Black "
                "to 220°C, then home, wait 70s, raise Z, extrude 10.0 mm, and "
                "retract 55.0 mm.",
                "mode": "legacy",
                "park_x_mm": 0.0,
                "park_y_mm": 230.0,
                "phase": "homing",
                "prime_length_mm": 10.0,
                "printer_index": 0,
                "unload_length_mm": 55.0,
                "unload_profile_id": 10,
                "unload_profile_name": "PLA Black",
                "unload_temp_c": 220,
                "z_lift_mm": 50.0,
            },
        },
        {
            "printer_index": 0,
            "mode": "legacy",
            "phase": "homing",
            "message": "Guided automatic swap will preheat to 180°C, set PLA Black to 220°C, "
            "then home, wait 70s, raise Z, extrude 10.0 mm, and retract 55.0 mm.",
            "error": None,
            "unload_profile_id": 10,
            "unload_profile_name": "PLA Black",
            "load_profile_id": 11,
            "load_profile_name": "PETG White",
            "unload_temp_c": 220,
            "load_temp_c": 240,
            "prime_length_mm": 10.0,
            "unload_length_mm": 55.0,
            "load_length_mm": 65.0,
            "z_lift_mm": 50.0,
            "z_feedrate_mm_min": 600,
            "park_x_mm": 0.0,
            "park_y_mm": 230.0,
            "home_pause_s": 70.0,
            "manual_swap_preheat_temp_c": 180,
            "prime_feedrate_mm_min": 240,
            "unload_feedrate_mm_min": 2000,
            "load_feedrate_mm_min": 240,
            "cooldown_delay_s": 0.75,
        },
        [],
        ["_run_legacy_swap_unload"],
    ),
    "legacy-from-request": (
        200,
        {
            "gcode": None,
            "message": "Guided automatic swap will preheat to 180°C, set PLA Black to 220°C, "
            "then home, wait 3s, raise Z, extrude 7.0 mm, and retract 40.0 mm.",
            "pending": True,
            "status": "ok",
            "swap": {
                "error": None,
                "home_pause_remaining_s": None,
                "home_pause_s": 3.0,
                "home_pause_started_at": None,
                "home_pause_until": None,
                "load_length_mm": 120.0,
                "load_profile_id": 11,
                "load_profile_name": "PETG White",
                "load_temp_c": 240,
                "manual_swap_preheat_temp_c": 180,
                "message": "Guided automatic swap will preheat to 180°C, set PLA Black to "
                "220°C, then home, wait 3s, raise Z, extrude 7.0 mm, and "
                "retract 40.0 mm.",
                "mode": "legacy",
                "park_x_mm": 0.0,
                "park_y_mm": 230.0,
                "phase": "homing",
                "prime_length_mm": 7.0,
                "printer_index": 0,
                "unload_length_mm": 40.0,
                "unload_profile_id": 10,
                "unload_profile_name": "PLA Black",
                "unload_temp_c": 220,
                "z_lift_mm": 50.0,
            },
        },
        {
            "printer_index": 0,
            "mode": "legacy",
            "phase": "homing",
            "message": "Guided automatic swap will preheat to 180°C, set PLA Black to 220°C, "
            "then home, wait 3s, raise Z, extrude 7.0 mm, and retract 40.0 mm.",
            "error": None,
            "unload_profile_id": 10,
            "unload_profile_name": "PLA Black",
            "load_profile_id": 11,
            "load_profile_name": "PETG White",
            "unload_temp_c": 220,
            "load_temp_c": 240,
            "prime_length_mm": 7.0,
            "unload_length_mm": 40.0,
            "load_length_mm": 120.0,
            "z_lift_mm": 50.0,
            "z_feedrate_mm_min": 600,
            "park_x_mm": 0.0,
            "park_y_mm": 230.0,
            "home_pause_s": 3.0,
            "manual_swap_preheat_temp_c": 180,
            "prime_feedrate_mm_min": 240,
            "unload_feedrate_mm_min": 2000,
            "load_feedrate_mm_min": 240,
            "cooldown_delay_s": 0.75,
        },
        [],
        ["_run_legacy_swap_unload"],
    ),
    "legacy-turned-off-by-request": (
        200,
        {
            "gcode": "M104 S180",
            "message": "Recommended method enabled: preheating nozzle to 180°C. "
            "Release the extruder lever, remove the filament manually, "
            "insert the new filament, then confirm. Use Quick Extrude "
            "afterward if you need to purge.",
            "pending": True,
            "status": "ok",
            "swap": {
                "error": None,
                "home_pause_remaining_s": None,
                "home_pause_s": 70.0,
                "home_pause_started_at": None,
                "home_pause_until": None,
                "load_length_mm": 0.0,
                "load_profile_id": None,
                "load_profile_name": None,
                "load_temp_c": 180,
                "manual_swap_preheat_temp_c": 180,
                "message": "Recommended method enabled: preheating nozzle to "
                "180°C. Release the extruder lever, remove the "
                "filament manually, insert the new filament, then "
                "confirm. Use Quick Extrude afterward if you need to "
                "purge.",
                "mode": "manual",
                "park_x_mm": 0.0,
                "park_y_mm": 230.0,
                "phase": "await_manual_swap",
                "prime_length_mm": 10.0,
                "printer_index": 0,
                "unload_length_mm": 0.0,
                "unload_profile_id": None,
                "unload_profile_name": None,
                "unload_temp_c": 180,
                "z_lift_mm": 50.0,
            },
        },
        {
            "printer_index": 0,
            "mode": "manual",
            "phase": "await_manual_swap",
            "message": "Recommended method enabled: preheating nozzle to 180°C. "
            "Release the extruder lever, remove the filament manually, "
            "insert the new filament, then confirm. Use Quick Extrude "
            "afterward if you need to purge.",
            "error": None,
            "unload_profile_id": None,
            "unload_profile_name": None,
            "load_profile_id": None,
            "load_profile_name": None,
            "unload_temp_c": 180,
            "load_temp_c": 180,
            "prime_length_mm": 10.0,
            "unload_length_mm": 0.0,
            "load_length_mm": 0.0,
            "z_lift_mm": 50.0,
            "z_feedrate_mm_min": 600,
            "park_x_mm": 0.0,
            "park_y_mm": 230.0,
            "home_pause_s": 70.0,
            "manual_swap_preheat_temp_c": 180,
            "prime_feedrate_mm_min": 240,
            "unload_feedrate_mm_min": 240,
            "load_feedrate_mm_min": 240,
            "cooldown_delay_s": 0.75,
        },
        ["M104 S180"],
        [],
    ),
    "legacy-bad-length": (400, {"error": "unload_length_mm must be a number"}, {}, [], []),
    "legacy-unknown-profile": (404, {"error": "Filament profile 999 not found"}, {}, [], []),
    "no-config": (400, {"error": "No printers configured"}, {}, [], []),
}
