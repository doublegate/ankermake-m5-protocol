"""
This module is designed to implement a Flask web server for video
streaming and handling other functionalities of AnkerMake M5.
It also implements various services, routes and functions including.

Methods:
    - startup(): Registers required services on server start

Routes:
    - /ws/mqtt: Handles receiving and sending messages on the 'mqttqueue' stream service through websocket
    - /ws/pppp-state: Provides the status of the 'pppp' stream service through websocket
    - /ws/video: Handles receiving and sending messages on the 'videoqueue' stream service through websocket
    - /ws/ctrl: Handles controlling of light and video quality through websocket
    - /video: Handles the video streaming/downloading feature in the Flask app
    - /: Renders the html template for the root route, which is the homepage of the Flask app
    - /api/version: Returns the version details of api and server as dictionary
    - /api/ankerctl/config/upload: Handles the uploading of configuration file \
        to Flask server and returns a HTML redirect response
    - /api/ankerctl/config/login: Performs email/password login and saves configuration
    - /api/ankerctl/server/reload: Reloads the Flask server and returns a HTML redirect response
    - /api/files/local: Handles the uploading of files to Flask server and returns a dictionary containing file details

Functions:
    - webserver(config, host, port, **kwargs): Starts the Flask webserver

Services:
    - util: Houses utility services for use in the web module
    - config: Handles configuration manipulation for ankerctl
"""

import json
import logging
import math
import os
import re
import secrets
import stat
import threading
import time
from pathlib import Path
from secrets import token_urlsafe as token
from types import SimpleNamespace

from flask import Flask, Response, jsonify, render_template, request, session, url_for
from flask_sock import Sock
from simple_websocket.errors import ConnectionClosed

import cli.backup
import cli.config
import cli.countrycodes
import cli.mqtt
import cli.redact
import cli.util
import cli.version
import web.camera
import web.config
import web.hosts
import web.octoprint
import web.platform
import web.timelapse_settings
import web.util
from cli.model import (
    UPLOAD_RATE_MBPS_CHOICES,
    default_apprise_config,
    default_notifications_config,
    merge_dict_defaults,
)
from libflagship import ROOT_DIR
from libflagship.notifications import AppriseClient
from web import auth, filament_swap, logbuffers, runtime, util
from web.lib.service import ServiceManager, ServiceUnavailableError
from web.routes import camera as camera_routes
from web.routes import debug
from web.routes import filaments as filaments_routes
from web.routes import files as files_routes
from web.routes import history as history_routes
from web.routes import printer as printer_routes
from web.routes import timelapse as timelapse_routes

log = logging.getLogger("web")


app = Flask(__name__, root_path=ROOT_DIR, static_folder="static", template_folder="static")
runtime.app = app  # the shared runtime state (web/runtime.py) uses this app
app.config.from_prefixed_env()
# secret_key is required for session cookies and flash() to function.
# Run after from_prefixed_env() so env var wins; fall back to a random token
# if FLASK_SECRET_KEY is absent or set to an empty string.
if not app.secret_key:
    app.secret_key = token(24)
app.svc = ServiceManager()
app.filament_swap_lock = threading.Lock()
app.filament_swap_state = {}
app.filament_swap_threads = {}
app.pppp_probe_lock = threading.Lock()
app.printer_switch_lock = threading.Lock()


app.pppp_probe = {
    "per_printer": {},
}


# Static: serialised once instead of on every page load (T-05.2-02).
_COUNTRY_CODES_JSON = json.dumps(cli.countrycodes.country_codes)


# An absolute Windows path (drive letter or UNC) with none of cmd.exe's special characters:
# the value is expanded inside a .bat file, so &, |, <, >, ^, (, ), !, %, " or a control
# character would let it run commands (SEC-07).
_WINDOWS_INSTALL_DIR_RE = re.compile(r'^(?:[A-Za-z]:\\|\\\\[^\\/:*?"<>|&^()!%\x00-\x1f]+\\)[^"&|<>^()!%\x00-\x1f]*$')


def _build_windows_launcher_bat(install_dir):
    install_dir = str(install_dir or "").strip()
    if not install_dir:
        raise ValueError("Install directory is required.")
    if not _WINDOWS_INSTALL_DIR_RE.fullmatch(install_dir):
        raise ValueError(
            "Install directory must be an absolute Windows path (for example C:\\ankerctl) "
            'without any of these characters: " & | < > ^ ( ) ! %'
        )

    lines = [
        "@echo off",
        "setlocal",
        f'set "ANKERCTL_DIR={install_dir}"',
        'cd /d "%ANKERCTL_DIR%" || (',
        "    echo Could not open the Ankerctl folder:",
        '    echo "%ANKERCTL_DIR%"',
        "    pause",
        "    exit /b 1",
        ")",
        "echo Starting ankerctl web server...",
        "where py >nul 2>&1",
        "if %errorlevel%==0 (",
        "    py .\\ankerctl.py webserver run",
        ") else (",
        "    python .\\ankerctl.py webserver run",
        ")",
        "echo.",
        "echo ankerctl exited.",
        "pause",
    ]
    return "\r\n".join(lines) + "\r\n"


def _configure_request_limits(flask_app, env=None):
    # Keep large GCode uploads configurable, but bound multipart metadata more
    # tightly. These form limits apply to multipart parsing, not the file size.
    max_upload_mb = runtime._env_int("UPLOAD_MAX_MB", 512, env=env)
    max_form_memory_kb = runtime._env_int("UPLOAD_MAX_FORM_MEMORY_KB", 512, env=env)
    max_form_parts = runtime._env_int("UPLOAD_MAX_FORM_PARTS", 20, env=env)

    flask_app.config["MAX_CONTENT_LENGTH"] = max_upload_mb * 1024 * 1024
    flask_app.config["MAX_FORM_MEMORY_SIZE"] = max_form_memory_kb * 1024
    flask_app.config["MAX_FORM_PARTS"] = max_form_parts


_configure_request_limits(app)


def _ensure_private_secret_file(path, nbytes=24):
    """Return the secret in ``path``, creating it 0600 from the first byte if missing (SEC-16).

    An existing file with looser permissions is tightened to 0600.
    """
    path = Path(path)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        if stat.S_IMODE(os.stat(path).st_mode) != 0o600:
            os.chmod(path, 0o600)
    else:
        with os.fdopen(fd, "w") as fh:
            fh.write(token(nbytes))
    return path.read_text().strip()


def _env_bool(env, name):
    """Parse a boolean environment value case-insensitively; None if unset or unrecognised."""
    value = env.get(name)
    if value is None:
        return None
    value = value.strip().lower()
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off", ""):
        return False
    return None


def _configure_proxy_and_cookies(flask_app, env):
    """Reverse-proxy support and the session cookie's Secure flag (FEAT-03, SEC-09).

    ANKERCTL_TRUST_PROXY=true trusts one proxy hop (X-Forwarded-For/Proto/Host), which is right
    only when ankerctl is reachable solely through that proxy (the reference deployment binds
    127.0.0.1 behind Caddy). The Secure flag then defaults on; FLASK_SESSION_COOKIE_SECURE or
    SESSION_COOKIE_SECURE override it, parsed as booleans (Flask's own env loading ignored
    "True" and stored strings).
    """
    trust_proxy = bool(_env_bool(env, "ANKERCTL_TRUST_PROXY"))
    flask_app.config["TRUST_PROXY"] = trust_proxy
    if trust_proxy:
        from werkzeug.middleware.proxy_fix import ProxyFix

        flask_app.wsgi_app = ProxyFix(flask_app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    secure = _env_bool(env, "FLASK_SESSION_COOKIE_SECURE")
    if secure is None:
        secure = _env_bool(env, "SESSION_COOKIE_SECURE")
    flask_app.config["SESSION_COOKIE_SECURE"] = trust_proxy if secure is None else secure


# Session cookie security
_configure_proxy_and_cookies(app, os.environ)
app.config["SESSION_COOKIE_SAMESITE"] = "Strict"
app.config["SESSION_COOKIE_HTTPONLY"] = True


def _configure_session_lifetime(flask_app, env):
    """A logged-in browser stays logged in for a year (renewed on every request) unless
    FLASK_PERMANENT_SESSION_LIFETIME gives a positive number of seconds.

    from_prefixed_env() kept an empty or non-numeric value as a string, and Flask then failed
    on every request that set the session cookie; such values fall back to the default.
    """
    from datetime import timedelta as _timedelta

    lifetime = _timedelta(days=365)
    raw = env.get("FLASK_PERMANENT_SESSION_LIFETIME")
    if raw is not None:
        try:
            seconds = int(str(raw).strip())
        except ValueError:
            seconds = 0
        if seconds > 0:
            lifetime = _timedelta(seconds=seconds)
        else:
            log.warning("FLASK_PERMANENT_SESSION_LIFETIME must be a positive number of seconds; using 365 days")
    flask_app.config["PERMANENT_SESSION_LIFETIME"] = lifetime


_configure_session_lifetime(app, os.environ)


app.record_printer_alert = logbuffers._record_printer_alert


# Ping/pong keepalive: without it, half-open clients (laptop sleep, network
# partition) leave zombie WS threads and service queue taps alive indefinitely.
app.config["SOCK_SERVER_OPTIONS"] = {"ping_interval": 25}
sock = Sock(app)


@app.errorhandler(ServiceUnavailableError)
def _service_unavailable(err):
    body = {
        "error": "The printer's MQTT connection is not available right now, so status and "
        "controls cannot be used. ankerctl keeps reconnecting; try again shortly."
    }
    retry_after = getattr(err, "retry_after", None)
    if retry_after:
        # A known back-off (a silent or switched-off printer): expected, answered at once, and
        # already visible in the access log, so no warning per poll.
        log.debug(f"Request answered 503 during a reconnect back-off: {err}")
        return body, 503, {"Retry-After": str(math.ceil(retry_after))}
    log.warning(f"Request needed a service that is not ready: {err}")
    return body, 503


def _deep_update(base, updates):
    if not isinstance(base, dict):
        base = {}
    if not isinstance(updates, dict):
        return base
    for key, value in updates.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            base[key] = _deep_update(base.get(key), value)
        else:
            base[key] = value
    return base


def _resolve_notifications(cfg):
    return merge_dict_defaults(getattr(cfg, "notifications", None), default_notifications_config())


def _resolve_apprise(cfg):
    notifications = _resolve_notifications(cfg)
    apprise = merge_dict_defaults(notifications.get("apprise"), default_apprise_config())
    progress = apprise.get("progress")
    if isinstance(progress, dict):
        progress.pop("max_value", None)
    return apprise


# The service modules import `app` and helpers from this package, so they load last.
import web.service.filetransfer  # noqa: E402 -- circular: needs web.app defined above
import web.service.mqtt  # noqa: E402 -- circular: needs web.app defined above
import web.service.pppp  # noqa: E402 -- circular: needs web.app defined above
import web.service.video  # noqa: E402 -- circular: needs web.app defined above
from web.service.filament import FilamentStore  # noqa: E402 -- circular: needs web.app defined above


@sock.route("/ws/mqtt")
def mqtt(sock):
    """
    Handles receiving and sending messages on the 'mqttqueue' stream service through websocket
    """
    if not app.config["login"]:
        return
    printer_index = runtime._requested_printer_index()
    if runtime._printer_is_unsupported(printer_index=printer_index):
        return
    if not auth._validate_ws_auth(sock):
        return

    # A newly opened tab expects a live connection, so cancel a reconnect back-off, but at
    # most once per interval: the page reconnects by itself after every watchdog restart.
    _mqtt_svc_ref = runtime.get_mqtt_service(printer_index)
    if _mqtt_svc_ref is not None and printer_routes._reset_backoff_for_new_viewer(_mqtt_svc_ref):
        log.info("/ws/mqtt: new client connected, cancelling MQTT reconnect back-off")
    try:
        for data in runtime.stream_mqtt(
            printer_index, maxsize=runtime.MQTT_STREAM_QUEUE_MAX, keep_streaming=runtime._ws_connected(sock)
        ):
            log.debug(f"MQTT message: {data}")
            sock.send(json.dumps(data))
    except ConnectionClosed:
        log.debug("/ws/mqtt closed by client")
    except OSError as exc:
        log.debug(f"/ws/mqtt closed during send: {exc}")
    except Exception as exc:
        log.warning(f"/ws/mqtt error: {exc}")
        log.info("Stack trace:", exc_info=True)


@sock.route("/ws/video")
def video(sock):
    """
    Handles receiving and sending messages on the 'videoqueue' stream service through websocket.

    Each connected client expresses intent to receive video by connecting here.
    video_enabled is set True on connect and cleared when the last client disconnects,
    so multiple tabs can independently enable/disable without interfering.
    """
    if not app.config["login"]:
        return
    printer_index = runtime._requested_printer_index()
    if not runtime._printer_video_supported(printer_index=printer_index) or runtime._printer_is_unsupported(
        printer_index=printer_index
    ):
        return
    if not auth._validate_ws_auth(sock):
        return

    vq = runtime.get_video_service(printer_index)
    if not vq:
        return

    vq.viewer_connected()
    try:
        for msg in runtime.stream_videoqueue(
            printer_index, maxsize=runtime.VIDEO_STREAM_QUEUE_MAX, keep_streaming=runtime._ws_connected(sock)
        ):
            payload = getattr(msg, "data", None)
            if not payload:
                continue
            sock.send(payload)
    except ConnectionClosed:
        log.debug("/ws/video closed by client")
    except OSError as exc:
        log.debug(f"/ws/video closed during send: {exc}")
    except Exception as exc:
        log.warning(f"/ws/video error: {exc}")
        log.info("Stack trace:", exc_info=True)
    finally:
        # /ws/video is only a consumer of the shared video service.
        # The explicit owner of video enable/disable is /ws/ctrl via
        # {"video_enabled": true/false}.  Do not tear the service down here,
        # because transient websocket disconnects or reconnects would otherwise
        # stop live video for the whole app.
        try:
            vq.viewer_disconnected()
        except Exception as exc:
            log.debug(f"/ws/video cleanup failed: {exc}")


def _maybe_start_pppp_probe(reason="scheduled", printer_index=None):
    """Spawn a shared probe thread if one isn't already running and clients are watching."""
    import web.service.pppp as pppp_svc

    printer_index = runtime._requested_printer_index() if printer_index is None else int(printer_index)
    probe = runtime._get_pppp_probe_state(printer_index)

    pppp_service = runtime.get_pppp_service(printer_index)
    if pppp_service is not None and getattr(pppp_service, "wanted", False):
        log.debug(
            "Skipping PPPP probe for printer_index=%s because PPPP service is already reconnecting "
            "(state=%s, connected=%s)",
            printer_index,
            getattr(pppp_service, "state", None),
            getattr(pppp_service, "connected", False),
        )
        return

    video_service = runtime.get_video_service(printer_index)
    if video_service is not None and getattr(video_service, "_awaiting_pppp_recycle", False):
        log.debug(
            "Skipping PPPP probe for printer_index=%s because VideoQueue is recycling PPPP in place "
            "(wanted=%s, video_enabled=%s, timelapse_enabled=%s)",
            printer_index,
            getattr(video_service, "wanted", False),
            getattr(video_service, "video_enabled", False),
            getattr(video_service, "timelapse_enabled", False),
        )
        return

    with app.pppp_probe_lock:
        thread = probe["thread"]
        if thread is not None and thread.is_alive():
            return  # already running
        if probe["client_count"] <= 0:
            return  # no clients watching, don't probe

        config = app.config["config"]
        idx = printer_index

        def _run():
            result = pppp_svc.probe_pppp(config, idx)
            with app.pppp_probe_lock:
                probe["result"] = result
                probe["last_time"] = time.monotonic()
                if result:
                    probe["fail_count"] = 0
                else:
                    probe["fail_count"] += 1
                fail_count = probe["fail_count"]
            log.info(
                "PPPP probe result for printer_index=%s: %s (fail_count=%s)",
                idx,
                "ok" if result else "fail",
                fail_count,
            )

        t = threading.Thread(target=_run, daemon=True)
        probe["thread"] = t
        t.start()
        log.info(
            "Starting PPPP probe for printer_index=%s (%s, fail_count=%s)",
            printer_index,
            reason,
            probe["fail_count"],
        )


def _pppp_probe_interval(fail_count: int) -> float:
    """Return seconds to wait before the next PPPP probe.

    fail_count 0-2  → 15 s (fast retry)
    fail_count 3-10 → 60 s (steady state)
    fail_count 11+  → doubles every 10 failures, capped at 300 s
    """
    if fail_count <= 2:
        return 15.0
    extra_doublings = max(0, (fail_count - 3) // 10)
    return min(60.0 * (2**extra_doublings), 300.0)


@sock.route("/ws/pppp-state")
def pppp_state(sock):
    """
    Provides the status of the 'pppp' stream service through websocket.

    Uses a passive read of the service registry so this handler never holds
    a PPPP ref and never starts the service on its own.  That way the phone
    app can open its own PPPP session even while the web UI is open.

    When MQTT has been silent for >30 seconds and PPPP is not actively
    connected, a background probe is triggered (at most once per 60s) to
    check if the printer is reachable on the LAN.

    States emitted:
      "dormant"      — service not running (video/timelapse not active)
      "connected"    — service running and PPPP handshake complete, or probe succeeded
      "connecting"   — service wanted and attempting its first handshake
      "disconnected" — service was connected but the connection was lost, or probe failed
    """
    if not app.config["login"]:
        log.info("Websocket connection rejected: no printer configured (use 'config import' or 'config login')")
        return
    printer_index = runtime._requested_printer_index()
    if runtime._printer_is_unsupported(printer_index=printer_index):
        log.info("Websocket connection rejected: printer_index=%s is an unsupported device", printer_index)
        return
    if not auth._validate_ws_auth(sock):
        return

    log.info("Starting PPPP state websocket handler for printer_index=%s", printer_index)

    last_status = None
    last_source = None
    last_keepalive = 0.0
    pppp_was_connected = False  # True once we see "connected"; resets on dormant
    mqtt_was_stale = False  # tracks previous stale state to detect recovery

    # Scheduling constants
    PROBE_SUCCESS_FRESH_SEC = 5.0  # only trust cached probe success briefly
    MQTT_STALE_AFTER = 30.0  # MQTT considered stale after 30s silence

    # Register this client and kick off an immediate probe if we're the first.
    probe = runtime._get_pppp_probe_state(printer_index)
    with app.pppp_probe_lock:
        probe["client_count"] += 1
        is_first = probe["client_count"] == 1

    if is_first:
        _maybe_start_pppp_probe("first client", printer_index=printer_index)

    try:
        # State only changes are sent, so a client that left during a steady
        # state would otherwise keep this loop (and its probes) running.
        while getattr(sock, "connected", True):
            now = time.time()
            mono_now = time.monotonic()  # probe intervals survive NTP steps

            # Passive read — no ref-count increment, never starts the service.
            probe = runtime._get_pppp_probe_state(printer_index)
            pppp = runtime.get_pppp_service(printer_index)
            current_source = "none"

            if pppp is not None and bool(getattr(pppp, "connected", False)):
                current_status = "connected"
                current_source = "service"
                pppp_was_connected = True
                with app.pppp_probe_lock:
                    probe["result"] = None
                    probe["fail_count"] = 0
            else:
                # Check MQTT staleness and detect recovery transition
                mqtt_svc = runtime.get_mqtt_service(printer_index)
                mqtt_last = getattr(mqtt_svc, "last_message_time", 0.0) if mqtt_svc else 0.0
                mqtt_stale = mqtt_last > 0 and (now - mqtt_last) > MQTT_STALE_AFTER

                mqtt_recovered = mqtt_was_stale and not mqtt_stale
                if mqtt_recovered:
                    log.info("MQTT recovered — resetting PPPP probe state")
                    with app.pppp_probe_lock:
                        probe["result"] = None
                        probe["fail_count"] = 0
                mqtt_was_stale = mqtt_stale

                # Snapshot shared probe state under lock
                with app.pppp_probe_lock:
                    probe_result = probe["result"]
                    last_probe_time = probe["last_time"]
                    probe_fail_count = probe["fail_count"]

                # Exponential back-off: fast retries → steady 60 s → doubles every 10 failures, capped at 300 s
                next_interval = _pppp_probe_interval(probe_fail_count)

                # Also probe when PPPP was recently connected but service stopped
                # (e.g. last video client disconnected) so the badge refreshes.
                pppp_went_dormant = pppp_was_connected and probe_result is None
                probe_success_fresh = (
                    probe_result is True
                    and last_probe_time > 0
                    and (mono_now - last_probe_time) <= PROBE_SUCCESS_FRESH_SEC
                )
                # A stale successful probe should only stop cached-green badges; it should not
                # cause another passive probe by itself or the UI loops while video is off.
                should_probe = (mqtt_stale or mqtt_recovered or probe_result is False or pppp_went_dormant) and (
                    mono_now - last_probe_time
                ) > next_interval
                if should_probe:
                    reason = (
                        "PPPP service stopped"
                        if pppp_went_dormant
                        else "MQTT recovered"
                        if mqtt_recovered
                        else "MQTT stale"
                        if mqtt_stale
                        else "retry after fail"
                    )
                    _maybe_start_pppp_probe(reason, printer_index=printer_index)

                if probe_success_fresh:
                    current_status = "connected"
                    current_source = "probe"
                elif probe_result is False:
                    current_status = "disconnected"
                    current_source = "probe"
                elif pppp is not None and getattr(pppp, "wanted", False) and pppp_was_connected:
                    # Service is still wanted but lost its PPPP connection.
                    current_status = "disconnected"
                    current_source = "service"
                elif pppp is not None and getattr(pppp, "wanted", False):
                    # Wanted but not connected yet: first handshake in progress.
                    current_status = "connecting"
                    current_source = "service"
                else:
                    # Service not running or connecting for the first time → dormant.
                    current_status = "dormant"
                    if pppp is None or not getattr(pppp, "wanted", False):
                        pppp_was_connected = False

            if (
                current_status != last_status
                or current_source != last_source
                or (current_status == "connected" and now - last_keepalive >= 10.0)
            ):
                sock.send(json.dumps({"status": current_status, "source": current_source}))
                last_status = current_status
                last_source = current_source
                if current_status == "connected":
                    last_keepalive = now

            time.sleep(1.0)
    except ConnectionClosed:
        log.debug("WebSocket connection closed by client")
    except Exception as e:
        log.warning(f"Error in PPPP state websocket handler: {e}")
        log.info("Stack trace:", exc_info=True)
    finally:
        try:
            probe = runtime._get_pppp_probe_state(printer_index)
            with app.pppp_probe_lock:
                probe["client_count"] = max(0, int(probe["client_count"]) - 1)
        except Exception as exc:
            log.debug(f"PPPP state cleanup failed: {exc}")
        log.debug("PPPP state websocket handler ending")


@sock.route("/ws/upload")
def upload(sock):
    """
    Provides upload progress updates through websocket
    """
    if not app.config["login"] or app.config.get("unsupported_device"):
        return
    if not auth._validate_ws_auth(sock):
        return

    try:
        for data in app.svc.stream("filetransfer", maxsize=runtime.UPLOAD_STREAM_QUEUE_MAX):
            sock.send(json.dumps(data))
    except ConnectionClosed:
        log.debug("/ws/upload closed by client")
    except OSError as exc:
        log.debug(f"/ws/upload closed during send: {exc}")
    except Exception as exc:
        log.warning(f"/ws/upload error: {exc}")
        log.info("Stack trace:", exc_info=True)


@sock.route("/ws/ctrl")
def ctrl(sock):
    """
    Handles controlling of light and video quality through websocket
    """
    if not app.config["login"]:
        return
    printer_index = runtime._requested_printer_index()
    if runtime._printer_is_unsupported(printer_index=printer_index):
        return
    if not auth._validate_ws_auth(sock):
        return

    # send a response on connect, to let the client know the connection is ready
    sock.send(json.dumps({"ankerctl": 1}))
    vq = runtime.get_video_service(printer_index)
    if vq:
        profile_id = getattr(vq, "saved_video_profile_id", None)
        if profile_id is None:
            profile_id = web.service.video.VIDEO_PROFILE_DEFAULT_ID
        sock.send(json.dumps({"video_profile": profile_id}))

    while True:
        try:
            data = sock.receive()
            if data is None:
                break
            msg = json.loads(data)
        except ConnectionClosed:
            break
        except (json.JSONDecodeError, TypeError) as exc:
            log.warning(f"/ws/ctrl: malformed message, ignoring: {exc}")
            continue
        except Exception as exc:
            log.warning(f"/ws/ctrl: unexpected error, ignoring: {exc}")
            continue
        if not isinstance(msg, dict):
            # JSON 123, null or "light" parsed fine and then crashed the handler (BUG-21).
            log.warning(f"/ws/ctrl: expected a JSON object, ignoring: {type(msg).__name__}")
            continue

        if "light" in msg:
            if isinstance(msg["light"], bool):
                runtime.set_printer_light_state(msg["light"], printer_index)
            else:
                log.warning(f"Invalid 'light' value (expected bool): {msg['light']!r}")

        if "video_profile" in msg:
            if isinstance(msg["video_profile"], str):
                with runtime.borrow_videoqueue(printer_index) as vq:
                    vq.api_video_profile(msg["video_profile"])
            else:
                log.warning(f"Invalid 'video_profile' value (expected str): {msg['video_profile']!r}")
        elif "quality" in msg:
            if isinstance(msg["quality"], int) and not isinstance(msg["quality"], bool):
                with runtime.borrow_videoqueue(printer_index) as vq:
                    vq.api_video_mode(msg["quality"])
            else:
                log.warning(f"Invalid 'quality' value (expected int): {msg['quality']!r}")

        if "video_enabled" in msg:
            if not isinstance(msg["video_enabled"], bool):
                log.warning(f"Invalid 'video_enabled' value (expected bool): {msg['video_enabled']!r}")
                continue
            vq = runtime.get_video_service(printer_index)
            if vq:
                vq.set_video_enabled(msg["video_enabled"])


@app.get("/")
def app_root():
    """
    Renders the html template for the root route, which is the homepage of the Flask app
    """
    # With an API key configured, an unauthenticated browser gets a locked page: the full
    # template embeds the account email, printer serials, LAN IPs, MACs, P2P identifiers and
    # the install path (SEC-05), and its API calls would be refused anyway.
    api_key = app.config.get("api_key")
    header_key = request.headers.get("X-Api-Key")
    header_ok = bool(api_key and header_key and secrets.compare_digest(header_key, api_key))
    if api_key and not header_ok and not auth._session_is_authenticated():
        return render_template("locked.html")
    config = app.config["config"]
    with config.open() as cfg:
        printers_list = []
        active_printer_index = runtime._service_printer_index(app.config.get("printer_index", 0))
        if cfg:
            anker_config = str(web.config.config_show(cfg))
            config_existing_email = cfg.account.email if cfg.account else ""
            cloud_account = cli.model.has_cloud_account(cfg)
            account_user_id_missing = not (cfg.account and cfg.account.user_id)
            printers = getattr(cfg, "printers", []) or []
            if printers and not (0 <= active_printer_index < len(printers)):
                active_printer_index = 0
            printer = printers[active_printer_index] if printers else None
            if not printers:
                anker_config = (
                    "No printers are configured for this account. "
                    "Import from eufyMake Studio or log in again from Setup."
                )
            upload_rate_mbps, upload_rate_source = cli.util.resolve_upload_rate_mbps_with_source(cfg)
            upload_rate_config = getattr(cfg, "upload_rate_mbps", None)
            country = cfg.account.country if cfg.account else ""
            for i, p in enumerate(printers):
                printers_list.append(
                    {
                        "index": i,
                        "name": p.name,
                        "sn": p.sn,
                        "model": p.model,
                        "supported": p.model not in runtime.UNSUPPORTED_PRINTERS,
                    }
                )
        else:
            anker_config = "No printers found, please load your login config..."
            config_existing_email = ""
            cloud_account = None
            account_user_id_missing = False
            printer = None
            upload_rate_mbps = None
            upload_rate_config = None
            upload_rate_source = None
            country = ""

        active_camera = (
            runtime._resolve_camera_settings(cfg, printer_index=active_printer_index)
            if cfg
            else runtime._resolve_camera_settings(None)
        )
        printer_video_supported = bool(app.config.get("video_supported", False) and printer is not None)
        show_camera_ffmpeg_warning = bool(
            printer_video_supported or (active_camera.get("external") or {}).get("configured")
        )

        request_host, request_port = auth._split_request_host(request.host)
        nozzle_max_temp = (
            filament_swap._hotend_nozzle_max_c(cfg, printer_index=active_printer_index)
            if cfg
            else cli.model.HOTEND_STANDARD_NOZZLE_MAX_C
        )

        return render_template(
            "index.html",
            request_host=request_host,
            request_port=request_port,
            nozzle_max_temp=nozzle_max_temp,
            configure=bool(app.config["login"] and printer is not None),
            login_file_path=web.platform.login_path(web.platform.current_platform()),
            anker_config=anker_config,
            config_existing_email=config_existing_email,
            cloud_account=cloud_account,
            account_user_id_missing=account_user_id_missing,
            country_codes=_COUNTRY_CODES_JSON,
            current_country=country,
            video_supported=printer_video_supported,
            printer_video_supported=printer_video_supported,
            camera_features_available=bool(active_camera.get("feature_available")),
            active_camera=active_camera,
            show_camera_ffmpeg_warning=show_camera_ffmpeg_warning,
            ffmpeg_available=runtime._ffmpeg_available(),
            upload_rate_mbps=upload_rate_mbps,
            upload_rate_config=upload_rate_config,
            upload_rate_source=upload_rate_source,
            upload_rate_env=os.getenv("UPLOAD_RATE_MBPS"),
            upload_rate_choices=UPLOAD_RATE_MBPS_CHOICES,
            printer=printer,
            video_profiles=web.service.video.VIDEO_PROFILES,
            video_profile_default=web.service.video.VIDEO_PROFILE_DEFAULT_ID,
            printers=printers_list,
            active_printer_index=active_printer_index,
            printer_index_locked=app.config.get("printer_index_locked", False),
            unsupported_device=app.config.get("unsupported_device", False),
            ankerctl_root=os.path.realpath(ROOT_DIR),
        )


@app.get("/api/health")
def app_api_health():
    """Lightweight liveness probe — always returns 200 OK (no auth required)."""
    return {"status": "ok"}


@app.get("/api/printers")
def app_api_printers():
    """Return list of configured printers and the currently active index."""
    config = app.config["config"]
    with config.open() as cfg:
        printers = []
        if cfg:
            for i, p in enumerate(cfg.printers):
                printers.append(
                    {
                        "index": i,
                        "name": p.name,
                        "sn": p.sn,
                        "model": p.model,
                        "ip_addr": p.ip_addr,
                        "supported": p.model not in runtime.UNSUPPORTED_PRINTERS,
                    }
                )
        return jsonify(
            {
                "printers": printers,
                "active_index": app.config["printer_index"],
                "locked": app.config.get("printer_index_locked", False),
            }
        )


@app.post("/api/printers/lan-search")
def app_api_printers_lan_search():
    """Broadcast LAN search, persist matching printer IPs, and report findings."""
    config = app.config["config"]
    with config.open() as cfg:
        if not cfg or not getattr(cfg, "printers", None):
            return jsonify({"error": "No printers configured"}), 400
        active_index = app.config.get("printer_index", 0)
        active_printer = cfg.printers[active_index] if active_index < len(cfg.printers) else None

    discovered = cli.pppp.lan_search(config, timeout=1.0, dumpfile=app.config.get("pppp_dump"))
    if not discovered:
        return jsonify(
            {
                "error": "No printers responded within timeout. Are you connected to the same network as the printer?",
            }
        ), 404

    active_result = None
    if active_printer:
        for result in discovered:
            if result["duid"] == active_printer.p2p_duid:
                active_result = result
                break

    return jsonify(
        {
            "status": "ok",
            "discovered": discovered,
            "saved_count": sum(1 for item in discovered if item["persisted"]),
            "active_printer": {
                "name": getattr(active_printer, "name", None),
                "duid": getattr(active_printer, "p2p_duid", None),
                "ip_addr": active_result["ip_addr"] if active_result else getattr(active_printer, "ip_addr", ""),
                "updated": bool(active_result),
            },
        }
    )


@app.post("/api/printers/active")
def app_api_set_active_printer():
    """Switch the active printer. Blocked when PRINTER_INDEX env var is set."""
    if app.config.get("printer_index_locked"):
        return jsonify({"error": "Printer selection locked by PRINTER_INDEX environment variable"}), 403

    payload = request.get_json(silent=True) or {}
    new_index = payload.get("index")
    if not isinstance(new_index, int):
        return jsonify({"error": "Missing or invalid 'index' parameter"}), 400

    config = app.config["config"]
    # Serializes concurrent switch requests so register()/unregister() (unlocked
    # in ServiceManager) and the config read-modify-write can't interleave.
    with app.printer_switch_lock:
        with config.open() as cfg:
            if not cfg or new_index < 0 or new_index >= len(cfg.printers):
                return jsonify({"error": f"Printer index {new_index} out of range"}), 400

            # Block switching to an unsupported device (e.g. eufyMake E1 UV printer)
            if cfg.printers[new_index].model in runtime.UNSUPPORTED_PRINTERS:
                return jsonify({"error": f"Device {cfg.printers[new_index].model} is not supported by ankerctl"}), 403

            printer = cfg.printers[new_index]
            video_supported = printer.model not in runtime.PRINTERS_WITHOUT_CAMERA
            unsupported = printer.model in runtime.UNSUPPORTED_PRINTERS

        old_index = app.config["printer_index"]
        if new_index == old_index:
            return jsonify({"status": "ok", "message": "Already active"})

        # Update in-memory state
        app.config["printer_index"] = new_index
        app.config["video_supported"] = video_supported
        app.config["unsupported_device"] = unsupported

        # Persist selection to config file
        with config.modify() as cfg:
            cfg.active_printer_index = new_index

        rich_service_manager = (
            hasattr(app.svc, "svcs") and hasattr(app.svc, "register") and hasattr(app.svc, "unregister")
        )
        if rich_service_manager:
            # Per-printer video/PPPP services stay attached to their own printer so
            # background timelapses can continue even when the UI switches printers.
            register_services(app)
        else:
            restart_all = getattr(app.svc, "restart_all", None)
            if restart_all is not None:
                restart_all(await_ready=False)

    log.info(f"Switched active printer: index {old_index} -> {new_index} ({printer.name})")
    return jsonify({"status": "ok", "printer": {"index": new_index, "name": printer.name, "sn": printer.sn}})


@app.get("/api/version")
def app_api_version():
    """
    Returns the version details of api and server as dictionary

    Returns:
        A dictionary containing version details of api and server
    """
    return {"api": "0.1", "server": "1.9.0", "text": "OctoPrint 1.9.0"}


def _queue_post_reload_flash(message: str, category: str = "info"):
    session["post_reload_flash"] = {"message": message, "category": category}


def _config_import_status_message(action: str, source: str):
    prefix = f"Configuration {action}"
    if source:
        prefix += f" from {source}"

    try:
        with app.config["config"].open() as cfg:
            account = getattr(cfg, "account", None) if cfg else None
            printers = list(getattr(cfg, "printers", []) or []) if cfg else []
    except Exception:
        return prefix + "."

    details = []
    email = getattr(account, "email", "") if account else ""
    if email:
        details.append(f"for {email}")

    if printers:
        printer_count = len(printers)
        label = "printer" if printer_count == 1 else "printers"
        details.append(f"with {printer_count} {label}")

    if details:
        return prefix + " " + " ".join(details) + "."
    return prefix + "."


def _mint_session_for_browser():
    """Sign the browser in after a setup action, but never for API-key clients (SEC-10).

    A request that carried the key itself (X-Api-Key header or ?apikey=) authorises that
    request only; only a browser session (or an install without any key) gets a session.
    """
    if request.headers.get("X-Api-Key") or request.args.get("apikey"):
        return
    auth._mark_session_authenticated()


@app.post("/api/ankerctl/config/upload")
def app_api_ankerctl_config_upload():
    """
    Handles the uploading of configuration file to Flask server

    Returns:
        A HTML redirect response
    """
    # Check the declared size before touching request.files: Werkzeug would otherwise parse a
    # body of up to MAX_CONTENT_LENGTH into a temporary file first (SEC-06).
    limit = web.config.MAX_LOGIN_FILE_BYTES + 64 * 1024  # file plus multipart framing
    if request.content_length is None or request.content_length > limit:
        return {
            "error": f"Login file is too large (must be under {web.config.MAX_LOGIN_FILE_BYTES // (1024 * 1024)}MB)"
        }, 413
    if "login_file" not in request.files:
        return web.util.flash_redirect(url_for("app_root"), "No file found", "danger")
    file = request.files["login_file"]

    try:
        web.config.config_import(file, app.config["config"])
        _mint_session_for_browser()
        _queue_post_reload_flash(_config_import_status_message("imported", "selected login file"), "success")
        return web.util.flash_redirect(_reload_url())
    except web.config.ConfigImportError as err:
        log.exception(f"Config import failed: {err}")
        return web.util.flash_redirect(url_for("app_root"), f"Config import failed: {err}", "danger")
    except Exception as err:
        log.exception(f"Config import failed: {err}")
        return web.util.flash_redirect(
            url_for("app_root"), "An unexpected error occurred. Check server logs for details.", "danger"
        )


@app.post("/api/ankerctl/config/import-slicer")
def app_api_ankerctl_config_import_slicer():
    """
    Auto-detect and import the active slicer login cache from the local machine.
    """
    login_path = web.platform.autodetect_login_path()
    if not login_path:
        return web.util.flash_redirect(
            url_for("app_root"),
            "Could not auto-detect the slicer cache. Make sure eufyMake Studio is open and signed in, then try again.",
            "danger",
        )

    try:
        with open(login_path, "rb") as fh:
            web.config.config_import(SimpleNamespace(stream=fh), app.config["config"])
        _mint_session_for_browser()
        _queue_post_reload_flash(_config_import_status_message("imported", "open eufyMake Studio"), "success")
        return web.util.flash_redirect(_reload_url())
    except web.config.ConfigImportError as err:
        log.exception(f"Slicer cache import failed: {err}")
        return web.util.flash_redirect(
            url_for("app_root"),
            f"Slicer cache import failed: {err}",
            "danger",
        )
    except Exception as err:
        log.exception(f"Slicer cache import failed: {err}")
        return web.util.flash_redirect(
            url_for("app_root"),
            "An unexpected error occurred while importing from the slicer cache. Check server logs for details.",
            "danger",
        )


@app.post("/api/ankerctl/config/login")
def app_api_ankerctl_config_login():
    form_data = request.form.to_dict()

    for key in ["login_email", "login_password", "login_country"]:
        if key not in form_data:
            return jsonify({"error": f"Error: Missing form entry '{key}'"})

    login_email = (form_data.get("login_email") or "").strip()
    login_country = (form_data.get("login_country") or "").strip().upper()

    if not cli.countrycodes.code_to_country(login_country):
        return jsonify({"error": f"Error: Invalid country code '{login_country}'"})

    try:
        web.config.config_login(
            login_email,
            form_data["login_password"],
            login_country,
            form_data.get("login_captcha_id", ""),
            form_data.get("login_captcha_text", ""),
            app.config["config"],
        )
        _mint_session_for_browser()
        _queue_post_reload_flash(_config_import_status_message("fetched", "AnkerMake server"), "success")
        return jsonify({"redirect": _reload_url()})
    except web.config.ConfigImportError as err:
        if err.captcha:
            return jsonify({"captcha_id": err.captcha["id"], "captcha_url": err.captcha["img"]})
        err_message = str(err)
        log.exception(f"Config login failed: {err_message}")
        return jsonify({"error": f"Login failed: {err_message}"})
    except Exception as err:
        log.exception(f"Config login failed: {err}")
        return jsonify({"error": "An unexpected error occurred while logging in. Check server logs for details."})


# One backup export, restore or manual save at a time: scrypt costs 32 MiB, an upload up to
# 64 MB, and two concurrent saves would race on default.json. Busy requests get 429 before
# their body is parsed.
_backup_crypto_lock = threading.Lock()
_BACKUP_BUSY = ({"error": "Another backup export, restore or manual setup is running; try again shortly"}, 429)
_SMALL_FORM_MAX_BYTES = 64 * 1024


def _clamp_request_limit(limit):
    """Lower the per-request body limit to ``limit``; never raise it above MAX_CONTENT_LENGTH.

    The operator's UPLOAD_MAX_MB (MAX_CONTENT_LENGTH) may already be lower. Returns the limit
    now in force; Werkzeug enforces it while reading, also for chunked bodies.
    """
    current = request.max_content_length
    effective = limit if current is None else min(current, limit)
    request.max_content_length = effective
    return effective


def _small_form_too_large():
    """413 for a form body above 64 KiB or without Content-Length, before Werkzeug reads it.

    A chunked body has no Content-Length, so it is refused outright; the per-request limit is
    also set so Werkzeug stops reading at 64 KiB whatever the header claims.
    """
    limit = _clamp_request_limit(_SMALL_FORM_MAX_BYTES)
    length = request.content_length
    if length is None or length > limit:
        return {"error": "Request body too large or without Content-Length"}, 413
    return None


@app.post("/api/ankerctl/config/export")
def app_api_ankerctl_config_export():
    """Download an encrypted backup of the config, print history and filament profiles.

    The archive carries the printer keys the AnkerMake cloud issued, so the web export always
    encrypts, and it is refused while no API key protects the web UI (anyone on the network
    could otherwise download the keys). The passphrase is never logged or echoed.
    """
    if not app.config.get("api_key"):
        return {
            "error": "Set an API key first (ankerctl config set-password): the backup contains the printer keys"
        }, 403
    too_large = _small_form_too_large()
    if too_large:
        return too_large
    if not _backup_crypto_lock.acquire(blocking=False):
        return _BACKUP_BUSY
    try:
        passphrase = request.form.get("passphrase", "")
        data = cli.backup.export_bytes(app.config["config"].config_root, passphrase=passphrase)
    except cli.backup.BackupError as err:
        return {"error": str(err)}, 400
    finally:
        _backup_crypto_lock.release()
    log.info("Configuration backup exported (%d bytes, encrypted)", len(data))
    stamp = time.strftime("%Y%m%d-%H%M%S")
    resp = Response(data, mimetype="application/octet-stream")
    resp.headers["Content-Disposition"] = f'attachment; filename="ankerctl-backup-{stamp}.ankerctl"'
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.post("/api/ankerctl/config/import")
def app_api_ankerctl_config_import():
    """Restore a backup made by export (web or CLI), with no cloud call.

    Answers 409 with ``confirm_required`` when a configuration exists and the form did not
    set ``confirm_overwrite``; the replaced state is kept under ``backups/`` in the config
    directory. Success returns the one-time service reload URL.
    """
    too_large = {"error": f"Backup file is too large (max {cli.backup.MAX_ARCHIVE_BYTES // (1024 * 1024)} MB)"}, 413
    # Check the declared size before touching request.files (SEC-06).
    limit = _clamp_request_limit(cli.backup.MAX_ARCHIVE_BYTES + 64 * 1024)
    if request.content_length is None or request.content_length > limit:
        return too_large
    if not _backup_crypto_lock.acquire(blocking=False):
        return _BACKUP_BUSY
    try:
        upload = request.files.get("backup_file")
        if upload is None:
            return {"error": "No backup file selected"}, 400
        blob = upload.stream.read(cli.backup.MAX_ARCHIVE_BYTES + 1)
        if len(blob) > cli.backup.MAX_ARCHIVE_BYTES:
            return too_large
        passphrase = request.form.get("passphrase") or None
        confirmed = request.form.get("confirm_overwrite") in ("1", "on", "true", "yes")
        summary = cli.backup.restore(app.config["config"], blob, passphrase=passphrase, overwrite=confirmed)
        log.info("Configuration restored from backup (%d printer(s))", summary["printers"])
        # Open connections must see the restored schema now, not only after a reload (which a
        # cookie-less API client never follows). Still under the lock, so another import or a
        # manual save cannot rewrite the files while they are re-opened.
        failures = _reinit_databases()
    except cli.backup.ConfirmationRequired as err:
        return {"error": str(err), "confirm_required": True}, 409
    except cli.backup.BackupError as err:
        return {"error": str(err)}, 400
    finally:
        _backup_crypto_lock.release()
    _mint_session_for_browser()
    result = {"redirect": _reload_url()}
    if failures:
        result["warning"] = (
            "Restored, but re-opening a database failed (" + "; ".join(failures) + "). Restart ankerctl."
        )
        _queue_post_reload_flash(result["warning"], "warning")
    else:
        _queue_post_reload_flash(
            f"Configuration restored from backup with {summary['printers']} printer(s).", "success"
        )
    return result


@app.post("/api/ankerctl/config/manual")
def app_api_ankerctl_config_manual():
    """Save a configuration entered by hand ("Offline / manual"), with no cloud call.

    Same validation as ``ankerctl config manual``. A field error answers 400 with the field's
    name; the submitted value is never echoed. Replacing a config needs ``confirm_overwrite``
    (409 ``confirm_required`` otherwise) and keeps the old state under ``backups/``.
    """
    too_large = _small_form_too_large()
    if too_large:
        return too_large
    if not _backup_crypto_lock.acquire(blocking=False):
        return _BACKUP_BUSY
    try:
        form = request.form
        try:
            cfg = cli.config.build_manual_config(
                **{
                    field: form.get(f"manual_{field}", "")
                    for field in (
                        "sn",
                        "mqtt_key",
                        "p2p_duid",
                        "p2p_key",
                        "ip_addr",
                        "user_id",
                        "email",
                        "region",
                        "name",
                        "model",
                    )
                }
            )
        except cli.config.ManualConfigError as err:
            return {"error": f"Invalid {err}", "field": err.field}, 400
        confirmed = form.get("confirm_overwrite") in ("1", "on", "true", "yes")
        cli.config.save_manual_config(app.config["config"], cfg, overwrite=confirmed)
    except cli.backup.ConfirmationRequired as err:
        return {"error": str(err), "confirm_required": True}, 409
    except cli.backup.BackupError as err:
        return {"error": str(err)}, 400
    finally:
        _backup_crypto_lock.release()
    log.info("Manual configuration saved (no cloud account)")
    _mint_session_for_browser()
    _queue_post_reload_flash("Manual configuration saved. Cloud-only features are unavailable.", "success")
    return {"redirect": _reload_url()}


def _reload_url():
    """URL of the service reload with a one-time token bound to this session (SEC-12).

    The reload is a GET (ankerctl redirects there after a config import), so it must not be
    triggerable by an <img>, prefetch or foreign link: only URLs issued here carry the token.
    """
    token = secrets.token_urlsafe(16)
    session["reload_token"] = token
    return url_for("app_api_ankerctl_server_reload", token=token)


@app.context_processor
def _inject_reload_url():
    return {"reload_url": _reload_url}


@app.context_processor
def _inject_ankerctl_version():
    return {"ankerctl_version": cli.version.display_version()}


def _reinit_databases():
    """Re-open the databases a backup restore may have replaced; return failure descriptions.

    Runs schema creation and migrations once per database file; further stores on the same
    file (several printers share history.db) only reconnect. The service list is snapshotted
    under the service manager's lock. Failures are logged and returned, never swallowed.
    """
    from contextlib import nullcontext

    lock = getattr(app.svc, "_lock", None)
    with lock if lock is not None else nullcontext():
        services = list(getattr(app.svc, "svcs", {}).values())
    stores = [getattr(app, "filaments", None)] + [getattr(svc, "_history", None) for svc in services]
    migrated = set()
    failures = []
    for store in stores:
        if store is None or not hasattr(store, "reinit_schema"):
            continue
        path = os.fspath(getattr(store, "_db_path", None) or getattr(store, "db_path", "") or "")
        key = os.path.realpath(path) if path and path != ":memory:" else id(store)
        first = key not in migrated
        migrated.add(key)
        try:
            store.reinit_schema(migrate=first)
        except Exception as err:
            name = os.path.basename(path) or type(store).__name__
            log.error("Re-initialising %s (%s) failed: %s", type(store).__name__, name, err)
            failures.append(f"{name}: {type(err).__name__}: {err}")
    return failures


@app.get("/api/ankerctl/server/reload")
def app_api_ankerctl_server_reload():
    """
    Reloads the Flask server

    Returns:
        A HTML redirect response
    """
    expected = session.pop("reload_token", None)
    supplied = request.args.get("token", "")
    if not (expected and supplied and secrets.compare_digest(supplied, expected)):
        return {"error": "Reload link expired or invalid; reload from the Setup page."}, 403
    config = app.config["config"]

    with config.open() as cfg:
        app.config["login"] = bool(cfg)
        if not cfg:
            return web.util.flash_redirect(url_for("app_root"), "No printers found in config", "warning")
        pending_flash = session.pop("post_reload_flash", None)
        if "_flashes" in session:
            session["_flashes"].clear()

        printer_index = app.config.get("printer_index", 0)
        if not 0 <= printer_index < len(cfg.printers):
            # The reloaded config has fewer printers than before; fall back to the first.
            log.warning(
                f"Active printer index {printer_index} is out of range for "
                f"{len(cfg.printers)} configured printer(s); using printer 0"
            )
            printer_index = 0
            app.config["printer_index"] = printer_index
        active_model = cfg.printers[printer_index].model if printer_index < len(cfg.printers) else None
        app.config["video_supported"] = bool(active_model and active_model not in runtime.PRINTERS_WITHOUT_CAMERA)
        unsupported = active_model in runtime.UNSUPPORTED_PRINTERS
        app.config["unsupported_device"] = unsupported
        if unsupported:
            log.warning(
                f"Active device {active_model} is not supported by ankerctl — "
                "only supported printers will get background MQTT observers."
            )

        # Always reconcile: register_services() is idempotent, adds services for newly
        # added printers and stops those of printers no longer in the config.
        register_services(app)

        # Re-open the databases while every worker is stopped: a backup restore may have
        # replaced them (older schema, no seed rows).
        reinit_failures = []
        try:
            app.svc.restart_all(await_ready=False, before_start=lambda: reinit_failures.extend(_reinit_databases()))
        except Exception as err:
            log.exception(err)
            return web.util.flash_redirect(url_for("app_root"), f"Ankerctl could not be reloaded: {err}", "danger")
        if reinit_failures:
            return web.util.flash_redirect(
                url_for("app_root"),
                "Reloaded, but re-opening a database failed (" + "; ".join(reinit_failures) + "). Restart ankerctl.",
                "warning",
            )

        if pending_flash and pending_flash.get("message"):
            return web.util.flash_redirect(
                url_for("app_root"),
                pending_flash["message"],
                pending_flash.get("category", "success"),
            )
        return web.util.flash_redirect(url_for("app_root"), "Ankerctl reloaded successfully", "success")


@app.post("/api/ankerctl/config/upload-rate")
def app_api_ankerctl_config_upload_rate():
    config = app.config["config"]
    if "upload_rate_mbps" not in request.form:
        return {"error": "upload_rate_mbps missing"}, 400

    try:
        rate_limit_mbps = int(request.form["upload_rate_mbps"])
    except ValueError:
        return {"error": "upload_rate_mbps must be an integer"}, 400

    if rate_limit_mbps not in UPLOAD_RATE_MBPS_CHOICES:
        return {"error": f"upload_rate_mbps must be one of {', '.join(map(str, UPLOAD_RATE_MBPS_CHOICES))}"}, 400

    with config.modify() as cfg:
        if not cfg:
            return {"error": "No printers configured"}, 400
        cfg.upload_rate_mbps = rate_limit_mbps

    with config.open() as cfg:
        effective_rate_mbps, effective_rate_source = cli.util.resolve_upload_rate_mbps_with_source(cfg)

    return {
        "status": "ok",
        "upload_rate_mbps": rate_limit_mbps,
        "effective_upload_rate_mbps": effective_rate_mbps,
        "effective_upload_rate_source": effective_rate_source,
    }


# Write-only secrets in settings responses (SEC-14): GET returns this placeholder and a *_set
# flag; a POST carrying the placeholder back keeps the stored value.
_SECRET_MASK = "********"  # noqa: S105 -- the placeholder shown instead of a secret
_HA_SECRET_FIELDS = ("mqtt_password", "ha_token")
_APPRISE_SECRET_FIELDS = ("key",)


def _mask_secrets(data, fields):
    out = dict(data or {})
    for field in fields:
        out[f"{field}_set"] = bool(out.get(field))
        if out.get(field):
            out[field] = _SECRET_MASK
    return out


def _drop_masked_secrets(payload, fields):
    return {k: v for k, v in payload.items() if not (k in fields and v == _SECRET_MASK)}


# Where each secret is sent. Keeping a secret (posting the mask) while changing its destination
# would let a key holder send the stored secret to a host of their choice (T-02.9-01).
_SECRET_DESTINATIONS = {
    "key": ("server_url",),
    "mqtt_password": ("mqtt_host", "mqtt_port"),
    "ha_token": ("ha_base_url",),
}


def _masked_secret_redirect(payload, current, fields):
    """An error response when ``payload`` keeps a stored secret but changes where it goes.

    A secret is kept when it is posted as the mask or left out; only a new value may travel
    to a new destination. With no stored secret there is nothing to protect.
    """
    for field in fields:
        if field in payload and payload[field] != _SECRET_MASK:
            continue  # a new secret (or an explicit empty one) goes with the new destination
        if not current.get(field):
            continue
        for destination in _SECRET_DESTINATIONS.get(field, ()):
            new = str(payload.get(destination, "")).strip()
            if destination in payload and new != str(current.get(destination, "")).strip():
                return {
                    "error": f"Changing {destination} needs the {field} entered again (the stored one is not "
                    f"sent to a new destination)"
                }, 400
    return None


@app.get("/api/notifications/settings")
def app_api_notifications_settings():
    config = app.config["config"]
    with config.open() as cfg:
        if not cfg:
            return {"error": "No printers configured"}, 400
        apprise_config = _resolve_apprise(cfg)

    return {"apprise": _mask_secrets(apprise_config, _APPRISE_SECRET_FIELDS)}


@app.post("/api/notifications/settings")
def app_api_notifications_settings_update():
    config = app.config["config"]
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return {"error": "Invalid JSON payload"}, 400

    apprise_payload = payload.get("apprise") if "apprise" in payload else payload
    if not isinstance(apprise_payload, dict):
        return {"error": "Invalid apprise payload"}, 400
    raw_apprise_payload = apprise_payload
    apprise_payload = _drop_masked_secrets(apprise_payload, _APPRISE_SECRET_FIELDS)

    with config.modify() as cfg:
        if not cfg:
            return {"error": "No printers configured"}, 400
        notifications = _resolve_notifications(cfg)
        apprise_config = _resolve_apprise(cfg)
        refused = _masked_secret_redirect(raw_apprise_payload, apprise_config, _APPRISE_SECRET_FIELDS)
        if refused:
            return refused
        apprise_config = _deep_update(apprise_config, apprise_payload)
        apprise_config = merge_dict_defaults(apprise_config, default_apprise_config())
        notifications["apprise"] = apprise_config
        cfg.notifications = notifications

    return {"status": "ok", "apprise": _mask_secrets(apprise_config, _APPRISE_SECRET_FIELDS)}


@app.post("/api/notifications/test")
def app_api_notifications_test():
    config = app.config["config"]
    payload = request.get_json(silent=True)
    apprise_payload = None
    if isinstance(payload, dict):
        apprise_payload = payload.get("apprise") if "apprise" in payload else payload
        if apprise_payload is not None and not isinstance(apprise_payload, dict):
            return {"error": "Invalid apprise payload"}, 400
    raw_apprise_payload = apprise_payload
    if isinstance(apprise_payload, dict):
        apprise_payload = _drop_masked_secrets(apprise_payload, _APPRISE_SECRET_FIELDS)

    with config.open() as cfg:
        if not cfg:
            return {"error": "No printers configured"}, 400
        apprise_config = _resolve_apprise(cfg)
    if isinstance(raw_apprise_payload, dict):
        refused = _masked_secret_redirect(raw_apprise_payload, apprise_config, _APPRISE_SECRET_FIELDS)
        if refused:
            return refused

    if apprise_payload is not None:
        apprise_config = _deep_update(apprise_config, apprise_payload)
        apprise_config = merge_dict_defaults(apprise_config, default_apprise_config())

    # Use explicit settings for snapshot generation test
    from web.notifications import AppriseNotifier

    notifier = AppriseNotifier(config, settings=apprise_config)
    attachments, cleanup = notifier.build_attachments()

    try:
        client = AppriseClient(apprise_config)
        # Manually send via _post to bypass event checks for testing
        ok, message = client._post(
            "Ankerctl Test", "Test notification sent from ankerctl settings page.", attachments=attachments
        )
    finally:
        notifier.cleanup_attachments(cleanup)
    if ok:
        return {"status": "ok", "message": message}
    return {"error": message}, 400


def _add_camera_source_urls(integration, camera_config, base, suffix):
    """Per-source stream URLs when the printer camera and an external one both exist.

    resolve_camera_settings() keeps the flag at external.configured; the old check read a
    top-level "external_configured" key that never exists, so these URLs were never offered
    (BUG-21). Returns True when it added them.
    """
    external = camera_config.get("external") or {}
    if not (camera_config.get("printer_supported") and external.get("configured")):
        return False
    integration["printer_stream_url"] = f"{base}/api/camera/stream{suffix}&source=printer"
    integration["external_stream_url"] = f"{base}/api/camera/stream{suffix}&source=external"
    return True


def _enrich_camera_integration(camera_config, printer_index):
    integration = dict(camera_config.get("integration") or {})
    ffmpeg_path = runtime._ffmpeg_path()
    integration["ffmpeg_available"] = bool(ffmpeg_path)
    api_key = app.config.get("api_key")
    integration["api_key_required"] = bool(api_key)
    base = request.host_url.rstrip("/")
    pi = int(printer_index)
    suffix = f"?printer_index={pi}"
    if api_key:
        # A placeholder, never the key: these URLs are shown for copying into Home Assistant
        # or Frigate, and a settings response must not hand out the master key (SEC-08).
        suffix += "&apikey=YOUR_API_KEY"
    integration["stream_url"] = f"{base}/api/camera/stream{suffix}"
    integration["snapshot_url"] = f"{base}/api/snapshot{suffix}"
    if not _add_camera_source_urls(integration, camera_config, base, suffix):
        integration["printer_stream_url"] = None
        integration["external_stream_url"] = None
    return {**camera_config, "integration": integration}


@app.get("/api/settings/camera")
def app_api_settings_camera():
    config = app.config["config"]
    printer_index = runtime._requested_printer_index()
    with config.open() as cfg:
        if not cfg:
            return {"error": "No printers configured"}, 400
        camera_config = runtime._resolve_camera_settings(cfg, printer_index=printer_index)
    return {"camera": _enrich_camera_integration(camera_config, printer_index)}


@app.post("/api/settings/camera")
def app_api_settings_camera_update():
    config = app.config["config"]
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return {"error": "Invalid JSON payload"}, 400

    camera_payload = payload.get("camera") if "camera" in payload else payload
    if not isinstance(camera_payload, dict):
        return {"error": "Invalid camera payload"}, 400

    printer_index = runtime._requested_printer_index()
    with config.modify() as cfg:
        if not cfg:
            return {"error": "No printers configured"}, 400
        try:
            camera_config = web.camera.update_camera_settings(cfg, printer_index, camera_payload)
        except ValueError as exc:
            return {"error": str(exc)}, 400

    return {"status": "ok", "camera": _enrich_camera_integration(camera_config, printer_index)}


@app.post("/api/settings/launcher-bat")
def app_api_settings_launcher_bat():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return {"error": "Invalid JSON payload"}, 400

    install_dir = payload.get("install_dir")
    try:
        script = _build_windows_launcher_bat(install_dir)
    except ValueError as exc:
        return {"error": str(exc)}, 400

    return Response(
        script,
        mimetype="text/plain",
        headers={
            "Content-Disposition": 'attachment; filename="ankerctl-launcher.bat"',
        },
    )


@app.get("/api/settings/timelapse")
def app_api_settings_timelapse():
    config = app.config["config"]
    printer_index = runtime._requested_printer_index()
    with config.open() as cfg:
        if not cfg:
            return {"error": "No printers configured"}, 400
        timelapse_config = web.timelapse_settings.resolve_timelapse_settings(
            cfg,
            printer_index=printer_index,
        )
    return {"timelapse": timelapse_config}


@app.post("/api/settings/timelapse")
def app_api_settings_timelapse_update():
    config = app.config["config"]
    printer_index = runtime._requested_printer_index()
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return {"error": "Invalid JSON payload"}, 400

    tl_payload = payload.get("timelapse") if "timelapse" in payload else payload
    if not isinstance(tl_payload, dict):
        return {"error": "Invalid timelapse payload"}, 400

    with config.modify() as cfg:
        if not cfg:
            return {"error": "No printers configured"}, 400
        try:
            new_config = web.timelapse_settings.update_timelapse_settings(
                cfg,
                printer_index,
                tl_payload,
                config_root=getattr(config, "config_root", None),
            )
        except ValueError as exc:
            return {"error": str(exc)}, 400

    # Reload all printer-local timelapse helpers.
    for _, mqtt in runtime.iter_mqtt_services():
        if mqtt and mqtt.timelapse:
            mqtt.timelapse.reload_config(config)

    return {"status": "ok", "timelapse": new_config}


@app.get("/api/settings/mqtt")
def app_api_settings_mqtt():
    config = app.config["config"]
    with config.open() as cfg:
        if not cfg:
            return {"error": "No printers configured"}, 400
        ha_config = cli.model.merge_dict_defaults(
            getattr(cfg, "home_assistant", {}), cli.model.default_home_assistant_config()
        )
    return {"home_assistant": _mask_secrets(ha_config, _HA_SECRET_FIELDS)}


@app.post("/api/settings/mqtt")
def app_api_settings_mqtt_update():
    config = app.config["config"]
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return {"error": "Invalid JSON payload"}, 400

    ha_payload = payload.get("home_assistant") if "home_assistant" in payload else payload
    if not isinstance(ha_payload, dict):
        return {"error": "Invalid home_assistant payload"}, 400
    raw_ha_payload = ha_payload
    ha_payload = _drop_masked_secrets(ha_payload, _HA_SECRET_FIELDS)

    if "mqtt_port" in ha_payload:
        try:
            mqtt_port = int(ha_payload["mqtt_port"])
        except (TypeError, ValueError):
            return {"error": "mqtt_port must be an integer"}, 400
        if not (1 <= mqtt_port <= 65535):
            return {"error": "mqtt_port must be between 1 and 65535"}, 400
        ha_payload["mqtt_port"] = mqtt_port

    with config.modify() as cfg:
        if not cfg:
            return {"error": "No printers configured"}, 400

        current = cli.model.merge_dict_defaults(
            getattr(cfg, "home_assistant", {}), cli.model.default_home_assistant_config()
        )
        refused = _masked_secret_redirect(raw_ha_payload, current, _HA_SECRET_FIELDS)
        if refused:
            return refused
        new_config = _deep_update(current, ha_payload)
        cfg.home_assistant = new_config

    # Reload all printer-local Home Assistant bridges.
    for _, mqtt in runtime.iter_mqtt_services():
        if mqtt and mqtt.ha:
            mqtt.ha.reload_config(config)

    return {"status": "ok", "home_assistant": _mask_secrets(new_config, _HA_SECRET_FIELDS)}


@app.get("/api/settings/filament-service")
def app_api_settings_filament_service():
    config = app.config["config"]
    printer_index = runtime._requested_printer_index()
    with config.open() as cfg:
        if not cfg:
            return {"error": "No printers configured"}, 400
        filament_config = filament_swap._normalize_filament_service_settings(
            filament_swap._resolve_filament_service_settings(cfg), printer_index=printer_index, cfg=cfg
        )
        filament_config["all_metal_hotend"] = filament_swap._hotend_all_metal_enabled(cfg, printer_index)
        filament_config["nozzle_max_temp"] = filament_swap._hotend_nozzle_max_c(cfg, printer_index=printer_index)
    return {"filament_service": filament_config}


@app.post("/api/settings/filament-service")
def app_api_settings_filament_service_update():
    config = app.config["config"]
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return {"error": "Invalid JSON payload"}, 400

    fs_payload = payload.get("filament_service") if "filament_service" in payload else payload
    if not isinstance(fs_payload, dict):
        return {"error": "Invalid filament_service payload"}, 400

    printer_index = runtime._requested_printer_index()
    all_metal_hotend = None
    if "all_metal_hotend" in fs_payload:
        all_metal_hotend = filament_swap._filament_service_bool(fs_payload.pop("all_metal_hotend"))
    if "allow_legacy_swap" in fs_payload:
        fs_payload["allow_legacy_swap"] = filament_swap._filament_service_bool(fs_payload["allow_legacy_swap"])
    if "manual_swap_preheat_temp_c" in fs_payload:
        try:
            fs_payload["manual_swap_preheat_temp_c"] = int(fs_payload["manual_swap_preheat_temp_c"])
        except (TypeError, ValueError):
            return {"error": "manual_swap_preheat_temp_c must be an integer"}, 400
    for key in ("quick_move_length_mm", "swap_prime_length_mm", "swap_unload_length_mm", "swap_load_length_mm"):
        if key in fs_payload:
            try:
                fs_payload[key] = filament_swap._filament_service_length({key: fs_payload[key]}, key)
            except ValueError as exc:
                return {"error": str(exc)}, 400
    if "swap_home_pause_s" in fs_payload:
        try:
            fs_payload["swap_home_pause_s"] = filament_swap._filament_service_seconds(fs_payload, "swap_home_pause_s")
        except ValueError as exc:
            return {"error": str(exc)}, 400

    with config.modify() as cfg:
        if not cfg:
            return {"error": "No printers configured"}, 400

        current = filament_swap._resolve_filament_service_settings(cfg)
        new_config = _deep_update(current, fs_payload)
        if all_metal_hotend is not None:
            printer_sn = filament_swap._printer_sn(cfg, printer_index)
            if not printer_sn:
                return {"error": "No printer at requested printer_index"}, 400
            per_printer = new_config.get("per_printer")
            if not isinstance(per_printer, dict):
                per_printer = {}
            entry = per_printer.get(printer_sn)
            entry = dict(entry) if isinstance(entry, dict) else {}
            entry["all_metal_hotend"] = all_metal_hotend
            per_printer[printer_sn] = entry
            new_config["per_printer"] = per_printer
        # Assign before normalizing so the manual-swap clamp sees an
        # all_metal_hotend value changed in this same request.
        cfg.filament_service = new_config
        new_config = filament_swap._normalize_filament_service_settings(
            new_config, printer_index=printer_index, cfg=cfg
        )
        cfg.filament_service = new_config
        response_all_metal = filament_swap._hotend_all_metal_enabled(cfg, printer_index)
        response_nozzle_max = filament_swap._hotend_nozzle_max_c(cfg, printer_index=printer_index)

    result = dict(new_config)
    result["all_metal_hotend"] = response_all_metal
    result["nozzle_max_temp"] = response_nozzle_max
    return {"status": "ok", "filament_service": result}


@app.get("/api/settings/filament-service/advanced")
def app_api_settings_filament_service_advanced():
    config_data, path, created = filament_swap._ensure_filament_swap_advanced_config()
    return {
        "status": "ok",
        "path": str(path) if path else None,
        "created": created,
        "config": config_data,
    }


@app.post("/api/settings/filament-service/advanced/open")
def app_api_settings_filament_service_advanced_open():
    # Launching a desktop program on the server is only meaningful for someone sitting at it:
    # refuse proxied or remote requests (SEC-11). They can edit the returned config instead.
    if request.remote_addr not in ("127.0.0.1", "::1") or request.headers.get("X-Forwarded-For"):
        return {
            "error": "Opening files on the server is only available from the server itself; "
            "edit filament_swap_commands.json in the ankerctl config directory."
        }, 403
    config_data, path, created = filament_swap._ensure_filament_swap_advanced_config()
    if path is None:
        return {"error": "No local config path is available for advanced filament swap commands"}, 500

    try:
        opened = filament_swap._open_file_with_default_app(path)
    except OSError as exc:
        return util._internal_error(exc, "Could not open the advanced filament swap command config")

    if not opened:
        return {"error": f"No system file opener found. Edit this file manually: {path}"}, 500

    return {
        "status": "ok",
        "path": str(path),
        "created": created,
        "config": config_data,
    }


def register_services(app):
    config = app.config.get("config")
    if not config:
        return

    with config.open() as cfg:
        if not cfg:
            return

        supported_indexes = []
        camera_supported_indexes = []
        for index, printer in enumerate(getattr(cfg, "printers", [])):
            if printer.model in runtime.UNSUPPORTED_PRINTERS:
                continue
            supported_indexes.append(index)
            if printer.model not in runtime.PRINTERS_WITHOUT_CAMERA:
                camera_supported_indexes.append(index)

    wanted_mqtt_services = {runtime.mqtt_service_name(index) for index in supported_indexes}
    wanted_video_services = {runtime.video_service_name(index) for index in camera_supported_indexes}
    wanted_pppp_services = {runtime.pppp_service_name(index) for index in camera_supported_indexes}
    for name, svc in list(runtime.iter_mqtt_services()):
        if name in wanted_mqtt_services:
            continue
        if app.svc.refs.get(name, 0) > 0:
            # Active WebSocket handlers are still holding references. Stopping the service
            # now would close the MQTT connection under them. Skip and retry on next reload.
            log.warning(
                f"Skipping stop of MQTT service {name!r}: {app.svc.refs[name]} active reference(s); "
                "will retry on next reload"
            )
            continue
        svc.stop()
        try:
            svc.await_stopped()
        except Exception as exc:
            log.debug(f"Service {name} stop wait failed: {exc}")
        app.svc.unregister(name)

    for prefix, legacy_name, wanted_names, label in (
        (runtime.VIDEO_SERVICE_PREFIX, runtime.LEGACY_VIDEO_SERVICE_NAME, wanted_video_services, "video"),
        (runtime.PPPP_SERVICE_PREFIX, runtime.LEGACY_PPPP_SERVICE_NAME, wanted_pppp_services, "PPPP"),
    ):
        for name, svc in list(getattr(app.svc, "svcs", {}).items()):
            if not (name.startswith(prefix) or name == legacy_name):
                continue
            if name in wanted_names:
                continue
            if app.svc.refs.get(name, 0) > 0:
                log.warning(
                    f"Skipping stop of {label} service {name!r}: "
                    f"{app.svc.refs[name]} active reference(s); will retry on next reload"
                )
                continue
            svc.stop()
            try:
                svc.await_stopped()
            except Exception as exc:
                log.debug(f"Service {name} stop wait failed: {exc}")
            app.svc.unregister(name)

    if not supported_indexes:
        return

    if "filetransfer" not in app.svc:
        app.svc.register("filetransfer", web.service.filetransfer.FileTransferService())

    for printer_index in camera_supported_indexes:
        pppp_name = runtime.pppp_service_name(printer_index)
        if pppp_name not in app.svc:
            app.svc.register(pppp_name, web.service.pppp.PPPPService(printer_index=printer_index))

        video_name = runtime.video_service_name(printer_index)
        if video_name not in app.svc:
            app.svc.register(video_name, web.service.video.VideoQueue(printer_index=printer_index))

    for printer_index in supported_indexes:
        name = runtime.mqtt_service_name(printer_index)
        if name in app.svc:
            continue
        svc = web.service.mqtt.MqttQueue(printer_index=printer_index)
        app.svc.register(name, svc)
        svc.start()


def webserver(config, printer_index, host, port, insecure=False, **kwargs):
    """
    Starts the Flask webserver

    Args:
        - config: A configuration object containing configuration information
        - host: A string containing host address to start the server
        - port: An integer specifying the port number of server
        - **kwargs: A dictionary containing additional configuration information

    Returns:
        - None
    """
    logbuffers._get_console_log_buffer()

    # Filament profile store — initialized once at startup (closing any earlier one, so a
    # second webserver() call in the same process does not leak its connection).
    config_root = config.config_root
    previous = getattr(app, "filaments", None)
    if previous is not None and hasattr(previous, "close"):
        previous.close()
    app.filaments = FilamentStore(db_path=str(config_root / "filament.db"))

    # Ensure a stable Flask secret key that survives container restarts.
    # FLASK_SECRET_KEY env var takes precedence (set at import via from_prefixed_env).
    # Without the env var, the import-time key is a random ephemeral token that
    # changes on every restart.  Replace it with a value persisted in the config dir.
    if not os.getenv("FLASK_SECRET_KEY"):
        persisted = _ensure_private_secret_file(config_root / "flask_secret.key")
        app.secret_key = persisted or token(24)

    # Resolve API key: ENV var takes precedence over config file
    api_key = cli.config.resolve_api_key(config)
    app.config["api_key"] = api_key
    # Camera-only credential for clients that can authenticate only through a URL (SEC-08).
    camera_token = os.getenv("ANKERCTL_CAMERA_TOKEN") or _ensure_private_secret_file(
        config_root / "camera_token.key", nbytes=32
    )
    app.config["camera_token"] = camera_token
    cli.redact.set_secrets([api_key, camera_token])
    cli.redact.install()
    if api_key:
        log.info("API key authentication enabled")
    else:
        log.info("No API key set. Authentication disabled.")

    printer_index_locked = os.getenv("PRINTER_INDEX") is not None
    app.config["printer_index_locked"] = printer_index_locked

    with config.open() as cfg:
        # If PRINTER_INDEX env var is not set, use the persisted active_printer_index
        # from the config file (only if it is within valid range).
        if not printer_index_locked and cfg and hasattr(cfg, "active_printer_index"):
            saved = cfg.active_printer_index
            if 0 <= saved < len(cfg.printers):
                printer_index = saved

        if cfg and printer_index >= len(cfg.printers):
            log.critical(f"Printer number {printer_index} out of range, max printer number is {len(cfg.printers) - 1} ")
        video_supported = False
        active_model = None
        if cfg and printer_index < len(cfg.printers):
            active_model = cfg.printers[printer_index].model
            video_supported = active_model not in runtime.PRINTERS_WITHOUT_CAMERA
        unsupported = active_model in runtime.UNSUPPORTED_PRINTERS if active_model else False
        app.config["config"] = config
        app.config["login"] = bool(cfg)
        app.config["printer_index"] = printer_index
        app.config["port"] = port
        app.config["host"] = host
        app.config["insecure"] = insecure
        app.config["video_supported"] = video_supported
        app.config["unsupported_device"] = unsupported
        app.config.update(kwargs)
        has_supported_printer = (
            any(printer.model not in runtime.UNSUPPORTED_PRINTERS for printer in getattr(cfg, "printers", []))
            if cfg
            else False
        )
        if cfg and has_supported_printer:
            register_services(app)
        if cfg and unsupported:
            log.warning(
                f"Active device {active_model} is not supported by ankerctl — "
                "printer-control endpoints stay blocked, but supported printers keep their MQTT observers."
            )

    @app.context_processor
    def inject_debug():
        return {"debug_mode": os.getenv("ANKERCTL_DEV_MODE", "false").lower() == "true"}

    logbuffers._configure_access_log_noise()
    app.run(host=host, port=port)


app.register_blueprint(debug.create_blueprint())
app.register_blueprint(filaments_routes.bp)
app.register_blueprint(timelapse_routes.bp)
app.register_blueprint(history_routes.bp)
app.register_blueprint(camera_routes.bp)
app.register_blueprint(files_routes.bp)
app.register_blueprint(printer_routes.bp)
app.register_blueprint(auth.bp)

# Authentication runs before every other request hook, so an unauthenticated request gets 401
# and never learns printer state from a 503 (SEC-12). Order: origin check, then the API key.
_hooks = app.before_request_funcs.setdefault(None, [])
for _hook in (auth._check_api_key, auth._check_request_origin):
    _hooks.remove(_hook)
    _hooks.insert(0, _hook)
