"""The OctoPrint-compatible REST API (blueprint `octoprint`, ADR 0013).

ankerctl answers OctoPrint's API as OctoPrint 2.0.3 answers clients that send no
``X-OctoPrint-Api-Version`` header (the pre-2.0 shapes; the header is ignored), so slicers,
Home Assistant and monitoring apps can use the printer as an OctoPrint instance. The routes
translate only: they call the same services as the native routes (MQTT queue, file transfer),
so guards and clamps live in one place. Payloads are built in `web/octoprint.py`.

Errors on this layer are JSON ``{"error": ...}`` (see ``_compat_http_error``); paths are full
paths, no ``url_prefix``, because they must match OctoPrint's exactly.
"""

import json
import logging
import os
from typing import Any

from flask import Blueprint, request, send_file, url_for
from flask.typing import ResponseReturnValue
from werkzeug.exceptions import HTTPException

import cli.model
import cli.util
import web.octoprint
from libflagship.ppppapi import FileUploadInfo
from web import appkeys, auth, filament_swap, runtime
from web.lib import storage
from web.lib.service import ServiceUnavailableError
from web.routes import camera as camera_routes
from web.routes import printer as printer_routes
from web.service.history import ArchiveQuotaError

log = logging.getLogger("web")
bp = Blueprint("octoprint", __name__)


@bp.app_errorhandler(HTTPException)
def _compat_http_error(err: HTTPException) -> ResponseReturnValue:
    """JSON instead of Flask's HTML error page, on OctoPrint's paths only.

    Registered app-wide so that routing errors (404 for an unknown OctoPrint path, 405 for a
    wrong method), which happen before any Blueprint is chosen, are covered too. Elsewhere the
    exception is returned unchanged, which renders Flask's default page as before.
    """
    if err.code is None or not web.octoprint.is_compat_path(request.path):
        return err
    # The exception's own response keeps its status and protocol headers (Allow on a 405).
    response = err.get_response()
    response.set_data(json.dumps({"error": err.description or err.name}))
    response.mimetype = "application/json"
    return response


@bp.get("/api/version")
def app_api_version() -> ResponseReturnValue:
    """The OctoPrint version banner, the connection test slicers run (public, ADR 0013)."""
    return web.octoprint.version_payload()


def _octoprint_status():
    """(state, online) of the requested printer without waiting for its MQTT service."""
    mqtt = runtime.get_mqtt_service(runtime._requested_printer_index())
    if mqtt is None or not web.octoprint.is_online(mqtt.last_message_time):
        return {}, False
    return mqtt.get_state(), True


def _printer_count() -> int:
    config = runtime.app.config.get("config")
    if not config:
        return 0
    with config.open() as cfg:
        return len(getattr(cfg, "printers", None) or []) if cfg else 0


def _flag(name: str) -> bool:
    return str(request.args.get(name, "")).strip().lower() in ("1", "true", "yes", "on")


def _not_implemented(what: str) -> ResponseReturnValue:
    return {"error": f"{what} is not supported by ankerctl"}, 501


@bp.get("/api/server")
def app_api_octoprint_server() -> ResponseReturnValue:
    return web.octoprint.server_payload()


@bp.get("/api/connection")
def app_api_octoprint_connection() -> ResponseReturnValue:
    state, online = _octoprint_status()
    text = web.octoprint._state_text(state, online)
    return web.octoprint.connection_payload(text, runtime._requested_printer_index(), max(_printer_count(), 1))


@bp.get("/api/printer")
def app_api_octoprint_printer() -> ResponseReturnValue:
    state, online = _octoprint_status()
    if not online:
        return {"error": "Printer is not operational"}, 409
    exclude = [part.strip() for part in request.args.get("exclude", "").split(",") if part.strip()]
    return web.octoprint.printer_payload(state, online, exclude=exclude, history=_flag("history"))


@bp.get("/api/printer/chamber")
@bp.get("/api/printer/sd")
def app_api_octoprint_printer_missing() -> ResponseReturnValue:
    # OctoPrint answers 409 for a chamber or SD card the printer does not have; the M5 has neither.
    return {"error": "The printer has no such component"}, 409


def _job_file_info(name: str | None) -> dict | None:
    """Size and date of the printing file from the archive, when the history knows it."""
    if not name:
        return None
    mqtt = runtime.get_mqtt_service(runtime._requested_printer_index())
    history = getattr(mqtt, "history", None)
    if history is None:
        return None
    try:
        entries = history.get_history(limit=10, printer_index=runtime._requested_printer_index())
    except Exception as exc:
        log.debug(f"OctoPrint job: history lookup failed: {exc}")
        return None
    for entry in entries:
        if entry.get("filename") == name and entry.get("archive_available"):
            return {"size": entry.get("archive_size"), "date": web.octoprint.epoch(entry.get("started_at"))}
    return None


@bp.get("/api/job")
def app_api_octoprint_job() -> ResponseReturnValue:
    state, online = _octoprint_status()
    name = state.get("print", {}).get("last_filename") if online else None
    return web.octoprint.job_payload(state, online, _job_file_info(name), _selected_item())


def _selected_item():
    """The archive item of the requested printer's selected file, or None (and unselect a lost one)."""
    relpath = web.octoprint.selected_file(runtime._requested_printer_index())
    if relpath is None:
        return None
    item, path = _archived_item(relpath)
    if item is None or path is None:
        web.octoprint.clear_selection(relpath=relpath)
        return None
    return item


def _history():
    mqtt = runtime.get_mqtt_service(runtime._requested_printer_index())
    return getattr(mqtt, "history", None)


def _named_printer() -> dict[str, Any]:
    """``printer_index`` for generated URLs when the client named a printer (else the active one)."""
    return {"printer_index": runtime._requested_printer_index()} if "printer_index" in request.args else {}


def _file_refs(relpath: str) -> tuple[str, str]:
    named = _named_printer()
    return (
        url_for("octoprint.app_api_octoprint_file", filename=relpath, _external=True, **named),
        url_for("octoprint.app_octoprint_download_file", filename=relpath, _external=True, **named),
    )


def _archived(history) -> list[dict]:
    if history is None or not hasattr(history, "list_archived_files"):
        return []
    try:
        return history.list_archived_files(printer_index=runtime._requested_printer_index())
    except Exception as exc:
        log.warning(f"OctoPrint file list: the print archive could not be read: {exc}")
        return []


@bp.get("/api/files")
@bp.get("/api/files/local")
def app_api_octoprint_files() -> ResponseReturnValue:
    """The print archive as OctoPrint's flat ``local`` storage; ``recursive`` is accepted and moot."""
    history = _history()
    items = _archived(history)
    files = []
    for item in items:
        path = history.archived_file_path(item["relpath"])
        estimate = web.octoprint.estimated_print_time(path) if path else None
        files.append(web.octoprint.file_entry(item, *_file_refs(item["relpath"]), estimate))
    # The quota covers the whole archive (every printer's files and thumbnails), as its eviction does.
    archive_dir = getattr(history, "archive_dir", None)
    used = storage.tree_size(archive_dir) if archive_dir else 0
    free, total = web.octoprint.storage_space(archive_dir, storage.archive_quota_bytes(), used)
    return {"files": files, "free": free, "total": total}


def _archived_item(filename: str):
    history = _history()
    if history is None or not hasattr(history, "archived_file"):
        return None, None
    try:
        item = history.archived_file(filename, printer_index=runtime._requested_printer_index())
    except Exception as exc:
        log.warning(f"OctoPrint file lookup: the print archive could not be read: {exc}")
        return None, None
    path = history.archived_file_path(filename) if item is not None else None
    return item, path


@bp.get("/api/files/local/<path:filename>")
def app_api_octoprint_file(filename: str) -> ResponseReturnValue:
    item, path = _archived_item(filename)
    if item is None or path is None:
        return {"error": "File not found"}, 404
    estimate = web.octoprint.estimated_print_time(path)
    return web.octoprint.file_entry(item, *_file_refs(filename), estimate)


@bp.get("/downloads/files/local/<path:filename>")
def app_octoprint_download_file(filename: str) -> ResponseReturnValue:
    item, path = _archived_item(filename)
    if item is None or path is None:
        return {"error": "File not found"}, 404
    return send_file(path, mimetype="text/x.gcode", as_attachment=True, download_name=item["filename"])


def _principal_name_and_permissions() -> tuple[str, list[str]]:
    principal = auth.octoprint_principal()
    if isinstance(principal, dict):
        return principal.get("name") or "app", appkeys.permissions_for(principal.get("scopes", ()))
    return "ankerctl", appkeys.permissions_for(appkeys.SCOPES)


@bp.get("/api/currentuser")
def app_api_octoprint_currentuser() -> ResponseReturnValue:
    return web.octoprint.user_payload(*_principal_name_and_permissions())


@bp.post("/api/login")
def app_api_octoprint_login() -> ResponseReturnValue:
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return {"error": "Expected a JSON object"}, 400
    if payload.get("passive"):
        name, permissions = _principal_name_and_permissions()
        # No key echo (ADR 0014): apikey is always null; no session, there is no push socket.
        return {**web.octoprint.user_payload(name, permissions), "active": True, "apikey": None}
    if "user" in payload or "pass" in payload:
        return {"error": "ankerctl has no user accounts; use an API key"}, 403
    return {"error": "Expected passive login or user and pass"}, 400


@bp.post("/api/logout")
def app_api_octoprint_logout() -> ResponseReturnValue:
    return "", 204


@bp.get("/api/settings")
def app_api_octoprint_settings() -> ResponseReturnValue:
    printer_index = runtime._requested_printer_index()
    try:
        camera = runtime._resolve_camera_settings(printer_index=printer_index)
    except Exception as exc:
        log.debug(f"OctoPrint settings: camera settings unavailable: {exc}")
        camera = {}
    enabled = bool(camera.get("feature_available"))
    principal = auth.octoprint_principal()
    token = None
    if isinstance(principal, dict):
        store = getattr(runtime.app, "appkeys", None)
        record = store.record(principal["id"]) if store is not None else None
        token = store.webcam_token(record) if store is not None and record else None
    elif runtime.app.config.get("api_key"):
        token = runtime.app.config.get("camera_token")
    config = runtime.app.config["config"]
    uuid = web.octoprint.upnp_uuid(config.config_root)
    # A client that asked for a specific printer gets that printer's camera, not the active one.
    named = _named_printer().get("printer_index")
    return web.octoprint.settings_payload(web.octoprint.webcam_settings(enabled, token, named), uuid)


@bp.post("/api/settings")
def app_api_octoprint_settings_update() -> ResponseReturnValue:
    return _not_implemented("Changing settings through the OctoPrint API (use ankerctl's own Setup page)")


@bp.get("/api/printerprofiles")
def app_api_octoprint_printerprofiles() -> ResponseReturnValue:
    resource = url_for("octoprint.app_api_octoprint_printerprofile", identifier="_default", _external=True)
    return {"profiles": {web.octoprint.PROFILE_ID: web.octoprint.printer_profile(resource)}}


@bp.get("/api/printerprofiles/<identifier>")
def app_api_octoprint_printerprofile(identifier: str) -> ResponseReturnValue:
    if identifier != web.octoprint.PROFILE_ID:
        return {"error": "No such printer profile"}, 404
    return web.octoprint.printer_profile(request.base_url)


@bp.get("/api/system/commands")
def app_api_octoprint_system_commands() -> ResponseReturnValue:
    # Empty, so apps offer no shutdown or reboot buttons; POSTs to commands are unknown routes (404).
    return {"core": [], "custom": [], "plugin": []}


def _camera_view(action: str | None) -> ResponseReturnValue:
    if action == "stream":
        return camera_routes.app_api_camera_stream()
    if action == "snapshot":
        return camera_routes.app_api_camera_frame()
    return {"error": "action must be stream or snapshot"}, 400


@bp.get("/webcam/")
def app_octoprint_webcam() -> ResponseReturnValue:
    """mjpg-streamer's URL convention, as OctoPi serves it, on the shared MJPEG broadcaster."""
    return _camera_view(request.args.get("action"))


@bp.get("/downloads/camera/current")
def app_octoprint_camera_current() -> ResponseReturnValue:
    """OctoPrint's own snapshot route: one JPEG."""
    return _camera_view("snapshot")


# --- the write side: job, connection and printer control (T-09.3-01, ADR 0013) -----------------------


@bp.errorhandler(web.octoprint.CommandError)
def _command_error(err: web.octoprint.CommandError) -> ResponseReturnValue:
    return {"error": err.message}, err.status


def _json_body() -> Any:
    body = request.get_json(silent=True)
    if body is None:
        raise web.octoprint.CommandError(400, "Expected a JSON body")
    return body


def _require_operational() -> int:
    """The requested printer's index; 409 as OctoPrint answers when it is not connected."""
    printer_index = runtime._requested_printer_index()
    mqtt = runtime.get_mqtt_service(printer_index)
    if mqtt is None or not web.octoprint.is_online(mqtt.last_message_time):
        raise web.octoprint.CommandError(409, "Printer is not operational")
    return printer_index


def _busy(mqtt) -> bool:
    """A print runs, waits to start or the printer prepares one (the native routes' rule)."""
    return bool(mqtt.is_printing or mqtt.has_pending_print_start or mqtt.is_preparing_print)


# MQTT print-control values, as ankerctl's own buttons send them.
_PAUSE, _RESUME, _STOP = 2, 3, 4


@bp.post("/api/job")
def app_api_octoprint_job_command() -> ResponseReturnValue:
    """Start, pause/resume/toggle and cancel; ``restart`` is not possible on the M5 (501)."""
    body = _json_body()
    command = web.octoprint.command_of(body, ("start", "pause", "cancel"), unsupported=("restart",))
    action = body.get("action", "toggle") if command == "pause" else None
    if command == "pause" and action not in ("pause", "resume", "toggle"):
        raise web.octoprint.CommandError(400, "action must be pause, resume or toggle")
    printer_index = _require_operational()
    if command == "start":
        relpath = web.octoprint.selected_file(printer_index)
        if relpath is None:
            with runtime.borrow_request_mqtt(printer_index) as mqtt:
                if _busy(mqtt) or web.octoprint._state_text(mqtt.get_state(), True) in ("Printing", "Paused"):
                    raise web.octoprint.CommandError(409, "Printer already has an active print job")
            raise web.octoprint.CommandError(
                409, "No file is selected; select an uploaded file first (POST /api/files/local/<path>)"
            )
        return _start_archived(printer_index, relpath)
    with runtime.borrow_request_mqtt(printer_index) as mqtt:
        text = web.octoprint._state_text(mqtt.get_state(), True)
        if command == "cancel":
            if not (_busy(mqtt) or text in ("Printing", "Paused")):
                raise web.octoprint.CommandError(409, "Printer is neither printing nor paused, nothing to cancel")
            mqtt.send_print_control(_STOP)
            return "", 204
        if text not in ("Printing", "Paused"):
            raise web.octoprint.CommandError(
                409, f"Printer is neither printing nor paused, {action!r} cannot be performed"
            )
        if action == "toggle":
            action = "resume" if text == "Paused" else "pause"
        # Already in the requested state: nothing to send, as OctoPrint answers.
        if action == "pause" and text == "Printing":
            mqtt.send_print_control(_PAUSE)
        elif action == "resume" and text == "Paused":
            mqtt.send_print_control(_RESUME)
    return "", 204


@bp.post("/api/connection")
def app_api_octoprint_connection_command() -> ResponseReturnValue:
    """``connect`` succeeds when ankerctl holds the printer's MQTT connection; it owns it."""
    web.octoprint.command_of(_json_body(), ("connect",), unsupported=("disconnect", "repair"))
    _require_operational()
    return "", 204


@bp.post("/api/printer/tool")
def app_api_octoprint_tool() -> ResponseReturnValue:
    body = _json_body()
    web.octoprint.command_of(body, ("target",), unsupported=("select", "offset", "extrude", "flowrate"))
    requested = web.octoprint.tool_target(body)
    printer_index = _require_operational()
    ceiling = filament_swap._hotend_nozzle_max_c(printer_index=printer_index)
    target = web.octoprint.target_temperature(requested, ceiling, "tool0")
    with runtime.borrow_request_mqtt(printer_index) as mqtt:
        mqtt.send_gcode(f"M104 S{target}")
    return "", 204


@bp.post("/api/printer/bed")
def app_api_octoprint_bed() -> ResponseReturnValue:
    body = _json_body()
    web.octoprint.command_of(body, ("target",), unsupported=("offset",))
    target = web.octoprint.target_temperature(body.get("target"), cli.model.HOTEND_BED_MAX_C, "target")
    printer_index = _require_operational()
    with runtime.borrow_request_mqtt(printer_index) as mqtt:
        mqtt.send_gcode(f"M140 S{target}")
    return "", 204


@bp.post("/api/printer/printhead")
def app_api_octoprint_printhead() -> ResponseReturnValue:
    """``home`` and ``jog``, refused (409) while a print is active or about to start."""
    body = _json_body()
    command = web.octoprint.command_of(body, ("home", "jog"), unsupported=("feedrate",))
    axis = web.octoprint.home_axis(body.get("axes")) if command == "home" else ""
    gcode = web.octoprint.jog_gcode(body) if command == "jog" else ""
    printer_index = _require_operational()
    with runtime.borrow_request_mqtt(printer_index) as mqtt:
        if _busy(mqtt):
            raise web.octoprint.CommandError(409, "Printer is not operational or currently printing")
        if axis:
            mqtt.send_home(axis)
        else:
            mqtt.send_gcode(gcode)
    return "", 204


@bp.post("/api/printer/command")
def app_api_octoprint_command() -> ResponseReturnValue:
    """Arbitrary G-code through the console's path: the 200-line cap and the SEC-13 motion guard."""
    lines = web.octoprint.command_lines(_json_body())
    if len(lines) > printer_routes.GCODE_CONSOLE_MAX_LINES:
        raise web.octoprint.CommandError(
            400, f"Too many G-code lines ({len(lines)}); at most {printer_routes.GCODE_CONSOLE_MAX_LINES}"
        )
    printer_index = _require_operational()
    with runtime.borrow_request_mqtt(printer_index) as mqtt:
        if printer_routes.motion_blocked(mqtt, lines):
            raise web.octoprint.CommandError(409, "Motion commands blocked while printing")
        mqtt.send_gcode("\n".join(lines))
    return "", 204


def _upload_name_errors() -> str | None:
    """OctoPrint 2.0.3 refuses control characters, ``..`` and absolute paths in upload names."""
    fd = request.files.get("file")
    checks = [(request.form.get("path"), "path", False), (request.form.get("filename"), "filename", False)]
    # The file's own name may be a Windows path (BUG-19: only its last part is used).
    checks.append((fd.filename if fd is not None else None, "The file name", True))
    for value, what, allow_absolute in checks:
        if value:
            error = web.octoprint.upload_name_error(value, what, allow_absolute=allow_absolute)
            if error:
                return error
    return None


def _form_flag(name: str) -> bool:
    try:
        return cli.util.parse_http_bool(request.form.get(name, "false"))
    except ValueError:
        raise web.octoprint.CommandError(400, f"Invalid value for {name!r} field") from None


@bp.post("/api/files/local")
def app_api_files_local() -> ResponseReturnValue:
    """A slicer's upload (ADR 0013): archived, sent to the printer, optionally selected or printed.

    Answers OctoPrint's 201 reply with ``Location``; ankerctl's own keys (``status``,
    ``upload_rate_mbps``, ``upload_rate_source``) stay in it. ``print`` defaults to false.
    Refusals are JSON with a one-line ``error``: slicers show the body as it is.
    """
    user_name = request.headers.get("User-Agent", "ankerctl").split(url_for("config.app_root"))[0]

    start_print = _form_flag("print")
    select = _form_flag("select")

    if start_print and not auth.octoprint_scope_allows("control"):
        # An application key with the files scope may upload, but starting a print needs control.
        return {"error": "This application key lacks the 'control' scope needed to print."}, 403

    fd = request.files.get("file")
    if fd is None:
        return {"error": "The upload has no file"}, 400
    # Refused here (T-07.6-05): FileUploadInfo would otherwise send a file whose name is empty
    # once sanitized ("", "..", a bare directory) to the printer.
    display = FileUploadInfo.sanitize_filename(os.path.basename(fd.filename or ""))
    if not display:
        return {"error": "The upload has no file name"}, 400
    name_error = _upload_name_errors()
    if name_error:
        return {"error": name_error}, 400
    # Snapshot the requested printer index at request time so the upload targets
    # the page's printer even if another tab switches the global active printer.
    printer_index = runtime._requested_printer_index()

    # Upload-only requests are harmless during a print; only block requests
    # that would start a new print on top of the active job.
    if start_print:
        try:
            with runtime.borrow_mqtt(printer_index) as mqtt:
                if mqtt is None:
                    raise ServiceUnavailableError("no MQTT service for this printer")
                if mqtt.is_printing or mqtt.has_pending_print_start or mqtt.is_preparing_print:
                    return {"error": "Printer is already busy with another print job"}, 409
        except ServiceUnavailableError as err:
            log.warning(f"Upload with print refused: {err}")
            return {
                "error": "Print not started: the printer's status is unavailable (no MQTT connection), so "
                "ankerctl cannot check that the printer is idle. Upload the file without printing and "
                "start it on the printer."
            }, 503

    with runtime.app.config["config"].open() as cfg:
        rate_limit_mbps, rate_limit_source = cli.util.resolve_upload_rate_mbps_with_source(cfg)

    transfer_failed = archive_full = False
    archive_info = None
    with runtime.app.svc.borrow("filetransfer") as ft:
        try:
            archive_info = ft.send_file(
                fd, user_name, rate_limit_mbps=rate_limit_mbps, start_print=start_print, printer_index=printer_index
            )
        except ConnectionError as E:
            log.error(f"Connection error: {E}")
            transfer_failed = True
        except ArchiveQuotaError as E:
            log.warning(f"Upload refused: {E}")
            archive_full = True
    if archive_full:
        # Only an upload without print: it exists to be stored, so it is refused before sending.
        return {
            "error": "The print archive is full (PRINT_HISTORY_MAX_ARCHIVE_MB): running or starting prints "
            "keep the space this file needs. Try again after they finish, or raise the quota."
        }, 507
    if transfer_failed:
        # Answered outside the except block (T-05.2-05): raising there kept the exception in
        # this frame, and its traceback held the upload buffer until the next GC pass.
        # Slicers such as PrusaSlicer and OrcaSlicer show this text.
        return {
            "error": "Cannot connect to the printer. Please verify that the printer is online and on the "
            "same network as ankerctl."
        }, 503

    stored = archive_info.get("archive_relpath") if isinstance(archive_info, dict) else None
    archived = isinstance(stored, str) and bool(stored)
    relpath: str = stored if isinstance(stored, str) and stored else display
    selected = archived and (select or start_print)
    if selected:
        web.octoprint.select_file(printer_index, relpath)
    resource, download = _file_refs(relpath)
    reply = web.octoprint.upload_reply(relpath, display, resource, download, selected, start_print)
    reply.update(status="ok", upload_rate_mbps=rate_limit_mbps, upload_rate_source=rate_limit_source)
    return reply, 201, {"Location": resource}


def _start_archived(printer_index: int, relpath: str) -> ResponseReturnValue:
    """Print an archived file: sent to the printer again and started, as the history's reprint does."""
    with runtime.borrow_request_mqtt(printer_index) as mqtt:
        if _busy(mqtt) or web.octoprint._state_text(mqtt.get_state(), True) in ("Printing", "Paused"):
            raise web.octoprint.CommandError(409, "Printer already has an active print job")
    item, path = _archived_item(relpath)
    if item is None or path is None:
        web.octoprint.clear_selection(relpath=relpath)
        raise web.octoprint.CommandError(409, "The selected file is no longer in the archive")
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        web.octoprint.clear_selection(relpath=relpath)
        raise web.octoprint.CommandError(409, "The selected file is no longer in the archive") from None
    user_name = request.headers.get("User-Agent", "ankerctl").split(url_for("config.app_root"))[0]
    with runtime.app.config["config"].open() as cfg:
        rate_limit_mbps, _source = cli.util.resolve_upload_rate_mbps_with_source(cfg)
    # A flag, not the exception: its traceback would keep this frame, and the G-code in ``data``,
    # alive until the next GC pass (T-05.2-05).
    failed = False
    with runtime.app.svc.borrow("filetransfer") as ft:
        try:
            ft.send_bytes(
                data,
                item["filename"],
                user_name,
                rate_limit_mbps=rate_limit_mbps,
                start_print=True,
                printer_index=printer_index,
                archive_info={"archive_relpath": relpath, "archive_size": item.get("size")},
            )
        except ConnectionError as exc:
            log.error(f"OctoPrint job start: connection error: {exc}")
            failed = True
    if failed:
        return {"error": "Cannot connect to the printer; the print was not started."}, 503
    return "", 204


@bp.post("/api/files/local/<path:filename>")
def app_api_octoprint_file_command(filename: str) -> ResponseReturnValue:
    """``select`` (``print: true`` also starts it, scope control) and ``unselect``."""
    body = _json_body()
    command = web.octoprint.command_of(
        body,
        ("select", "unselect"),
        unsupported=("slice", "analyse", "copy", "move", "refresh_thumbnails", "uploadSd"),
    )
    start = body.get("print", False)
    if not isinstance(start, bool):
        raise web.octoprint.CommandError(400, "print must be true or false")
    printer_index = runtime._requested_printer_index()
    item, _path = _archived_item(filename)
    if item is None:
        return {"error": "File not found"}, 404
    if command == "unselect":
        web.octoprint.clear_selection(printer_index, relpath=filename)
        return "", 204
    if start and not auth.octoprint_scope_allows("control"):
        return {"error": "This application key lacks the 'control' scope needed to print."}, 403
    if start:
        _require_operational()
    web.octoprint.select_file(printer_index, filename)
    if start:
        return _start_archived(printer_index, filename)
    return "", 204


@bp.delete("/api/files/local/<path:filename>")
def app_api_octoprint_file_delete(filename: str) -> ResponseReturnValue:
    """Remove an archived file; the file of a running print is refused (409)."""
    history = _history()
    if history is None or not hasattr(history, "delete_archived_file"):
        return {"error": "File not found"}, 404
    result = history.delete_archived_file(filename, printer_index=runtime._requested_printer_index())
    if result == "missing":
        return {"error": "File not found"}, 404
    if result == "busy":
        return {"error": "Trying to delete a file that is currently in use"}, 409
    web.octoprint.clear_selection(relpath=filename)
    return "", 204
