"""Golden trace of ``MqttQueue._handle_notification`` (QUAL-03, T-06.2-01).

``_handle_notification`` was one function of cyclomatic complexity 108. Before it was split
into per-message handlers, this test fed it a set of message sequences that reach every branch
(preview updates, stop confirmations, every ct=1000 state value, print schedule progress with
task and file changes, failures, the three ways a print completes) and recorded, in order,
every side effect it caused (history, timelapse, notifications, Home Assistant, alerts) and
the print state after each message. ``tests/data/mqtt_notification_trace.json`` holds that
recording, taken from the unsplit function; the split one must reproduce it exactly.

Regenerate only for an intended behaviour change:
``ANKERCTL_REGEN_TRACE=1 python -m pytest tests/test_mqtt_notification_trace.py``.
"""

import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from web.service.mqtt import STORED_FILE_TMPMODEL_ROOT, MqttQueue, PrintState

GOLDEN = Path(__file__).parent / "data" / "mqtt_notification_trace.json"

PREVIEW = "https://example.com/preview.png"
TMP = STORED_FILE_TMPMODEL_ROOT + "cube.gcode"


def _queue(trace):
    q = object.__new__(MqttQueue)
    q.printer_index = 0
    q._printer_name = "Printer"
    q._printer_sn = "TEST-SN"
    q._ha = SimpleNamespace(enabled=True, update_state=lambda **kw: trace.append(["ha", kw]))
    q._notifier = SimpleNamespace(
        is_event_enabled=lambda event: True,
        progress_interval=lambda default=25: 25,
        progress_max=lambda: None,
    )
    q._history = SimpleNamespace(
        record_start=lambda *a, **kw: trace.append(["history.start", list(a), kw]),
        record_finish=lambda *a, **kw: trace.append(["history.finish", list(a), kw]),
        record_fail=lambda *a, **kw: trace.append(["history.fail", list(a), kw]),
        update_preview_url=lambda *a, **kw: trace.append(["history.preview", list(a), kw]),
    )
    q._timelapse = SimpleNamespace(
        start_capture=lambda filename="unknown": trace.append(["timelapse.start", filename]),
        finish_capture=lambda final=False: trace.append(["timelapse.finish", final]),
        fail_capture=lambda: trace.append(["timelapse.fail"]),
        set_capture_paused=lambda paused, reason=None: trace.append(["timelapse.paused", paused, reason]),
        enabled=True,
        _capture_thread=None,
    )
    q._send_event = lambda event, payload, include_image=False: trace.append(
        ["event", event, payload.get("progress"), payload.get("filename"), include_image]
    )
    q._record_printer_alert = lambda **kw: trace.append(["alert", kw.get("kind") or kw.get("level"), kw.get("title")])
    q._z_offset_steps = None
    q._z_offset_updated_at = 0.0
    q._z_offset_seq = 0
    q._z_offset_cond = threading.Condition()
    q._state_lock = threading.RLock()
    q._gcode_layer_count = None
    q._last_message_time = 0.0
    q._nozzle_temp = None
    q._nozzle_temp_target = None
    q._bed_temp = None
    q._bed_temp_target = None
    q._fan_speed = None
    q._filament_state = "unknown"
    q._filament_change_value = None
    q._filament_change_progress = None
    q._filament_change_step_len = None
    q._filament_vendor = None
    q._filament_type = None
    q._filament_metadata_source = None
    q._control_username = "tester@example.com"
    q._control_user_id = "user-123"
    q._debug_log_payloads = False
    q._reset_print_state()
    return q


def _state(q):
    return {
        "state": q._state.value,
        "filename": q._last_filename,
        "task_id": q._last_task_id,
        "progress": q._last_progress,
        "state_value": getattr(q, "_last_state_value", None),
        "stop_requested": q._stop_requested,
        "pending_completion": getattr(q, "_pending_progress_completion", None) is not None,
        "pause_reason": getattr(q, "_pause_reason", None),
        "preview_url": getattr(q, "_preview_url", None),
        "preview_path": getattr(q, "_preview_file_path", None),
        "failure_sent": getattr(q, "_failure_sent", None),
    }


def _ct(command_type, **fields):
    return {"commandType": command_type, **fields}


def _sched(progress, **fields):
    return _ct(1001, progress=progress, **fields)


# Each step: a payload to deliver, or an action: ("set", attribute, value), ("set_now", attribute),
# ("age_completion", seconds) or ("check_completion",).
SCENARIOS = {
    "ignored_messages": ["not a dict", _ct(9999, value=1), _ct(1001), _sched(None)],
    "finish_by_state_zero": [
        _ct(1044, filePath=TMP, previewUrl=PREVIEW),
        _ct(1000, value=1),
        _sched(10, name="cube.gcode", taskId="t1"),
        _sched(150, name="cube.gcode", taskId="t1"),
        _sched(-5, name="cube.gcode", taskId="t1"),
        _sched(55, name="cube.gcode", taskId="t1"),
        _ct(1000, value=0),
    ],
    "finish_by_status_text": [
        _ct(1000, value=1),
        _sched(40, name="cube.gcode", taskId="t2"),
        _sched(99, name="cube.gcode", taskId="t2", status="Finished"),
        _ct(1000, value=1),
        _sched(99, name="cube.gcode", taskId="t2"),
    ],
    "finish_by_progress_grace": [
        _ct(1000, value=1),
        _sched(30, name="part.gcode", taskId="t3"),
        _sched(100, name="part.gcode", taskId="t3"),
        _sched(5, name="part.gcode", taskId="t3"),
        _sched(100, name="part.gcode", taskId="t3"),
        ("age_completion", 10_000),
        ("check_completion",),
    ],
    "pause_resume_and_runout": [
        _ct(1000, value=1),
        _sched(20, name="a.gcode", taskId="t4"),
        _ct(1000, value=2),
        _ct(1000, value=3),
        _ct(1000, value=2),
        _ct(1000, value=1),
        _ct(1000, value=2),
        _ct(1000, value=3),
        _ct(1000, value=3),
    ],
    "cancel_after_stop": [
        _ct(1000, value=1),
        _sched(20, name="b.gcode", taskId="t5"),
        ("set", "_stop_requested", True),
        _ct(1000, value=0),
    ],
    "firmware_stop_confirmation": [
        _ct(1000, value=1),
        _sched(25, name="c.gcode", taskId="t6"),
        _ct(1057, reply=1),
        ("set", "_stop_requested", True),
        _ct(1057, reply=0),
    ],
    "state_eight": [
        _ct(1000, value=8),
        ("set", "_state", PrintState.PREPARING),
        _ct(1000, value=8),
        _ct(1000, value=8),
        ("set", "_state", PrintState.PRE_PRINT),
        _ct(1000, value=8),
        _ct(1000, value=1),
        _sched(30, name="d.gcode", taskId="t7"),
        _ct(1000, value=8),
    ],
    "pending_start_ends": [
        ("set", "_state", PrintState.PREPARING),
        _ct(1000, value=0),
        ("set", "_state", PrintState.PREPARING),
        ("set", "_stop_requested", True),
        _ct(1000, value=0),
        _ct(1000, value=0),
    ],
    "task_and_file_changes": [
        _ct(1000, value=1),
        _sched(40, name="e.gcode", taskId="t8"),
        _sched(41, name="other.gcode", taskId="t9"),
        _sched(1, name="other.gcode", taskId="t9"),
        _sched(42, name="other.gcode", taskId="t9"),
        _sched(1, name="third.gcode", taskId="t10"),
        _sched(0, name="fourth.gcode"),
        _sched(5),
    ],
    "failure_reason": [
        _ct(1000, value=1),
        _sched(35, name="f.gcode", taskId="t11"),
        _sched(36, name="f.gcode", taskId="t11", errorMsg="nozzle clog"),
        _sched(37, name="f.gcode", taskId="t11", errorMsg="again"),
        _sched(60, name="g.gcode", status="printing"),
    ],
    "recent_completion_guards": [
        _ct(1000, value=1),
        _sched(50, name="h.gcode", taskId="t12"),
        _ct(1000, value=0),
        _ct(1000, value=1),
        _ct(1000, value=1),
        _sched(50, name="h.gcode", taskId="t12"),
        _sched(50, name="h.gcode", taskId="t12"),
        _ct(1000, value=0),
    ],
    "preview_and_file_selection": [
        _ct(1044, filePath="/usr/data/local/model/stored.gcode", previewUrl=PREVIEW),
        _ct(1044),
        ("set", "_state", PrintState.PREPARING),
        _ct(1044, filePath=TMP),
        _ct(0x03F2, reply=0, fileName="sel.gcode"),
        _ct(0x03F2, reply=1, fileName="ignored.gcode"),
    ],
    "filament_runout_pause": [
        _ct(1000, value=1),
        _sched(45, name="r.gcode", taskId="t13"),
        ("set", "_filament_runout_pending", True),
        ("set_now", "_filament_runout_pending_at"),
        _ct(1000, value=2),
        _ct(1000, value=1),
    ],
    "without_timelapse": [
        ("set", "_timelapse", None),
        _ct(1000, value=1),
        _sched(50, name="n.gcode", taskId="t14"),
        _ct(1000, value=0),
        _ct(1000, value=1),
        _sched(50, name="m.gcode", taskId="t15"),
        _sched(80, name="m.gcode", taskId="t15", status="complete"),
    ],
    "progress_restart_while_paused": [
        _ct(1000, value=1),
        _sched(40, name="p.gcode", taskId="t16"),
        _ct(1000, value=2),
        _sched(1, name="q.gcode", taskId="t17"),
    ],
    "early_activation_twice": [
        ("set", "_state", PrintState.PREPARING),
        _ct(1044, filePath=TMP),
        ("set", "_state", PrintState.PREPARING),
        _ct(1044, filePath="/tmp/staged.gcode"),
    ],
    "stored_file_schedule_enters_preprint": [
        ("set", "_state", PrintState.PREPARING),
        ("set", "_pending_stored_file_path", "/usr/data/local/model/stored.gcode"),
        _sched(0, name="stored.gcode"),
        _sched(3, name="stored.gcode"),
    ],
}


def _run(name):
    trace = []
    q = _queue(trace)
    for step in SCENARIOS[name]:
        if isinstance(step, tuple):
            if step[0] == "set":
                setattr(q, step[1], step[2])
                trace.append(["set", step[1], getattr(step[2], "value", step[2])])
            elif step[0] == "set_now":
                setattr(q, step[1], time.monotonic())
                trace.append(["set_now", step[1]])
            elif step[0] == "age_completion":
                started, payload = q._pending_progress_completion
                q._pending_progress_completion = (started - step[1], payload)
                trace.append(["age_completion"])
            elif step[0] == "check_completion":
                q._check_pending_progress_completion(now=time.monotonic())
                trace.append(["check_completion"])
            trace.append(["state", _state(q)])
            continue
        trace.append(["message", step if isinstance(step, dict) else repr(step)])
        q._handle_notification(step)
        trace.append(["state", _state(q)])
    return json.loads(json.dumps(trace, default=str))


@pytest.fixture(scope="module")
def golden():
    if os.environ.get("ANKERCTL_REGEN_TRACE") == "1":
        GOLDEN.parent.mkdir(exist_ok=True)
        GOLDEN.write_text(json.dumps({name: _run(name) for name in SCENARIOS}, indent=1, sort_keys=True) + "\n")
    return json.loads(GOLDEN.read_text())


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_notification_handling_matches_the_golden_trace(golden, name):
    assert _run(name) == golden[name]


def test_the_golden_trace_covers_every_scenario(golden):
    assert sorted(golden) == sorted(SCENARIOS)


# --- _forward_to_ha (CC 30 before its split): every command type it maps -------------------

FORWARD_CASES = [
    ("not a dict", {}, {}),
    ({"commandType": 9999, "value": 1}, {}, {}),
    (
        {"commandType": 1003, "currentTemp": 21500, "targetTemp": 22000},
        {"nozzle_temp": 215, "nozzle_temp_target": 220},
        {"_nozzle_temp": 215, "_nozzle_temp_target": 220},
    ),
    ({"commandType": 1003, "value": 180, "target": 200}, {"nozzle_temp": 180, "nozzle_temp_target": 200}, {}),
    ({"commandType": 1003, "value": "x"}, {}, {"_nozzle_temp": None}),
    (
        {"commandType": 1004, "currentTemp": 6500, "targetTemp": 7000},
        {"bed_temp": 65, "bed_temp_target": 70},
        {"_bed_temp": 65, "_bed_temp_target": 70},
    ),
    ({"commandType": 1004, "value": 55}, {"bed_temp": 55}, {"_bed_temp_target": None}),
    ({"commandType": 1005, "value": 150}, {"fan_speed": 100}, {"_fan_speed": 100}),
    ({"commandType": 1005, "speed": -3}, {"fan_speed": 0}, {"_fan_speed": 0}),
    ({"commandType": 1005}, {}, {"_fan_speed": None}),
    ({"commandType": 1006, "value": 2}, {"print_speed": 2}, {}),
    ({"commandType": 1006, "speed": 3}, {"print_speed": 3}, {}),
    ({"commandType": 1006}, {}, {}),
    ({"commandType": 1052, "value": 0}, {"print_layer": "0"}, {}),
    ({"commandType": 1052, "layer": 5, "total_layer": 80, "total": 70}, {"print_layer": "5/80"}, {}),
    ({"commandType": 1052, "total": 70}, {}, {}),
    (
        {"commandType": 1001, "progress": 42, "name": "cube.gcode", "totalTime": 60, "time": 120},
        {"print_progress": 42, "print_filename": "cube.gcode", "time_elapsed": 60, "time_remaining": 120},
        {},
    ),
    ({"commandType": 1001}, {}, {}),
]


@pytest.mark.parametrize("payload, expected, attrs", FORWARD_CASES)
def test_forward_to_ha_maps_each_command_type(payload, expected, attrs):
    trace = []
    q = _queue(trace)
    trace.clear()  # construction resets the print state
    q._forward_to_ha(payload)
    assert trace == ([["ha", expected]] if expected else [])
    for name, value in attrs.items():
        assert getattr(q, name) == value


@pytest.mark.parametrize(
    "state, status",
    [
        (PrintState.IDLE, None),
        (PrintState.PRE_PRINT, "printing"),
        (PrintState.PRINTING, "printing"),
        (PrintState.PAUSED, "paused"),
    ],
)
def test_forward_to_ha_derives_the_print_status_from_the_state(state, status):
    trace = []
    q = _queue(trace)
    trace.clear()  # construction resets the print state
    q._state = state
    q._forward_to_ha({"commandType": 1001, "progress": 100})
    expected = {"print_progress": 100}
    if status:
        expected["print_status"] = status
    assert trace == [["ha", expected]]


def test_forward_to_ha_skips_home_assistant_when_disabled():
    trace = []
    q = _queue(trace)
    trace.clear()  # construction resets the print state
    q._ha = SimpleNamespace(enabled=False, update_state=lambda **kw: trace.append(["ha", kw]))
    q._forward_to_ha({"commandType": 1003, "currentTemp": 200})
    assert trace == []
    assert q._nozzle_temp == 200


def test_forward_to_ha_ignores_an_unhashable_command_type():
    trace = []
    q = _queue(trace)
    trace.clear()
    q._forward_to_ha({"commandType": [1003], "currentTemp": 200})
    assert trace == []
