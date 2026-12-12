"""WebSocket routes (blueprint `ws`): `/ws/mqtt` (printer events), `/ws/video` (H.264 frames),
`/ws/pppp-state` (PPPP reachability, with the shared probe scheduler), `/ws/upload` (upload
progress) and `/ws/ctrl` (light, video quality and video on/off). Every handler authenticates
through `web.auth._validate_ws_auth` first.
"""

import json
import logging
import threading
import time

from flask import Blueprint
from flask_sock import Sock
from simple_websocket import Server
from simple_websocket.errors import ConnectionClosed

import web.service.video
from web import auth, runtime
from web.routes import printer as printer_routes

log = logging.getLogger("web")
bp = Blueprint("ws", __name__)
# Routes only: flask_sock registers each handler on `bp` (`sock.route(..., bp=bp)`) and reads
# SOCK_SERVER_OPTIONS from the app config at request time.
sock = Sock()


@sock.route("/ws/mqtt", bp=bp)
def mqtt(sock: Server) -> None:
    """
    Handles receiving and sending messages on the 'mqttqueue' stream service through websocket
    """
    if not runtime.app.config["login"]:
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


@sock.route("/ws/video", bp=bp)
def video(sock: Server) -> None:
    """
    Handles receiving and sending messages on the 'videoqueue' stream service through websocket.

    Each connected client expresses intent to receive video by connecting here.
    video_enabled is set True on connect and cleared when the last client disconnects,
    so multiple tabs can independently enable/disable without interfering.
    """
    if not runtime.app.config["login"]:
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

    with runtime.app.pppp_probe_lock:
        thread = probe["thread"]
        if thread is not None and thread.is_alive():
            return  # already running
        if probe["client_count"] <= 0:
            return  # no clients watching, don't probe

        config = runtime.app.config["config"]
        idx = printer_index

        def _run():
            result = pppp_svc.probe_pppp(config, idx)
            with runtime.app.pppp_probe_lock:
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


# Only trust a cached successful probe briefly.
PPPP_PROBE_SUCCESS_FRESH_SEC = 5.0
# MQTT is considered stale after this long without a message.
PPPP_MQTT_STALE_AFTER_SEC = 30.0
# A connected badge is re-sent this often, so the client knows the socket is alive.
PPPP_STATE_KEEPALIVE_SEC = 10.0


def _reset_pppp_probe(probe):
    with runtime.app.pppp_probe_lock:
        probe["result"] = None
        probe["fail_count"] = 0


class _PpppStateView:
    """The PPPP badge of one /ws/pppp-state client (QUAL-03: split out of pppp_state).

    Reads the service registry passively (no reference, never starts the service) and
    starts a background LAN probe when MQTT is stale or recovered, after a failed probe, or
    when a connected service went away.
    """

    def __init__(self, printer_index):
        self.printer_index = printer_index
        self.pppp_was_connected = False  # True once we see "connected"; resets on dormant
        self.mqtt_was_stale = False  # previous stale state, to detect recovery

    def evaluate(self, now, mono_now):
        """Return ``(status, source)`` for this moment."""
        probe = runtime._get_pppp_probe_state(self.printer_index)
        pppp = runtime.get_pppp_service(self.printer_index)
        if pppp is not None and bool(getattr(pppp, "connected", False)):
            self.pppp_was_connected = True
            _reset_pppp_probe(probe)
            return "connected", "service"

        mqtt_stale, mqtt_recovered = self._mqtt_staleness(now, probe)

        # Snapshot shared probe state under lock
        with runtime.app.pppp_probe_lock:
            probe_result = probe["result"]
            last_probe_time = probe["last_time"]
            probe_fail_count = probe["fail_count"]

        # Also probe when PPPP was recently connected but service stopped
        # (e.g. last video client disconnected) so the badge refreshes.
        pppp_went_dormant = self.pppp_was_connected and probe_result is None
        # A stale successful probe should only stop cached-green badges; it should not
        # cause another passive probe by itself or the UI loops while video is off.
        reason = self._probe_reason(mqtt_stale, mqtt_recovered, probe_result, pppp_went_dormant)
        # Exponential back-off: fast retries → steady 60 s → doubles every 10 failures, capped at 300 s
        if reason and (mono_now - last_probe_time) > _pppp_probe_interval(probe_fail_count):
            _maybe_start_pppp_probe(reason, printer_index=self.printer_index)

        probe_success_fresh = (
            probe_result is True
            and last_probe_time > 0
            and (mono_now - last_probe_time) <= PPPP_PROBE_SUCCESS_FRESH_SEC
        )
        if probe_success_fresh:
            return "connected", "probe"
        if probe_result is False:
            return "disconnected", "probe"
        return self._service_status(pppp)

    def _mqtt_staleness(self, now, probe):
        """``(stale, recovered)`` of the printer's MQTT link; a recovery resets the probe."""
        mqtt_svc = runtime.get_mqtt_service(self.printer_index)
        mqtt_last = getattr(mqtt_svc, "last_message_time", 0.0) if mqtt_svc else 0.0
        mqtt_stale = mqtt_last > 0 and (now - mqtt_last) > PPPP_MQTT_STALE_AFTER_SEC

        mqtt_recovered = self.mqtt_was_stale and not mqtt_stale
        if mqtt_recovered:
            log.info("MQTT recovered — resetting PPPP probe state")
            _reset_pppp_probe(probe)
        self.mqtt_was_stale = mqtt_stale
        return mqtt_stale, mqtt_recovered

    @staticmethod
    def _probe_reason(mqtt_stale, mqtt_recovered, probe_result, pppp_went_dormant):
        """Why a probe is due, or None."""
        if pppp_went_dormant:
            return "PPPP service stopped"
        if mqtt_recovered:
            return "MQTT recovered"
        if mqtt_stale:
            return "MQTT stale"
        if probe_result is False:
            return "retry after fail"
        return None

    def _service_status(self, pppp):
        """Status from a service that is not connected (or not running)."""
        wanted = pppp is not None and getattr(pppp, "wanted", False)
        if wanted and self.pppp_was_connected:
            # Service is still wanted but lost its PPPP connection.
            return "disconnected", "service"
        if wanted:
            # Wanted but not connected yet: first handshake in progress.
            return "connecting", "service"
        # Service not running or connecting for the first time → dormant.
        self.pppp_was_connected = False
        return "dormant", "none"


@sock.route("/ws/pppp-state", bp=bp)
def pppp_state(sock: Server) -> None:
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
    if not runtime.app.config["login"]:
        log.info("Websocket connection rejected: no printer configured (use 'config import' or 'config login')")
        return
    printer_index = runtime._requested_printer_index()
    if runtime._printer_is_unsupported(printer_index=printer_index):
        log.info("Websocket connection rejected: printer_index=%s is an unsupported device", printer_index)
        return
    if not auth._validate_ws_auth(sock):
        return

    log.info("Starting PPPP state websocket handler for printer_index=%s", printer_index)

    # Register this client and kick off an immediate probe if we're the first.
    probe = runtime._get_pppp_probe_state(printer_index)
    with runtime.app.pppp_probe_lock:
        probe["client_count"] += 1
        is_first = probe["client_count"] == 1

    if is_first:
        _maybe_start_pppp_probe("first client", printer_index=printer_index)

    view = _PpppStateView(printer_index)
    last_status = None
    last_source = None
    last_keepalive = 0.0
    try:
        # State only changes are sent, so a client that left during a steady
        # state would otherwise keep this loop (and its probes) running.
        while getattr(sock, "connected", True):
            now = time.time()
            mono_now = time.monotonic()  # probe intervals survive NTP steps
            current_status, current_source = view.evaluate(now, mono_now)
            if (
                current_status != last_status
                or current_source != last_source
                or (current_status == "connected" and now - last_keepalive >= PPPP_STATE_KEEPALIVE_SEC)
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
            with runtime.app.pppp_probe_lock:
                probe["client_count"] = max(0, int(probe["client_count"]) - 1)
        except Exception as exc:
            log.debug(f"PPPP state cleanup failed: {exc}")
        log.debug("PPPP state websocket handler ending")


@sock.route("/ws/upload", bp=bp)
def upload(sock: Server) -> None:
    """
    Provides upload progress updates through websocket
    """
    if not runtime.app.config["login"] or runtime.app.config.get("unsupported_device"):
        return
    if not auth._validate_ws_auth(sock):
        return

    try:
        for data in runtime.app.svc.stream("filetransfer", maxsize=runtime.UPLOAD_STREAM_QUEUE_MAX):
            sock.send(json.dumps(data))
    except ConnectionClosed:
        log.debug("/ws/upload closed by client")
    except OSError as exc:
        log.debug(f"/ws/upload closed during send: {exc}")
    except Exception as exc:
        log.warning(f"/ws/upload error: {exc}")
        log.info("Stack trace:", exc_info=True)


@sock.route("/ws/ctrl", bp=bp)
def ctrl(sock: Server) -> None:
    """
    Handles controlling of light and video quality through websocket
    """
    if not runtime.app.config["login"]:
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
        msg = _receive_ctrl_message(sock)
        if msg is _CTRL_CLOSED:
            break
        if msg is not _CTRL_SKIP:
            _apply_ctrl_message(msg, printer_index)


# _receive_ctrl_message(): the connection ended / nothing usable was received.
_CTRL_CLOSED = object()
_CTRL_SKIP = object()


def _receive_ctrl_message(sock):
    """The next JSON object from ``sock``, ``_CTRL_SKIP`` for anything else, ``_CTRL_CLOSED``
    once the connection is gone."""
    try:
        data = sock.receive()
        if data is None:
            return _CTRL_CLOSED
        msg = json.loads(data)
    except ConnectionClosed:
        return _CTRL_CLOSED
    except (json.JSONDecodeError, TypeError) as exc:
        log.warning(f"/ws/ctrl: malformed message, ignoring: {exc}")
        return _CTRL_SKIP
    except Exception as exc:
        log.warning(f"/ws/ctrl: unexpected error, ignoring: {exc}")
        return _CTRL_SKIP
    if not isinstance(msg, dict):
        # JSON 123, null or "light" parsed fine and then crashed the handler (BUG-21).
        log.warning(f"/ws/ctrl: expected a JSON object, ignoring: {type(msg).__name__}")
        return _CTRL_SKIP
    return msg


def _apply_ctrl_message(msg, printer_index):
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
            return
        vq = runtime.get_video_service(printer_index)
        if vq:
            vq.set_video_enabled(msg["video_enabled"])
