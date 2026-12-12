"""Shared runtime state of the web app: the bound Flask app, per-printer service names and
access (borrow, stream, get), printer selection, the ffmpeg lookup and the PPPP probe state.

This module imports nothing from `web/__init__.py`, so route modules and services can use it
without an import cycle. `web/__init__.py` creates the app and binds it here (`runtime.app`).
"""

import logging
import os
import shutil
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from typing import TYPE_CHECKING, Any

from flask import has_request_context, request

import web.camera
from cli.env import env_bool, env_path
from libflagship.pppp import P2PSubCmdType
from web.lib.service import ServiceUnavailableError

if TYPE_CHECKING:
    from web.service.mqtt import MqttQueue
    from web.service.pppp import PPPPService
    from web.service.video import VideoQueue

log = logging.getLogger("web")

# The Flask app, bound by web/__init__.py right after it creates it. Typed Any: the app carries
# attributes Flask does not declare (svc, the per-printer locks and state).
app: Any = None


def _default_pppp_probe_state():
    return {
        "result": None,  # None=never probed, True=reachable, False=unreachable
        "last_time": 0.0,  # time.monotonic() of last completed probe
        "fail_count": 0,  # consecutive failures since last success
        "thread": None,  # current probe Thread or None
        "client_count": 0,  # active WS clients watching pppp-state
    }


_FFMPEG_MISS_RETRY_SEC = 60.0


_ffmpeg_lookup = {"path": None, "checked_at": None}


def _ffmpeg_path_cache_clear():
    _ffmpeg_lookup.update(path=None, checked_at=None)


def _ffmpeg_path():
    """ffmpeg's path, looked up once (T-05.2-02): shutil.which() scans every PATH directory and
    ran on each page load, camera request and timelapse frame. A found binary is re-checked
    with one stat; a miss is looked up again after a minute, so installing ffmpeg needs no
    restart."""
    cached = _ffmpeg_lookup["path"]
    if cached and os.path.isfile(cached):
        return cached
    checked_at = _ffmpeg_lookup["checked_at"]
    if cached is None and checked_at is not None and time.monotonic() - checked_at < _FFMPEG_MISS_RETRY_SEC:
        return None
    found = _ffmpeg_path_uncached()
    _ffmpeg_lookup.update(path=found, checked_at=time.monotonic())
    return found


def _ffmpeg_path_uncached():
    found = shutil.which("ffmpeg")
    if found:
        return found

    cached = getattr(_ffmpeg_path, "_cached", None)
    if cached and os.path.isfile(cached):
        return cached

    local_app_data = os.getenv("LOCALAPPDATA")
    if local_app_data:
        packages_dir = os.path.join(local_app_data, "Microsoft", "WinGet", "Packages")
        if os.path.isdir(packages_dir):
            for root, _, files in os.walk(packages_dir):
                if "ffmpeg.exe" in files:
                    candidate = os.path.join(root, "ffmpeg.exe")
                    _ffmpeg_path._cached = candidate
                    return candidate

    return None


def _ffmpeg_available():
    return _ffmpeg_path() is not None


SNAPSHOT_FRAME_WAIT_SEC = 3.0


SNAPSHOT_FRAME_MAX_AGE_SEC = 2.0


def _video_has_recent_frame(vq, wait_sec=SNAPSHOT_FRAME_WAIT_SEC, max_age_sec=SNAPSHOT_FRAME_MAX_AGE_SEC):
    if not hasattr(vq, "last_frame_at"):
        return True

    last_frame_at = getattr(vq, "last_frame_at", None)
    if last_frame_at is not None and time.monotonic() - last_frame_at <= max_age_sec:
        return True

    if hasattr(vq, "await_recent_frame"):
        vq.await_recent_frame(timeout=wait_sec)
        last_frame_at = getattr(vq, "last_frame_at", None)
        return last_frame_at is not None and time.monotonic() - last_frame_at <= max_age_sec

    deadline = time.monotonic() + wait_sec
    while time.monotonic() < deadline:
        last_frame_at = getattr(vq, "last_frame_at", None)
        if last_frame_at is not None and time.monotonic() - last_frame_at <= max_age_sec:
            return True
        time.sleep(0.1)
    return False


def _active_printer(cfg=None, printer_index=None):
    if cfg is None:
        config = app.config.get("config")
        if not config:
            return None
        with config.open() as opened_cfg:
            return _active_printer(opened_cfg, printer_index=printer_index)

    printers = getattr(cfg, "printers", None) or []
    if printer_index is None:
        printer_index = app.config.get("printer_index", 0)
    if printer_index < 0 or printer_index >= len(printers):
        return None
    return printers[printer_index]


def _resolve_camera_settings(cfg=None, printer_index=None):
    if cfg is None:
        config = app.config.get("config")
        if not config:
            return web.camera.resolve_camera_settings(None, printer_index or 0)
        with config.open() as opened_cfg:
            return _resolve_camera_settings(opened_cfg, printer_index=printer_index)

    if printer_index is None:
        printer_index = app.config.get("printer_index", 0)
    return web.camera.resolve_camera_settings(cfg, printer_index=printer_index)


def _requested_printer_index(default=None):
    fallback = app.config.get("printer_index", 0) if default is None else default
    if not has_request_context():
        return fallback
    raw = request.args.get("printer_index", default=fallback, type=int)
    try:
        printer_index = int(raw)
    except (TypeError, ValueError):
        return fallback

    config = app.config.get("config")
    if not config:
        return printer_index

    try:
        with config.open() as cfg:
            printers = getattr(cfg, "printers", []) or []
            if 0 <= printer_index < len(printers):
                return printer_index
    except Exception as exc:
        log.debug(f"Could not read the config to check printer index {printer_index}: {exc}")
    return fallback


def _printer_video_supported(cfg=None, printer_index=None):
    active_index = app.config.get("printer_index", 0)
    if cfg is None and (printer_index is None or printer_index == active_index):
        override = app.config.get("video_supported")
        if override is not None:
            return bool(override)
    camera_settings = _resolve_camera_settings(cfg, printer_index=printer_index)
    return bool(camera_settings.get("printer_supported"))


def _printer_is_unsupported(cfg=None, printer_index=None):
    """Whether the printer at printer_index (default: active) is an unsupported model.

    Scoped per-printer so a blocked device (e.g. a eufyMake E1 mixed into the same
    Anker account) doesn't shadow requests for a different, fully-supported printer.
    """
    active_index = app.config.get("printer_index", 0)
    if cfg is None and (printer_index is None or printer_index == active_index):
        override = app.config.get("unsupported_device")
        if override is not None:
            return bool(override)

    if cfg is None:
        config = app.config.get("config")
        if not config:
            return False
        with config.open() as opened_cfg:
            return _printer_is_unsupported(opened_cfg, printer_index=printer_index)

    idx = _service_printer_index(printer_index)
    printers = getattr(cfg, "printers", []) or []
    if 0 <= idx < len(printers):
        return printers[idx].model in UNSUPPORTED_PRINTERS
    return False


def _get_pppp_probe_state(printer_index=None, create=True):
    printer_index = 0 if printer_index is None else int(printer_index)
    probe = getattr(app, "pppp_probe", None)
    if not isinstance(probe, dict):
        probe = {}
        app.pppp_probe = probe

    # Backward compatibility for older flat probe dicts used in lightweight tests.
    if "per_printer" not in probe:
        if printer_index == 0:
            for key, value in _default_pppp_probe_state().items():
                probe.setdefault(key, value)
            return probe
        per_printer = {0: probe}
        app.pppp_probe = {"per_printer": per_printer}
        probe = app.pppp_probe

    per_printer = probe.setdefault("per_printer", {})
    if printer_index not in per_printer and create:
        per_printer[printer_index] = _default_pppp_probe_state()
    return per_printer.get(printer_index)


def _build_runtime_state_payload(mqtt, cfg=None, printer_index=None):
    state = mqtt.get_state() if mqtt else {}
    payload = dict(state)
    payload["camera"] = web.camera.runtime_camera_state(_resolve_camera_settings(cfg, printer_index=printer_index))
    return payload


PRINTERS_WITHOUT_CAMERA = sorted(web.camera.PRINTERS_WITHOUT_CAMERA)


# Devices that must never be controlled — not 3D printers (e.g. UV printers).
# When the active printer matches one of these model codes, all services are
# suppressed and printer-control API endpoints return 503.
UNSUPPORTED_PRINTERS = ["V8260"]


MQTT_SERVICE_PREFIX = "mqttqueue:"


LEGACY_MQTT_SERVICE_NAME = "mqttqueue"


VIDEO_SERVICE_PREFIX = "videoqueue:"


LEGACY_VIDEO_SERVICE_NAME = "videoqueue"


PPPP_SERVICE_PREFIX = "pppp:"


LEGACY_PPPP_SERVICE_NAME = "pppp"


def _service_printer_index(printer_index=None):
    if printer_index is None:
        printer_index = app.config.get("printer_index", 0)
    if printer_index is None:
        return 0
    try:
        return int(printer_index)
    except (TypeError, ValueError):
        return 0


def mqtt_service_name(printer_index: int | None = None) -> str:
    printer_index = _service_printer_index(printer_index)
    return f"{MQTT_SERVICE_PREFIX}{printer_index}"


def _mqtt_service_candidates(printer_index=None):
    resolved_index = _service_printer_index(printer_index)
    current = mqtt_service_name(resolved_index)
    candidates = [current]
    use_legacy_fallback = resolved_index == 0

    svcs = getattr(app.svc, "svcs", None)
    if isinstance(svcs, dict):
        if use_legacy_fallback and LEGACY_MQTT_SERVICE_NAME in svcs and LEGACY_MQTT_SERVICE_NAME not in candidates:
            candidates.append(LEGACY_MQTT_SERVICE_NAME)
        return candidates

    # Minimal test doubles often expose a single legacy mqttqueue service.
    if use_legacy_fallback and current == f"{MQTT_SERVICE_PREFIX}0":
        candidates.insert(0, LEGACY_MQTT_SERVICE_NAME)
    return candidates


def video_service_name(printer_index: int | None = None) -> str:
    printer_index = _service_printer_index(printer_index)
    return f"{VIDEO_SERVICE_PREFIX}{printer_index}"


def _video_service_candidates(printer_index=None):
    resolved_index = _service_printer_index(printer_index)
    current = video_service_name(resolved_index)
    candidates = [current]
    use_legacy_fallback = resolved_index == 0

    svcs = getattr(app.svc, "svcs", None)
    if isinstance(svcs, dict):
        if use_legacy_fallback and LEGACY_VIDEO_SERVICE_NAME in svcs and LEGACY_VIDEO_SERVICE_NAME not in candidates:
            candidates.append(LEGACY_VIDEO_SERVICE_NAME)
        return candidates

    if use_legacy_fallback and current == f"{VIDEO_SERVICE_PREFIX}0":
        candidates.append(LEGACY_VIDEO_SERVICE_NAME)
    return candidates


def pppp_service_name(printer_index: int | None = None) -> str:
    printer_index = _service_printer_index(printer_index)
    return f"{PPPP_SERVICE_PREFIX}{printer_index}"


def _pppp_service_candidates(printer_index=None):
    resolved_index = _service_printer_index(printer_index)
    current = pppp_service_name(resolved_index)
    candidates = [current]
    use_legacy_fallback = resolved_index == 0

    svcs = getattr(app.svc, "svcs", None)
    if isinstance(svcs, dict):
        if use_legacy_fallback and LEGACY_PPPP_SERVICE_NAME in svcs and LEGACY_PPPP_SERVICE_NAME not in candidates:
            candidates.append(LEGACY_PPPP_SERVICE_NAME)
        return candidates

    if use_legacy_fallback and current == f"{PPPP_SERVICE_PREFIX}0":
        candidates.append(LEGACY_PPPP_SERVICE_NAME)
    return candidates


# How long a web request waits for the MQTT service to become ready. Without a deadline a
# request hangs for as long as the broker is unreachable (issue #133); 503 is the honest answer.
MQTT_REQUEST_WAIT_SEC = 5.0


_REQUEST_DEFAULT = object()


@contextmanager
def borrow_mqtt(
    printer_index: int | None = None, timeout: float | object | None = _REQUEST_DEFAULT
) -> Iterator["MqttQueue | None"]:
    """Borrow the printer's MQTT service.

    Inside a web request the wait for readiness is bounded by MQTT_REQUEST_WAIT_SEC and ends
    in ServiceUnavailableError (turned into a 503 by the error handler below); background
    callers keep waiting as before unless they pass a timeout.
    """
    if timeout is _REQUEST_DEFAULT:
        timeout = MQTT_REQUEST_WAIT_SEC if has_request_context() else None
    last_error = None
    for name in _mqtt_service_candidates(printer_index):
        try:
            borrowed = app.svc.borrow(name) if timeout is None else app.svc.borrow(name, timeout=timeout)
            with borrowed as mqtt:
                if mqtt is None:
                    continue
                yield mqtt
                return
        except (AssertionError, KeyError, AttributeError) as err:
            last_error = err
            continue
    if has_request_context():
        # A request has nothing to do without the service: a clean 503 instead of a 500
        # from the many routes that use the yielded object without a None check (BUG-21).
        raise ServiceUnavailableError("The printer's MQTT service is not available") from last_error
    if last_error is not None:
        raise last_error
    yield None


@contextmanager
def borrow_request_mqtt(printer_index: int | None = None) -> Iterator["MqttQueue"]:
    """borrow_mqtt() for a route: inside a request it never yields None (it raises
    ServiceUnavailableError, a 503), and this says so to the type checker (T-07.6-04)."""
    with borrow_mqtt(printer_index) as mqtt:
        if mqtt is None:
            raise ServiceUnavailableError("The printer's MQTT service is not available")
        yield mqtt


@contextmanager
def borrow_pppp(printer_index: int | None = None, ready: bool = True) -> Iterator["PPPPService"]:
    last_error = None
    for name in _pppp_service_candidates(printer_index):
        pppp = None
        try:
            pppp = app.svc.get(name, ready=ready)
            if pppp is None:
                app.svc.put(name)
                continue
            try:
                yield pppp
            finally:
                app.svc.put(name, pppp)
            return
        except (AssertionError, KeyError, AttributeError) as err:
            last_error = err
            continue
    if last_error is not None:
        raise last_error
    raise RuntimeError("No pppp service candidates available")


def _ws_connected(sock):
    """keep_streaming callback for app.svc.stream(): False once the client left."""
    return lambda: bool(getattr(sock, "connected", True))


def stream_mqtt(
    printer_index: int | None = None, maxsize: int = 0, keep_streaming: Callable[[], bool] | None = None
) -> Iterator[Any]:
    last_error = None
    for name in _mqtt_service_candidates(printer_index):
        try:
            if keep_streaming is not None:
                return app.svc.stream(name, maxsize=maxsize, keep_streaming=keep_streaming)
            return app.svc.stream(name, maxsize=maxsize)
        except (AssertionError, KeyError, AttributeError) as err:
            last_error = err
            continue
    if last_error is not None:
        raise last_error
    return iter(())


def get_mqtt_service(printer_index: int | None = None) -> "MqttQueue | None":
    svcs = getattr(app.svc, "svcs", None)
    if isinstance(svcs, dict):
        for name in _mqtt_service_candidates(printer_index):
            if name in svcs:
                return svcs.get(name)
        return None
    return getattr(app.svc, "_mqtt", None)


@contextmanager
def borrow_videoqueue(printer_index: int | None = None) -> Iterator["VideoQueue"]:
    last_error = None
    for name in _video_service_candidates(printer_index):
        try:
            with app.svc.borrow(name) as videoqueue:
                if videoqueue is None:
                    continue
                yield videoqueue
                return
        except (AssertionError, KeyError, AttributeError) as err:
            last_error = err
            continue
    if last_error is not None:
        raise last_error
    raise RuntimeError("No videoqueue service candidates available")


def stream_videoqueue(
    printer_index: int | None = None, maxsize: int = 0, keep_streaming: Callable[[], bool] | None = None
) -> Iterator[Any]:
    ordered_names = [resolve_video_service_name(printer_index)]
    ordered_names.extend(name for name in _video_service_candidates(printer_index) if name not in ordered_names)
    last_error = None
    for name in ordered_names:
        try:
            if keep_streaming is not None:
                return app.svc.stream(name, maxsize=maxsize, keep_streaming=keep_streaming)
            return app.svc.stream(name, maxsize=maxsize)
        except (AssertionError, KeyError, AttributeError) as err:
            last_error = err
            continue
    if last_error is not None:
        raise last_error
    return iter(())


def get_video_service(printer_index: int | None = None) -> "VideoQueue | None":
    svcs = getattr(app.svc, "svcs", None)
    if isinstance(svcs, dict):
        for name in _video_service_candidates(printer_index):
            if name in svcs:
                return svcs.get(name)
        return None
    return getattr(app.svc, "_videoqueue", None)


def get_pppp_service(printer_index: int | None = None) -> "PPPPService | None":
    svcs = getattr(app.svc, "svcs", None)
    if isinstance(svcs, dict):
        for name in _pppp_service_candidates(printer_index):
            if name in svcs:
                return svcs.get(name)
        return None
    return getattr(app.svc, "_pppp", None)


def _send_pppp_light_state(pppp, light):
    pppp.api_command(P2PSubCmdType.LIGHT_STATE_SWITCH, data={"open": bool(light)})
    log.info("%s: light %s", getattr(pppp, "name", "PPPPService"), "on" if light else "off")
    return True


def _await_pppp_connected(pppp, timeout=8.0):
    if getattr(pppp, "connected", False):
        return True
    if hasattr(pppp, "await_connected"):
        return pppp.await_connected(timeout=max(0.1, float(timeout)))
    deadline = time.monotonic() + max(0.1, float(timeout))
    while time.monotonic() < deadline:
        if getattr(pppp, "connected", False):
            return True
        if not getattr(pppp, "running", True):
            return False
        time.sleep(0.1)
    return bool(getattr(pppp, "connected", False))


def _call_videoqueue_light_state(vq, light):
    result = vq.api_light_state(bool(light))
    return True if result is None else bool(result)


def _send_light_via_videoqueue_session(vq, light, printer_index=None, timeout=10.0):
    if vq is None or not hasattr(vq, "api_light_state"):
        return False
    if not hasattr(vq, "set_light_control_enabled"):
        return _call_videoqueue_light_state(vq, light)

    previous_light_control = bool(getattr(vq, "light_control_enabled", False))
    borrowed = None
    last_error = None
    try:
        vq.set_light_control_enabled(True)
        with borrow_videoqueue(printer_index) as borrowed:
            deadline = time.monotonic() + max(0.5, float(timeout))
            while time.monotonic() < deadline:
                try:
                    if _call_videoqueue_light_state(borrowed, light):
                        # Give the async PPPP send a moment before releasing a
                        # temporary light-control session.
                        time.sleep(0.3)
                        return True
                except Exception as exc:
                    last_error = exc
                time.sleep(0.2)
    finally:
        target = borrowed if borrowed is not None else vq
        try:
            target.set_light_control_enabled(previous_light_control)
        except Exception as exc:
            log.debug("Could not restore the VideoQueue light-control flag: %s", exc)

    if last_error is not None:
        log.warning("Printer light command via VideoQueue failed: %s", last_error)
    else:
        log.warning("Printer light command via VideoQueue timed out")
    return False


def set_printer_light_state(light: object, printer_index: int | None = None) -> bool:
    light = bool(light)
    vq = get_video_service(printer_index)
    if vq is not None:
        with suppress(AttributeError):
            vq.saved_light_state = light
        active_pppp = getattr(vq, "pppp", None)
        if active_pppp is not None and getattr(active_pppp, "connected", False):
            try:
                if _call_videoqueue_light_state(vq, light):
                    return True
            except Exception as exc:
                log.debug("VideoQueue light command failed; trying a light-control session: %s", exc)
        if _send_light_via_videoqueue_session(vq, light, printer_index):
            return True

    pppp = get_pppp_service(printer_index)
    if pppp is not None and getattr(pppp, "connected", False):
        try:
            return _send_pppp_light_state(pppp, light)
        except Exception as exc:
            log.warning("Failed to set printer light via active PPPP service: %s", exc)

    try:
        with borrow_pppp(printer_index, ready=False) as pppp:
            if not _await_pppp_connected(pppp):
                log.warning("Printer light command skipped: PPPP did not connect in time")
                return False
            return _send_pppp_light_state(pppp, light)
    except (AssertionError, AttributeError, KeyError, RuntimeError):
        # Older test doubles and very old service managers may expose only
        # videoqueue. Keep that compatibility path for tests/legacy services.
        if vq is not None:
            try:
                return _call_videoqueue_light_state(vq, light)
            except Exception as exc:
                log.debug("VideoQueue light command failed; trying a borrowed VideoQueue: %s", exc)
        try:
            with borrow_videoqueue(printer_index) as vq:
                return _call_videoqueue_light_state(vq, light)
        except Exception as exc:
            log.warning("Failed to set printer light via fallback VideoQueue path: %s", exc)
            return False
    except Exception as exc:
        log.warning("Failed to set printer light via PPPP service: %s", exc)
        return False


def resolve_video_service_name(printer_index: int | None = None) -> str:
    svcs = getattr(app.svc, "svcs", None)
    resolved_index = _service_printer_index(printer_index)
    candidates = _video_service_candidates(printer_index)
    if isinstance(svcs, dict):
        for name in candidates:
            if name in svcs:
                return name
    if resolved_index == 0:
        return LEGACY_VIDEO_SERVICE_NAME
    return candidates[0]


def resolve_pppp_service_name(printer_index: int | None = None) -> str:
    svcs = getattr(app.svc, "svcs", None)
    resolved_index = _service_printer_index(printer_index)
    candidates = _pppp_service_candidates(printer_index)
    if isinstance(svcs, dict):
        for name in candidates:
            if name in svcs:
                return name
    if resolved_index == 0:
        return LEGACY_PPPP_SERVICE_NAME
    return candidates[0]


def iter_mqtt_services() -> Iterator[tuple[str, "MqttQueue"]]:
    svcs = getattr(app.svc, "svcs", None)
    if isinstance(svcs, dict):
        for name, svc in svcs.items():
            if name == LEGACY_MQTT_SERVICE_NAME or name.startswith(MQTT_SERVICE_PREFIX):
                yield name, svc
        return

    # Fall back to a single borrowed service for lightweight test doubles.
    with borrow_mqtt() as mqtt:
        if mqtt is not None:
            yield _mqtt_service_candidates()[0], mqtt


def dev_mode_enabled() -> bool:
    """ANKERCTL_DEV_MODE: 1/true/yes/on (any case) enables the Debug tab and /api/debug/*."""
    return env_bool("ANKERCTL_DEV_MODE", False, false_values=None)  # type: ignore[return-value]  # a bool default gives a bool


# Resolve log directory once: honour env var, fall back to None on bare metal
_log_dir = env_path("ANKERCTL_LOG_DIR") or ("/logs" if os.path.isdir("/logs") else None)


def _local_web_host_port():
    host = os.getenv("FLASK_HOST") or "127.0.0.1"
    if host in {"0.0.0.0", "::"}:  # noqa: S104 -- compared, not bound: a wildcard listen address maps to loopback
        host = "127.0.0.1"
    port = os.getenv("FLASK_PORT") or str(app.config.get("port") or "4470")
    return host, port


VIDEO_STREAM_QUEUE_MAX = 30


MQTT_STREAM_QUEUE_MAX = 500


UPLOAD_STREAM_QUEUE_MAX = 500
