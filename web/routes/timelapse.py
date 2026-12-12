"""Timelapse routes (blueprint `timelapse`): list, download and delete videos and snapshot
collections, and control the current capture (start, pause, resume, stop, dismiss).
"""

import os

from flask import Blueprint, jsonify, request
from flask.typing import ResponseReturnValue

from web import runtime

bp = Blueprint("timelapse", __name__)


@bp.get("/api/timelapses")
def app_api_timelapses() -> ResponseReturnValue:
    """List available timelapse videos."""
    printer_index = runtime._requested_printer_index()
    with runtime.borrow_mqtt(printer_index) as mqtt:
        if not mqtt or not mqtt.timelapse:
            return {"error": "Service unavailable"}, 503
        videos = mqtt.timelapse.list_videos()
        enabled = mqtt.timelapse.enabled
    return {"videos": videos, "enabled": enabled}


@bp.get("/api/timelapse-snapshots")
def app_api_timelapse_snapshots() -> ResponseReturnValue:
    """List available timelapse snapshot collections and frames."""
    printer_index = runtime._requested_printer_index()
    with runtime.borrow_mqtt(printer_index) as mqtt:
        if not mqtt or not mqtt.timelapse:
            return {"error": "Service unavailable"}, 503
        collections = mqtt.timelapse.list_snapshots()
        enabled = mqtt.timelapse.enabled
    return {"collections": collections, "enabled": enabled}


@bp.post("/api/timelapse/current/start")
def app_api_timelapse_current_start() -> ResponseReturnValue:
    printer_index = runtime._requested_printer_index()
    with runtime.borrow_mqtt(printer_index) as mqtt:
        if not mqtt:
            return {"error": "Service unavailable"}, 503
        try:
            filename = mqtt.start_timelapse_for_current_print()
        except RuntimeError as exc:
            return {"error": str(exc)}, 409
        state = runtime._build_runtime_state_payload(mqtt, printer_index=printer_index)
    return {"status": "ok", "filename": filename, **state}


@bp.post("/api/timelapse/current/dismiss")
def app_api_timelapse_current_dismiss() -> ResponseReturnValue:
    printer_index = runtime._requested_printer_index()
    with runtime.borrow_mqtt(printer_index) as mqtt:
        if not mqtt:
            return {"error": "Service unavailable"}, 503
        mqtt.dismiss_timelapse_start_offer()
        state = runtime._build_runtime_state_payload(mqtt, printer_index=printer_index)
    return {"status": "ok", **state}


@bp.post("/api/timelapse/current/pause")
def app_api_timelapse_current_pause() -> ResponseReturnValue:
    printer_index = runtime._requested_printer_index()
    with runtime.borrow_mqtt(printer_index) as mqtt:
        if not mqtt:
            return {"error": "Service unavailable"}, 503
        try:
            filename = mqtt.pause_timelapse_for_current_print()
        except RuntimeError as exc:
            return {"error": str(exc)}, 409
        state = runtime._build_runtime_state_payload(mqtt, printer_index=printer_index)
    return {"status": "ok", "filename": filename, **state}


@bp.post("/api/timelapse/current/resume")
def app_api_timelapse_current_resume() -> ResponseReturnValue:
    printer_index = runtime._requested_printer_index()
    with runtime.borrow_mqtt(printer_index) as mqtt:
        if not mqtt:
            return {"error": "Service unavailable"}, 503
        try:
            filename = mqtt.resume_timelapse_for_current_print()
        except RuntimeError as exc:
            return {"error": str(exc)}, 409
        state = runtime._build_runtime_state_payload(mqtt, printer_index=printer_index)
    return {"status": "ok", "filename": filename, **state}


@bp.post("/api/timelapse/current/stop")
def app_api_timelapse_current_stop() -> ResponseReturnValue:
    printer_index = runtime._requested_printer_index()
    with runtime.borrow_mqtt(printer_index) as mqtt:
        if not mqtt:
            return {"error": "Service unavailable"}, 503
        try:
            filename = mqtt.stop_timelapse_for_current_print()
        except RuntimeError as exc:
            return {"error": str(exc)}, 409
        state = runtime._build_runtime_state_payload(mqtt, printer_index=printer_index)
    return {"status": "ok", "filename": filename, **state}


@bp.get("/api/timelapse/<filename>")
def app_api_timelapse_download(filename: str) -> ResponseReturnValue:
    """Download a timelapse video."""
    from flask import send_file

    if "/" in filename or "\\" in filename or ".." in filename:
        return jsonify({"error": "invalid filename"}), 400
    printer_index = runtime._requested_printer_index()
    with runtime.borrow_mqtt(printer_index) as mqtt:
        if not mqtt or not mqtt.timelapse:
            return {"error": "Service unavailable"}, 503
        path = mqtt.timelapse.get_video_path(filename)
        captures_dir = os.path.realpath(mqtt.timelapse._captures_dir)
    if not path:
        return {"error": "Video not found"}, 404
    if not os.path.realpath(path).startswith(captures_dir + os.sep):
        return jsonify({"error": "invalid filename"}), 400
    return send_file(path, mimetype="video/mp4", as_attachment=False, download_name=filename)


@bp.delete("/api/timelapse/<filename>")
def app_api_timelapse_delete(filename: str) -> ResponseReturnValue:
    """Delete a timelapse video."""
    if "/" in filename or "\\" in filename or ".." in filename:
        return jsonify({"error": "invalid filename"}), 400
    printer_index = runtime._requested_printer_index()
    with runtime.borrow_mqtt(printer_index) as mqtt:
        if not mqtt or not mqtt.timelapse:
            return {"error": "Service unavailable"}, 503
        captures_dir = os.path.realpath(mqtt.timelapse._captures_dir)
        path = mqtt.timelapse.get_video_path(filename)
        if not path or not os.path.realpath(path).startswith(captures_dir + os.sep):
            return {"error": "Video not found"}, 404
        deleted = mqtt.timelapse.delete_video(filename)
    if not deleted:
        return {"error": "Video not found"}, 404
    return {"status": "ok"}


@bp.get("/api/timelapse-snapshot/<collection_id>/<filename>")
def app_api_timelapse_snapshot_download(collection_id: str, filename: str) -> ResponseReturnValue:
    """Return a timelapse snapshot JPG for preview or download."""
    from flask import send_file

    if (
        "/" in collection_id
        or "\\" in collection_id
        or ".." in collection_id
        or "/" in filename
        or "\\" in filename
        or ".." in filename
    ):
        return jsonify({"error": "invalid filename"}), 400

    printer_index = runtime._requested_printer_index()
    with runtime.borrow_mqtt(printer_index) as mqtt:
        if not mqtt or not mqtt.timelapse:
            return {"error": "Service unavailable"}, 503
        path = mqtt.timelapse.get_snapshot_path(collection_id, filename)
        captures_dir = os.path.realpath(mqtt.timelapse._captures_dir)

    if not path:
        return {"error": "Snapshot not found"}, 404
    if not os.path.realpath(path).startswith(captures_dir + os.sep):
        return jsonify({"error": "invalid filename"}), 400

    download = request.args.get("download")
    return send_file(
        path,
        mimetype="image/jpeg",
        as_attachment=download in {"1", "true", "yes"},
        download_name=filename,
    )


@bp.delete("/api/timelapse-snapshot/<collection_id>")
def app_api_timelapse_snapshot_collection_delete(collection_id: str) -> ResponseReturnValue:
    """Delete a snapshot collection or discard a resumable paused capture."""
    if "/" in collection_id or "\\" in collection_id or ".." in collection_id:
        return jsonify({"error": "invalid filename"}), 400

    printer_index = runtime._requested_printer_index()
    with runtime.borrow_mqtt(printer_index) as mqtt:
        if not mqtt or not mqtt.timelapse:
            return {"error": "Service unavailable"}, 503
        try:
            deleted = mqtt.timelapse.delete_snapshot_collection(collection_id)
        except RuntimeError as exc:
            return {"error": str(exc)}, 409

    if not deleted:
        return {"error": "Snapshot collection not found"}, 404
    return {"status": "ok"}


@bp.delete("/api/timelapse-snapshot/<collection_id>/<filename>")
def app_api_timelapse_snapshot_delete(collection_id: str, filename: str) -> ResponseReturnValue:
    """Delete an archived timelapse snapshot JPG."""
    if (
        "/" in collection_id
        or "\\" in collection_id
        or ".." in collection_id
        or "/" in filename
        or "\\" in filename
        or ".." in filename
    ):
        return jsonify({"error": "invalid filename"}), 400

    printer_index = runtime._requested_printer_index()
    with runtime.borrow_mqtt(printer_index) as mqtt:
        if not mqtt or not mqtt.timelapse:
            return {"error": "Service unavailable"}, 503
        try:
            deleted = mqtt.timelapse.delete_snapshot(collection_id, filename)
        except RuntimeError as exc:
            return {"error": str(exc)}, 409

    if not deleted:
        return {"error": "Snapshot not found"}, 404
    return {"status": "ok"}
