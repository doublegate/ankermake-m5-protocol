"""Console log route and the developer debug routes (blueprint `debug`).

The `/api/debug/*` routes exist only when `ANKERCTL_DEV_MODE=true` at import time:
`create_blueprint()` builds the blueprint with or without them, and `web/__init__.py`
registers it once.
"""

import os
import threading

from flask import Blueprint, request

from web import logbuffers, printer_ops, runtime, util


def create_blueprint():
    """The `debug` blueprint: the console log route, plus the `/api/debug/*` routes when
    `ANKERCTL_DEV_MODE=true`. Called once per app by `web/__init__.py`, when it is imported."""
    bp = Blueprint("debug", __name__)

    @bp.get("/api/console/logs")
    def app_api_console_logs():
        buffer = logbuffers._get_console_log_buffer()
        limit = max(1, min(request.args.get("limit", 200, type=int), 1000))
        after_id = request.args.get("after", default=None, type=int)
        return buffer.snapshot(limit=limit, after_id=after_id)

    if os.getenv("ANKERCTL_DEV_MODE", "false").lower() == "true":

        @bp.get("/api/debug/state")
        def app_api_debug_state():
            printer_index = runtime._requested_printer_index()
            with runtime.borrow_mqtt(printer_index) as mqtt:
                if not mqtt:
                    return {"error": "Service unavailable"}, 503
                return mqtt.get_state()

        @bp.post("/api/debug/config")
        def app_api_debug_config():
            payload = request.get_json(silent=True) or {}
            debug_logging = payload.get("debug_logging")
            printer_index = runtime._requested_printer_index()
            with runtime.borrow_mqtt(printer_index) as mqtt:
                if not mqtt:
                    return {"error": "Service unavailable"}, 503
                if debug_logging is not None:
                    mqtt.set_debug_logging(bool(debug_logging))
            return {"status": "ok"}

        @bp.post("/api/debug/simulate")
        def app_api_debug_simulate():
            payload = request.get_json(silent=True) or {}
            event_type = payload.get("type")
            event_payload = payload.get("payload") or {}
            printer_index = runtime._requested_printer_index()
            mqtt_svc = runtime.get_mqtt_service(printer_index)
            if (
                event_type in ("start", "finish", "fail")
                and mqtt_svc is not None
                and getattr(mqtt_svc, "is_printing", False)
            ):
                return {"error": "Cannot simulate print lifecycle events while a real print is in progress"}, 409
            with runtime.borrow_mqtt(printer_index) as mqtt:
                if not mqtt:
                    return {"error": "Service unavailable"}, 503
                mqtt.simulate_event(event_type, event_payload)
            return {"status": "ok"}

        @bp.get("/api/debug/logs")
        def app_api_debug_logs_list():
            import glob

            if not runtime._log_dir:
                return {"files": [], "warning": "No log directory configured (set ANKERCTL_LOG_DIR)"}
            files = glob.glob(os.path.join(runtime._log_dir, "*.log"))
            return {"files": sorted([os.path.basename(f) for f in files])}

        @bp.get("/api/debug/logs/<filename>")
        def app_api_debug_logs_content(filename):
            import collections

            if not runtime._log_dir:
                return {"error": "No log directory configured (set ANKERCTL_LOG_DIR)"}, 404
            # basic path traversal protection
            if "/" in filename or "\\" in filename or ".." in filename or not filename.endswith(".log"):
                return {"error": "Invalid filename"}, 400

            filepath = os.path.join(runtime._log_dir, filename)
            if not os.path.realpath(filepath).startswith(os.path.realpath(runtime._log_dir) + os.sep):
                return {"error": "Invalid filename"}, 400
            if not os.path.exists(filepath):
                return {"error": "File not found"}, 404

            lines_count = max(1, min(request.args.get("lines", 500, type=int), 10000))

            try:
                with open(filepath, encoding="utf-8", errors="replace") as f:
                    # Use collections.deque to keep only last N lines efficiently
                    lines = list(collections.deque(f, lines_count))
                    content = "".join(lines)
                    return {"filename": filename, "content": content}
            except Exception as e:
                return util._internal_error(e, "Could not read the log file")

        @bp.get("/api/debug/services")
        def app_api_debug_services():
            result = {}
            for name, svc in runtime.app.svc.svcs.items():
                result[name] = {
                    "state": svc.state.name,
                    "wanted": svc.wanted,
                    "refs": runtime.app.svc.refs.get(name, 0),
                    "type": type(svc).__name__,
                }
            return {"services": result}

        @bp.post("/api/debug/services/<name>/restart")
        def app_api_debug_service_restart(name):
            if name not in runtime.app.svc.svcs:
                return {"error": f"Unknown service: {name}"}, 404
            svc = runtime.app.svc.svcs[name]
            threading.Thread(target=svc.restart, daemon=True).start()
            return {"status": "restarting"}

        @bp.post("/api/debug/services/<name>/test")
        def app_api_debug_service_test(name):
            """Run a quick connectivity probe for a PPPP service."""
            if name != runtime.LEGACY_PPPP_SERVICE_NAME and not name.startswith(runtime.PPPP_SERVICE_PREFIX):
                return {"error": f"Test not supported for service '{name}'"}, 400

            import web.service.pppp as pppp_svc

            config = runtime.app.config["config"]
            idx = runtime.app.config["printer_index"]
            if name.startswith(runtime.PPPP_SERVICE_PREFIX):
                try:
                    idx = int(name.split(":", 1)[1])
                except (TypeError, ValueError):
                    return {"error": f"Invalid PPPP service name '{name}'"}, 400

            if not config:
                return {"error": "No printer configured"}, 503

            ok = pppp_svc.probe_pppp(config, idx)
            return {"result": "ok" if ok else "fail"}

        @bp.get("/api/debug/bed-leveling")
        def app_api_debug_bed_leveling():
            """Read the bed leveling grid from the printer (debug endpoint).

            Delegates to _read_bed_leveling_grid() for the actual work.
            """
            printer_index = runtime._requested_printer_index()
            mqtt_svc = runtime.get_mqtt_service(printer_index)
            if mqtt_svc is not None and getattr(mqtt_svc, "is_printing", False):
                return {"error": "Cannot read bed leveling data while printing"}, 409
            data, err = printer_ops._read_bed_leveling_grid(printer_index=printer_index)
            if err is not None:
                return err
            return data

        @bp.get("/api/debug/printer-report/<name>")
        def app_api_debug_printer_report(name):
            printer_index = runtime._requested_printer_index()
            mqtt_svc = runtime.get_mqtt_service(printer_index)
            if mqtt_svc is not None and getattr(mqtt_svc, "is_printing", False):
                return {"error": "Cannot read printer report while printing"}, 409
            try:
                return printer_ops._read_printer_report(name, printer_index=printer_index)
            except KeyError:
                return {"error": f"Unknown printer report: {name}"}, 404
            except TimeoutError as exc:
                return {"error": str(exc)}, 504
            except ConnectionError as exc:
                return {"error": str(exc)}, 503

    return bp
