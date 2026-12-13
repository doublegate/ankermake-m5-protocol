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

from flask import Blueprint, request, url_for
from flask.typing import ResponseReturnValue
from werkzeug.exceptions import HTTPException

import cli.util
import web.octoprint
from libflagship.ppppapi import FileUploadInfo
from web import auth, runtime
from web.lib.service import ServiceUnavailableError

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


@bp.get("/api/printer")
def app_api_octoprint_printer() -> ResponseReturnValue:
    state, online = _octoprint_status()
    if not online:
        return {"error": "Printer is not operational"}, 409
    return web.octoprint.printer_payload(state, online)


@bp.get("/api/job")
def app_api_octoprint_job() -> ResponseReturnValue:
    return web.octoprint.job_payload(*_octoprint_status())


@bp.post("/api/files/local")
def app_api_files_local() -> ResponseReturnValue:
    """
    Handles the uploading of files to Flask server

    Returns:
        A dictionary containing file details
    """
    user_name = request.headers.get("User-Agent", "ankerctl").split(url_for("config.app_root"))[0]

    try:
        no_act = not cli.util.parse_http_bool(request.form.get("print", "false"))
    except ValueError:
        return {"error": "Invalid value for 'print' field"}, 400

    if not no_act and not auth.octoprint_scope_allows("control"):
        # An application key with the files scope may upload, but starting a print needs control.
        return {"error": "This application key lacks the 'control' scope needed to print."}, 403

    fd = request.files.get("file")
    if fd is None:
        return {"error": "The upload has no file"}, 400
    # Refused here (T-07.6-05): FileUploadInfo would otherwise send a file whose name is empty
    # once sanitized ("", "..", a bare directory) to the printer.
    if not FileUploadInfo.sanitize_filename(os.path.basename(fd.filename or "")):
        return {"error": "The upload has no file name"}, 400
    # Snapshot the requested printer index at request time so the upload targets
    # the page's printer even if another tab switches the global active printer.
    printer_index = runtime._requested_printer_index()

    # Upload-only requests are harmless during a print; only block requests
    # that would start a new print on top of the active job.
    if not no_act:
        try:
            with runtime.borrow_mqtt(printer_index) as mqtt:
                if mqtt is None:
                    raise ServiceUnavailableError("no MQTT service for this printer")
                if mqtt.is_printing or mqtt.has_pending_print_start or mqtt.is_preparing_print:
                    return {"error": "Printer is already busy with another print job"}, 409
        except ServiceUnavailableError as err:
            log.warning(f"Upload with print refused: {err}")
            # Shown by slicers such as PrusaSlicer and OrcaSlicer.
            cli.util.http_abort(
                503,
                "Print not started: the printer's status is unavailable (no MQTT connection), "
                "so ankerctl cannot check that the printer is idle.\n"
                "\n"
                "Upload the file without printing and start it on the printer.",
            )

    with runtime.app.config["config"].open() as cfg:
        rate_limit_mbps, rate_limit_source = cli.util.resolve_upload_rate_mbps_with_source(cfg)

    transfer_failed = False
    with runtime.app.svc.borrow("filetransfer") as ft:
        try:
            ft.send_file(
                fd, user_name, rate_limit_mbps=rate_limit_mbps, start_print=not no_act, printer_index=printer_index
            )
        except ConnectionError as E:
            log.error(f"Connection error: {E}")
            transfer_failed = True
    if transfer_failed:
        # Answered outside the except block (T-05.2-05): raising there kept the exception in
        # this frame, and its traceback held the upload buffer until the next GC pass.
        # This message will be shown in i.e. PrusaSlicer, so attempt to
        # provide a readable explanation.
        cli.util.http_abort(
            503,
            "Cannot connect to printer!\n\nPlease verify that printer is online, and on the same network as ankerctl.",
        )

    return {
        "status": "ok",
        "upload_rate_mbps": rate_limit_mbps,
        "upload_rate_source": rate_limit_source,
    }
