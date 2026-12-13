"""File routes (blueprint `files`): the printer's storage file list and thumbnails, and printing
a file already on the printer. The OctoPrint-compatible upload `/api/files/local` is in
`web/routes/octoprint.py`.
"""

import logging
import os

from flask import Blueprint, request, url_for
from flask.typing import ResponseReturnValue

import cli.mqtt
import cli.util
from web import previews, printer_ops, runtime

log = logging.getLogger("web")
bp = Blueprint("files", __name__)


@bp.get("/api/files/printer")
def app_api_files_printer() -> ResponseReturnValue:
    printer_index = runtime._requested_printer_index()
    source = str(request.args.get("source", "onboard") or "onboard").strip().lower()
    if source not in {"onboard", "usb"}:
        return {"error": "Invalid storage source"}, 400
    raw_value = request.args.get("value")
    source_value = None
    if raw_value not in (None, ""):
        try:
            source_value = int(raw_value)
        except ValueError:
            return {"error": "value must be an integer"}, 400

    result, error = printer_ops._probe_printer_storage_files(
        source=source, source_value=source_value, printer_index=printer_index
    )
    if error:
        payload, status = error
        return payload, status

    resolved_source = "onboard" if result["source_value"] == 1 else source
    files = []
    for entry in result["files"]:
        item = dict(entry)
        item["thumbnail_url"] = url_for(
            "files.app_api_files_printer_thumbnail",
            path=item.get("path", ""),
            source=resolved_source,
            printer_index=printer_index,
        )
        files.append(item)

    return {
        "status": "ok",
        "source": resolved_source,
        "source_value": result["source_value"],
        "reply_count": result["reply_count"],
        "files": files,
    }


@bp.get("/api/files/printer/thumbnail")
def app_api_files_printer_thumbnail() -> ResponseReturnValue:
    printer_index = runtime._requested_printer_index()
    source = str(request.args.get("source", "") or "").strip().lower() or None
    try:
        file_path, _ = _validate_printer_storage_path(request.args.get("path"), source=source)
    except ValueError as exc:
        return {"error": str(exc)}, 400

    with runtime.borrow_mqtt(printer_index) as mqtt:
        if not mqtt:
            return {"error": "Service unavailable"}, 503
        preview_url = mqtt.get_cached_stored_file_preview_url(file_path)
        if not preview_url:
            allow_probe = not (mqtt.is_printing or mqtt.has_pending_print_start or mqtt.is_preparing_print)
            preview_url = mqtt.get_stored_file_preview_url(file_path, allow_probe=allow_probe)

    if not preview_url:
        return {"error": "Thumbnail not available for this stored file"}, 404

    return previews._proxy_preview_image_response(preview_url)


@bp.post("/api/files/printer/print")
def app_api_files_printer_print() -> ResponseReturnValue:
    printer_index = runtime._requested_printer_index()
    payload = request.get_json(silent=True) or {}
    source = str(payload.get("source", "") or "").strip().lower() or None
    if source is not None and source not in {"onboard", "usb"}:
        return {"error": "Invalid storage source"}, 400

    try:
        file_path, inferred_source = _validate_printer_storage_path(payload.get("path"), source=source)
    except ValueError as exc:
        return {"error": str(exc)}, 400

    with runtime.borrow_request_mqtt(printer_index) as mqtt:
        if mqtt.is_printing or mqtt.has_pending_print_start or mqtt.is_preparing_print:
            return {"error": "Printer is already busy with another print job"}, 409
        started = mqtt.start_stored_file(file_path)

    if not started:
        return {
            "error": (
                "Selected file preview loaded, but the printer did not confirm the job start. "
                "Stored-file launching is still incomplete for this firmware."
            )
        }, 504

    return {
        "status": "ok",
        "source": inferred_source,
        "path": file_path,
        "name": os.path.basename(file_path),
    }


def _validate_printer_storage_path(file_path, source=None):
    if not isinstance(file_path, str) or not file_path.strip():
        raise ValueError("Stored file path is required")

    normalized_path = file_path.strip()
    inferred_source = cli.mqtt.infer_storage_source_from_path(normalized_path)
    if inferred_source not in {"onboard", "usb"}:
        raise ValueError("Unsupported stored file path")

    if source is not None and inferred_source != source:
        raise ValueError(f"Stored file path does not match source '{source}'")

    return normalized_path, inferred_source
