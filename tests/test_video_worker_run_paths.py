"""Every path through ``VideoQueue.worker_run`` (QUAL-03, T-06.2-01).

``worker_run`` (cyclomatic complexity 31) was split into a PPPP attach step, the late live-view
start and the stall watchdog. Each case below stubs the queue's collaborators with recorders
and pins the calls one ``worker_run`` makes and how it ends; the expectations were recorded
from the unsplit method.
"""

import threading
from types import SimpleNamespace

import pytest

from web.lib.service import ServiceRestartSignal
from web.service.video import VideoQueue

NOW = 1000.0
API = object()


def _pppp(**overrides):
    values = {"connected": True, "_api": API, "xzyh_handlers": [], "_handler_lock": threading.Lock()}
    values.update(overrides)
    return SimpleNamespace(**values)


def _queue(calls, monkeypatch, **overrides):
    q = object.__new__(VideoQueue)
    q.wanted = True
    q.handlers = []
    q.timelapse_enabled = False
    q.pppp = _pppp()
    q.api_id = "token"
    q.last_frame_at = None
    q._live_started_at = None
    q._last_live_refresh_at = 0.0
    q._last_no_frame_log_at = 0.0
    q._in_place_recovery = False
    q.saved_light_state = None
    q.saved_video_profile_id = None
    q.saved_video_mode = None
    flags = {"requested": list(overrides.pop("requested", [True, True])), "recovery": overrides.pop("recovery", [])}

    def video_requested():
        calls.append("video_requested")
        return flags["requested"].pop(0) if flags["requested"] else True

    def handle_requested_recovery(pppp):
        calls.append(("handle_requested_recovery", pppp is not None))
        return flags["recovery"].pop(0) if flags["recovery"] else False

    q._video_requested = video_requested
    q._handle_requested_recovery = handle_requested_recovery
    q.idle = lambda timeout=None: calls.append(("idle", timeout))
    q._ensure_pppp_ready = lambda: calls.append("ensure_pppp_ready") or overrides.pop("ensured", None)
    q._pppp_api_token = lambda pppp: calls.append("api_token") or overrides.get("token", "token")
    q._handler = "handler"
    q._start_live_if_needed = lambda force=False: calls.append(("start_live", force)) or overrides.pop("started", True)
    q.api_light_state = lambda state: calls.append(("light", state))
    q.api_video_profile = lambda pid: calls.append(("profile", pid)) or overrides.pop("profile_applied", True)
    q.api_video_mode = lambda mode: calls.append(("mode", mode))
    q._attempt_stall_recovery = lambda pppp, warn, fail, exhaust: calls.append(("stall_recovery", warn))
    for name, value in list(overrides.items()):
        if name not in ("token",):
            setattr(q, name, value)
    monkeypatch.setattr("web.service.video.time.monotonic", lambda: NOW)
    return q


def _run(q, calls):
    try:
        q.worker_run(timeout=0.25)
    except ServiceRestartSignal as exc:
        calls.append(("restart", str(exc)))
    return calls


CASES = [
    ("not_requested", {"requested": [False]}),
    ("unrequested_after_idle", {"requested": [True, False]}),
    ("not_wanted", {"wanted": False}),
    ("in_place_recovery", {"_in_place_recovery": True}),
    ("attach_pppp_then_recovery", {"pppp": None, "ensured": _pppp(), "recovery": [True]}),
    ("attach_pppp_unavailable", {"pppp": None, "ensured": None}),
    ("attach_pppp_succeeds", {"pppp": None, "ensured": _pppp()}),
    ("requested_recovery", {"recovery": [True]}),
    ("pppp_not_connected", {"pppp": _pppp(connected=False)}),
    ("late_init_api_not_ready", {"api_id": None, "pppp": _pppp(_api=None)}),
    ("late_init_start_failed", {"api_id": None, "started": False}),
    ("late_init_plain", {"api_id": None}),
    ("late_init_restores_light_and_profile", {"api_id": None, "saved_light_state": True, "saved_video_profile_id": 2}),
    (
        "late_init_profile_fallback_to_mode",
        {"api_id": None, "saved_video_profile_id": 2, "profile_applied": False, "saved_video_mode": 1},
    ),
    ("late_init_mode_only", {"api_id": None, "saved_video_mode": 0}),
    ("api_lost", {"pppp": _pppp(_api=None)}),
    ("new_connection", {"token": "other"}),
    ("no_viewers", {}),
    ("frames_flowing", {"handlers": ["h"], "last_frame_at": NOW - 1}),
    ("stall_recovers", {"handlers": ["h"], "last_frame_at": NOW - 6}),
    ("stall_in_cooldown", {"timelapse_enabled": True, "last_frame_at": NOW - 6, "_last_live_refresh_at": NOW - 1}),
    ("waiting_for_first_frame", {"handlers": ["h"], "_live_started_at": NOW - 3}),
    ("no_initial_frame_recovers", {"handlers": ["h"], "_live_started_at": NOW - 9}),
    (
        "no_initial_frame_quiet",
        {
            "handlers": ["h"],
            "_live_started_at": NOW - 9,
            "_last_no_frame_log_at": NOW - 1,
            "_last_live_refresh_at": NOW - 1,
        },
    ),
    ("no_live_start_yet", {"handlers": ["h"]}),
]

EXPECTED = {
    "attach_pppp_succeeds": [
        "video_requested",
        ("idle", 0.25),
        "video_requested",
        "ensure_pppp_ready",
        ("handle_requested_recovery", True),
        ("handle_requested_recovery", True),
        "api_token",
    ],
    "not_requested": ["video_requested"],
    "unrequested_after_idle": ["video_requested", ("idle", 0.25), "video_requested"],
    "not_wanted": ["video_requested", ("idle", 0.25), "video_requested"],
    "in_place_recovery": ["video_requested", ("idle", 0.25), "video_requested", ("idle", 0.1)],
    "attach_pppp_then_recovery": [
        "video_requested",
        ("idle", 0.25),
        "video_requested",
        "ensure_pppp_ready",
        ("handle_requested_recovery", True),
        ("idle", 0.1),
    ],
    "attach_pppp_unavailable": [
        "video_requested",
        ("idle", 0.25),
        "video_requested",
        "ensure_pppp_ready",
        ("handle_requested_recovery", False),
        ("idle", 0.5),
    ],
    "requested_recovery": [
        "video_requested",
        ("idle", 0.25),
        "video_requested",
        ("handle_requested_recovery", True),
        ("idle", 0.1),
    ],
    "pppp_not_connected": [
        "video_requested",
        ("idle", 0.25),
        "video_requested",
        ("handle_requested_recovery", True),
        ("idle", 0.5),
    ],
    "late_init_api_not_ready": [
        "video_requested",
        ("idle", 0.25),
        "video_requested",
        ("handle_requested_recovery", True),
        ("idle", 0.5),
    ],
    "late_init_start_failed": [
        "video_requested",
        ("idle", 0.25),
        "video_requested",
        ("handle_requested_recovery", True),
        "api_token",
        ("start_live", False),
        ("idle", 0.5),
    ],
    "late_init_plain": [
        "video_requested",
        ("idle", 0.25),
        "video_requested",
        ("handle_requested_recovery", True),
        "api_token",
        ("start_live", False),
    ],
    "late_init_restores_light_and_profile": [
        "video_requested",
        ("idle", 0.25),
        "video_requested",
        ("handle_requested_recovery", True),
        "api_token",
        ("start_live", False),
        ("light", True),
        ("profile", 2),
    ],
    "late_init_profile_fallback_to_mode": [
        "video_requested",
        ("idle", 0.25),
        "video_requested",
        ("handle_requested_recovery", True),
        "api_token",
        ("start_live", False),
        ("profile", 2),
        ("mode", 1),
    ],
    "late_init_mode_only": [
        "video_requested",
        ("idle", 0.25),
        "video_requested",
        ("handle_requested_recovery", True),
        "api_token",
        ("start_live", False),
        ("mode", 0),
    ],
    "api_lost": [
        "video_requested",
        ("idle", 0.25),
        "video_requested",
        ("handle_requested_recovery", True),
        ("restart", "PPPP lost during video session"),
    ],
    "new_connection": [
        "video_requested",
        ("idle", 0.25),
        "video_requested",
        ("handle_requested_recovery", True),
        "api_token",
        ("restart", "New pppp connection detected, restarting video feed"),
    ],
    "no_viewers": [
        "video_requested",
        ("idle", 0.25),
        "video_requested",
        ("handle_requested_recovery", True),
        "api_token",
    ],
    "frames_flowing": [
        "video_requested",
        ("idle", 0.25),
        "video_requested",
        ("handle_requested_recovery", True),
        "api_token",
    ],
    "stall_recovers": [
        "video_requested",
        ("idle", 0.25),
        "video_requested",
        ("handle_requested_recovery", True),
        "api_token",
        ("stall_recovery", "VideoQueue[0]: No video frames for 6.0s; restarting live stream"),
        ("idle", 0.5),
    ],
    "stall_in_cooldown": [
        "video_requested",
        ("idle", 0.25),
        "video_requested",
        ("handle_requested_recovery", True),
        "api_token",
        ("idle", 0.5),
    ],
    "waiting_for_first_frame": [
        "video_requested",
        ("idle", 0.25),
        "video_requested",
        ("handle_requested_recovery", True),
        "api_token",
    ],
    "no_initial_frame_recovers": [
        "video_requested",
        ("idle", 0.25),
        "video_requested",
        ("handle_requested_recovery", True),
        "api_token",
        ("stall_recovery", "VideoQueue[0]: Re-requesting live stream (no initial frame)"),
        ("idle", 0.5),
    ],
    "no_initial_frame_quiet": [
        "video_requested",
        ("idle", 0.25),
        "video_requested",
        ("handle_requested_recovery", True),
        "api_token",
        ("idle", 0.5),
    ],
    "no_live_start_yet": [
        "video_requested",
        ("idle", 0.25),
        "video_requested",
        ("handle_requested_recovery", True),
        "api_token",
    ],
}


@pytest.mark.parametrize("name, overrides", CASES, ids=[c[0] for c in CASES])
def test_worker_run_path(monkeypatch, name, overrides):
    calls = []
    q = _queue(calls, monkeypatch, **dict(overrides))
    assert _run(q, calls) == EXPECTED[name]


def test_late_init_registers_the_frame_handler_once(monkeypatch):
    calls = []
    q = _queue(calls, monkeypatch, api_id=None)
    q.pppp.xzyh_handlers.append("handler")
    q.worker_run(timeout=0.25)
    assert q.pppp.xzyh_handlers == ["handler"]
    assert q.api_id == "token"
