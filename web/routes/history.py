"""Print history routes (blueprint `history`): list, clear and delete entries, entry thumbnails
and reprinting an entry.
"""

import logging
import os

from flask import Blueprint, request, url_for
from flask.typing import ResponseReturnValue

import cli.util
from web import previews, runtime

log = logging.getLogger("web")
bp = Blueprint("history", __name__)


@bp.get("/api/history")
def app_api_history() -> ResponseReturnValue:
    """Return print history as JSON with pagination.

    Query params:
      filter: "active" (default) | "all" | <integer printer index>
    """
    printer_index = runtime._requested_printer_index()
    limit = request.args.get("limit", 50, type=int)
    offset = request.args.get("offset", 0, type=int)
    limit = max(1, min(limit, 500))
    offset = max(0, offset)

    filter_arg = (request.args.get("filter") or "active").lower()
    if filter_arg == "all":
        history_filter = None
        selected_history_printer_index = None
    elif filter_arg == "active":
        history_filter = printer_index
        selected_history_printer_index = printer_index
    else:
        try:
            selected_history_printer_index = int(filter_arg)
        except (TypeError, ValueError):
            selected_history_printer_index = printer_index
        history_filter = selected_history_printer_index

    # Build a name lookup from config so each entry carries a printer_name.
    printer_names = {}
    config = runtime.app.config.get("config")
    if config:
        try:
            with config.open() as cfg:
                if cfg:
                    for i, p in enumerate(cfg.printers):
                        printer_names[i] = p.name
        except Exception as exc:
            log.debug(f"History: could not read printer names from the config: {exc}")

    with runtime.borrow_mqtt(printer_index) as mqtt:
        if not mqtt:
            return {"entries": [], "total": 0}
        entries = mqtt.history.get_history(limit=limit, offset=offset, printer_index=history_filter)
        total = mqtt.history.get_count(printer_index=history_filter)
    serialized_entries = []
    for entry in entries:
        item = dict(entry)
        thumbnail_printer_index = item.get("printer_index")
        if thumbnail_printer_index is None:
            thumbnail_printer_index = selected_history_printer_index if history_filter is not None else printer_index
        item["thumbnail_url"] = (
            url_for(
                "history.app_api_history_thumbnail",
                entry_id=item["id"],
                printer_index=thumbnail_printer_index,
            )
            if item.get("thumbnail_available")
            else None
        )
        pi = item.get("printer_index")
        if pi is not None:
            item["printer_name"] = printer_names.get(pi, f"Printer {pi}")
        else:
            item["printer_name"] = None
        serialized_entries.append(item)
    return {"entries": serialized_entries, "total": total}


@bp.delete("/api/history")
def app_api_history_clear() -> ResponseReturnValue:
    """Clear print history within the current history filter scope."""
    requested_printer_index = runtime._requested_printer_index()
    filter_arg = (request.args.get("filter") or "active").lower()
    if filter_arg == "all":
        clear_printer_index = None
    elif filter_arg == "active":
        clear_printer_index = requested_printer_index
    else:
        try:
            clear_printer_index = int(filter_arg)
        except (TypeError, ValueError):
            clear_printer_index = requested_printer_index
    with runtime.borrow_request_mqtt(requested_printer_index) as mqtt:
        if mqtt.history.has_active_entry(printer_index=clear_printer_index):
            return {"error": "Cannot clear history while a print is in progress"}, 409
        mqtt.history.clear(printer_index=clear_printer_index)
    return {"status": "ok"}


@bp.post("/api/history/delete")
def app_api_history_delete_selected() -> ResponseReturnValue:
    printer_index = runtime._requested_printer_index()
    payload = request.get_json(silent=True) or {}
    raw_ids = payload.get("ids")
    if not isinstance(raw_ids, list):
        return {"error": "ids must be a list of history entry ids"}, 400

    entry_ids = []
    for raw_id in raw_ids:
        try:
            entry_id = int(raw_id)
        except (TypeError, ValueError):
            return {"error": "ids must contain integers"}, 400
        if entry_id > 0 and entry_id not in entry_ids:
            entry_ids.append(entry_id)

    if not entry_ids:
        return {"error": "No history entries were selected"}, 400

    with runtime.borrow_mqtt(printer_index) as mqtt:
        if not mqtt:
            return {"error": "Service unavailable"}, 503
        entries = [mqtt.history.get_entry(entry_id) for entry_id in entry_ids]
        active = [entry for entry in entries if entry and entry.get("status") == "started"]
        if active:
            return {"error": "Cannot delete an in-progress history entry"}, 409
        deleted = mqtt.history.delete_entries(entry_ids)

    return {
        "status": "ok",
        "deleted": deleted,
        "requested": len(entry_ids),
    }


@bp.get("/api/history/<int:entry_id>/thumbnail")
def app_api_history_thumbnail(entry_id: int) -> ResponseReturnValue:
    from flask import send_file

    printer_index = runtime._requested_printer_index()
    with runtime.borrow_mqtt(printer_index) as mqtt:
        if not mqtt:
            return {"error": "Service unavailable"}, 503
        entry = mqtt.history.get_entry(entry_id)
        if not entry:
            return {"error": "History entry not found"}, 404
        thumbnail_path = mqtt.history.get_thumbnail_path(entry_id)
        preview_url = entry.get("preview_url")

    if thumbnail_path:
        response = send_file(
            thumbnail_path,
            mimetype="image/png",
            as_attachment=False,
            download_name=os.path.basename(thumbnail_path),
        )
        response.headers["Cache-Control"] = "private, max-age=600"
        return response

    if preview_url:
        return previews._proxy_preview_image_response(preview_url)

    return {"error": "Thumbnail not available for this history entry"}, 404


@bp.post("/api/history/<int:entry_id>/reprint")
def app_api_history_reprint(entry_id: int) -> ResponseReturnValue:
    user_name = request.headers.get("User-Agent", "ankerctl").split(url_for("config.app_root"))[0]
    printer_index = runtime._requested_printer_index()

    with runtime.borrow_mqtt(printer_index) as mqtt:
        if not mqtt:
            return {"error": "Service unavailable"}, 503
        if mqtt.is_printing or mqtt.has_pending_print_start or mqtt.is_preparing_print:
            return {"error": "Printer is already busy with another print job"}, 409
        entry = mqtt.history.get_entry(entry_id)
        if not entry:
            return {"error": "History entry not found"}, 404
        archive_path = mqtt.history.get_archive_path(entry_id)
        if not archive_path:
            return {"error": "No archived GCode is available for this history entry"}, 404

    with runtime.app.config["config"].open() as cfg:
        rate_limit_mbps, rate_limit_source = cli.util.resolve_upload_rate_mbps_with_source(cfg)

    try:
        with open(archive_path, "rb") as fh:
            archive_bytes = fh.read()
    except FileNotFoundError:
        return {"error": "Archived GCode is no longer available"}, 404

    with runtime.app.svc.borrow("filetransfer") as ft:
        if not ft:
            return {"error": "File transfer service unavailable"}, 503
        try:
            ft.send_bytes(
                archive_bytes,
                entry["filename"],
                user_name,
                rate_limit_mbps=rate_limit_mbps,
                start_print=True,
                printer_index=printer_index,
                archive_info={
                    "archive_relpath": entry.get("archive_relpath"),
                    "archive_size": entry.get("archive_size"),
                },
            )
        except ConnectionError as exc:
            log.error(f"History reprint connection error: {exc}")
            return {"error": str(exc)}, 503

    return {
        "status": "ok",
        "name": entry["filename"],
        "upload_rate_mbps": rate_limit_mbps,
        "upload_rate_source": rate_limit_source,
    }
