"""Camera routes (blueprint `camera`): the printer's raw H.264 stream `/video`, a single JPEG frame,
the MJPEG stream and snapshots, from the printer camera or an external camera.
"""

import logging
import os
import secrets
import subprocess
import time
from contextlib import suppress

from flask import Blueprint, Response, request

import web.camera
from web import auth, runtime, util
from web.lib.service import RunState, ServiceStoppedError

log = logging.getLogger("web")
bp = Blueprint("camera", __name__)


SNAPSHOT_FFMPEG_TIMEOUT_SEC = 30


@bp.get("/video")
def video_download():
    """
    Handles the video streaming/downloading feature in the Flask app
    """
    # Enforce API key auth when configured. There is no localhost/origin trust:
    # every caller (incl. the timelapse client) must present the key via session,
    # X-Api-Key header, or ?apikey= query param.
    api_key = runtime.app.config.get("api_key")
    if api_key:
        _hdr = request.headers.get("X-Api-Key", "")
        _qry = request.args.get("apikey", "")
        authed = (
            auth._session_is_authenticated()
            or auth._is_internal_video_request()
            or auth._camera_token_valid(request.args.get("camera_token", ""))
            or (_hdr and secrets.compare_digest(_hdr, api_key))
            or (_qry and secrets.compare_digest(_qry, api_key))
        )
        if not authed:
            log.warning("/video rejected: missing or invalid API key")
            return Response("Unauthorized", 401)

    for_timelapse = request.args.get("for_timelapse") == "1"
    printer_index = request.args.get("printer_index", default=runtime.app.config.get("printer_index", 0), type=int)

    def generate():
        if not runtime.app.config["login"] or not runtime._printer_video_supported(printer_index=printer_index):
            return
        vq = runtime.get_video_service(printer_index)
        if not vq:
            for msg in runtime.stream_videoqueue(printer_index, maxsize=runtime.VIDEO_STREAM_QUEUE_MAX):
                yield msg.data
            return
        if not for_timelapse and not getattr(vq, "video_enabled", False):
            return
        vq.viewer_connected()
        try:
            if vq.state == RunState.Stopped:
                try:
                    vq.start()
                    vq.await_ready()
                except ServiceStoppedError:
                    return
            for msg in runtime.stream_videoqueue(printer_index, maxsize=runtime.VIDEO_STREAM_QUEUE_MAX):
                yield msg.data
        finally:
            vq.viewer_disconnected()

    return Response(generate(), mimetype="video/mp4")


def _validate_selected_printer_camera(camera_settings, *, stream_state=True):
    if camera_settings.get("effective_source") != web.camera.CAMERA_SOURCE_PRINTER:
        return None

    printer_index = camera_settings.get("printer_index", runtime.app.config.get("printer_index", 0))
    if not runtime._printer_video_supported(printer_index=printer_index):
        return {"error": "Printer camera is not supported for the selected printer"}, 400

    if not stream_state:
        return None

    vq = runtime.get_video_service(printer_index)
    if not vq:
        return {"error": "Video service not available"}, 503
    if not getattr(vq, "video_enabled", False):
        return {"error": "Enable printer video before taking a snapshot"}, 409
    if not runtime._video_has_recent_frame(vq):
        return {
            "error": (
                "Printer video is enabled, but no live camera frames are available yet. "
                "Wait for live video to appear and try again."
            )
        }, 409
    return None


def _capture_selected_camera_snapshot_temp(
    camera_settings, *, scale=None, for_timelapse=False, require_active_stream=True
):
    camera_error = _validate_selected_printer_camera(camera_settings, stream_state=False)
    if camera_error is not None:
        raise ValueError(camera_error)

    ffmpeg_path = runtime._ffmpeg_path()
    if not ffmpeg_path:
        raise RuntimeError("ffmpeg not installed")

    if require_active_stream:
        camera_error = _validate_selected_printer_camera(camera_settings, stream_state=True)
        if camera_error is not None:
            raise ValueError(camera_error)

    temp_path = web.camera.create_temp_snapshot_file()
    host, port = runtime._local_web_host_port()
    extra_headers = auth._internal_video_header  # a fresh single-use token per ffmpeg run
    web.camera.capture_camera_snapshot_to_file(
        camera_settings,
        ffmpeg_path,
        temp_path,
        host=host,
        port=port,
        timeout=SNAPSHOT_FFMPEG_TIMEOUT_SEC,
        for_timelapse=for_timelapse,
        scale=scale,
        extra_headers=extra_headers,
    )
    return temp_path


@bp.get("/api/camera/frame")
def app_api_camera_frame():
    """Return a current frame from the selected camera as an inline JPEG."""
    from flask import after_this_request, send_file

    camera_settings = runtime._resolve_camera_settings(printer_index=runtime._requested_printer_index())
    if not camera_settings.get("effective_source"):
        return {"error": camera_settings.get("detail") or "No camera source is available"}, 400

    try:
        temp_path = _capture_selected_camera_snapshot_temp(camera_settings, scale=(1280, 720))
    except ValueError as exc:
        payload, status = exc.args[0]
        return payload, status
    except web.camera.CameraCaptureError as exc:
        return {"error": str(exc)}, 502
    except subprocess.TimeoutExpired:
        return {"error": "Camera frame timed out waiting for a response."}, 504
    except RuntimeError as exc:
        return util._internal_error(exc)
    except OSError as exc:
        return util._internal_error(exc, "Camera frame capture failed")

    @after_this_request
    def _cleanup(response):
        with suppress(OSError):
            os.remove(temp_path)
        return response

    return send_file(temp_path, mimetype="image/jpeg", as_attachment=False)


def _prewarm_video_service(printer_index, timeout=8.0):
    """Start the VideoQueue and wait for frames before ffmpeg connects.

    Calls viewer_connected() so _video_requested() returns True immediately,
    which causes worker_run() to activate the live stream rather than idling.
    Returns the VideoQueue instance so the caller can release the viewer session
    via viewer_disconnected() after the capture is complete.
    """
    vq = runtime.get_video_service(printer_index)
    if not vq:
        return None
    vq.viewer_connected()
    if vq.state == RunState.Stopped:
        try:
            vq.start()
            vq.await_ready()
        except Exception:
            vq.viewer_disconnected()
            return None
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if runtime._video_has_recent_frame(vq):
            break
        time.sleep(0.15)
    return vq


@bp.get("/api/camera/stream")
def app_api_camera_stream():
    """Return a persistent MJPEG preview stream for both printer and external cameras."""
    printer_index = runtime._requested_printer_index()
    camera_settings = runtime._resolve_camera_settings(printer_index=printer_index)
    effective_source = camera_settings.get("effective_source")

    fps_raw = request.args.get("fps", None)
    quality_raw = request.args.get("quality", "5")
    source_param = request.args.get("source", "auto")
    try:
        fps = max(1, min(30, int(fps_raw))) if fps_raw is not None else None
        quality = max(1, min(31, int(quality_raw)))
    except (TypeError, ValueError):
        fps = None
        quality = 5

    if source_param == web.camera.CAMERA_SOURCE_PRINTER:
        effective_source = web.camera.CAMERA_SOURCE_PRINTER
    elif source_param == web.camera.CAMERA_SOURCE_EXTERNAL:
        effective_source = web.camera.CAMERA_SOURCE_EXTERNAL

    if effective_source == web.camera.CAMERA_SOURCE_PRINTER:
        ffmpeg_path = runtime._ffmpeg_path()
        if not ffmpeg_path:
            return {"error": "ffmpeg not installed"}, 500

        flask_host, flask_port = runtime._local_web_host_port()

        # The prewarm blocks until frames flow (~4s cold start). Werkzeug buffers
        # headers together with the first body chunk, so HA/Frigate would time
        # out waiting for headers. Yielding a 2-byte MJPEG preamble first flushes
        # headers immediately; MJPEG clients ignore pre-boundary preamble data.
        def generate():
            yield b"\r\n"  # flush response headers before blocking on prewarm
            prewarm_vq = _prewarm_video_service(printer_index)
            video_url = f"http://{flask_host}:{flask_port}/video?for_timelapse=1&printer_index={printer_index}"
            subscription = None
            try:
                # One transcode per printer and setting, shared by every viewer (T-05.4-02).
                subscription = web.camera.shared_mjpeg_streams.acquire(
                    (web.camera.CAMERA_SOURCE_PRINTER, printer_index, fps or 5, quality),
                    lambda: web.camera.open_printer_mjpeg_stream(
                        ffmpeg_path,
                        video_url,
                        fps=fps or 5,
                        scale=(1280, 720),
                        quality=quality,
                        # Called for each ffmpeg it starts: a fresh single-use token each time,
                        # never the API key (SEC-08, T-02.9-02).
                        extra_headers=auth._internal_video_header(),
                    ),
                )
                for frame in subscription.frames():
                    yield (
                        b"--frame\r\n"
                        b"Content-Type: image/jpeg\r\n"
                        b"Cache-Control: no-store\r\n"
                        b"Content-Length: " + str(len(frame)).encode("ascii") + b"\r\n\r\n" + frame + b"\r\n"
                    )
            except web.camera.CameraCaptureError:
                pass
            finally:
                # A client disconnect closes this generator, not the inner frames() one.
                if subscription is not None:
                    subscription.release()
                if prewarm_vq is not None:
                    prewarm_vq.viewer_disconnected()

    elif effective_source == web.camera.CAMERA_SOURCE_EXTERNAL:
        stream_url = web.camera.external_stream_url(camera_settings)
        if not stream_url:
            return {"error": "External camera has no stream URL configured."}, 400
        ffmpeg_path = runtime._ffmpeg_path()
        if not ffmpeg_path:
            return {"error": "ffmpeg not installed"}, 500
        try:
            # One transcode per camera URL, shared by every viewer (T-05.4-02).
            subscription = web.camera.shared_mjpeg_streams.acquire(
                (web.camera.CAMERA_SOURCE_EXTERNAL, stream_url),
                lambda: web.camera.open_external_mjpeg_stream(
                    ffmpeg_path,
                    stream_url,
                    scale=(1280, 720),
                ),
            )
        except ValueError as exc:  # a stored URL that the URL checks now refuse
            return {"error": str(exc)}, 400
        except web.camera.CameraCaptureError as exc:
            return {"error": str(exc)}, 502

        # The subscription is held from here. If the body is never iterated (HEAD, early
        # disconnect) generate()'s finally never runs, so the response's close hook releases it
        # too; release() is idempotent.
        stop_stream = subscription.release

        def generate():
            try:
                for frame in subscription.frames():
                    yield (
                        b"--frame\r\n"
                        b"Content-Type: image/jpeg\r\n"
                        b"Cache-Control: no-store\r\n"
                        b"Content-Length: " + str(len(frame)).encode("ascii") + b"\r\n\r\n" + frame + b"\r\n"
                    )
            finally:
                stop_stream()

    else:
        return {"error": "No camera source is currently active."}, 400

    response = Response(generate(), mimetype="multipart/x-mixed-replace; boundary=frame")
    response.headers["Cache-Control"] = "no-store"
    if effective_source == web.camera.CAMERA_SOURCE_EXTERNAL:
        response.call_on_close(stop_stream)
    return response


@bp.get("/api/snapshot")
def app_api_snapshot():
    """Capture a JPEG snapshot from the camera and return it.

    With ``?save=1`` the snapshot is also archived into the Snapshots gallery.
    """
    import subprocess
    from datetime import datetime

    from flask import after_this_request, send_file

    printer_index = runtime._requested_printer_index()
    camera_settings = runtime._resolve_camera_settings(printer_index=printer_index)
    if not camera_settings.get("effective_source"):
        return {"error": camera_settings.get("detail") or "No camera source is available"}, 400

    prewarm_vq = None
    if camera_settings.get("effective_source") == web.camera.CAMERA_SOURCE_PRINTER:
        prewarm_vq = _prewarm_video_service(printer_index)

    try:
        temp_path = _capture_selected_camera_snapshot_temp(
            camera_settings, for_timelapse=True, require_active_stream=False
        )
    except ValueError as exc:
        payload, status = exc.args[0]
        return payload, status
    except web.camera.CameraCaptureError as exc:
        return util._internal_error(exc, "Snapshot failed")
    except subprocess.TimeoutExpired:
        return {
            "error": "Snapshot timed out waiting for a camera frame. Wait for the camera to respond and try again."
        }, 504
    except RuntimeError as exc:
        return util._internal_error(exc)
    except OSError as err:
        return util._internal_error(err, "Snapshot could not run ffmpeg")
    finally:
        if prewarm_vq is not None:
            prewarm_vq.viewer_disconnected()

    # Register the temp-file cleanup before anything else can fail.
    @after_this_request
    def _cleanup(response):
        with suppress(OSError):
            os.remove(temp_path)
        return response

    # Archiving into the Snapshots gallery is opt-in (?save=1, the UI button).
    # Home Assistant polls this URL as a camera still image; a plain GET must
    # not write to disk or count against snapshot retention.
    if not auth._truthy_query_flag(request.args.get("save")):
        return send_file(temp_path, mimetype="image/jpeg", as_attachment=False)

    taken_at = datetime.now().astimezone()
    with runtime.borrow_mqtt(printer_index) as mqtt:
        timelapse = getattr(mqtt, "timelapse", None) if mqtt else None
        if timelapse:
            try:
                timelapse.save_manual_snapshot(
                    temp_path,
                    camera_settings=camera_settings,
                    taken_at=taken_at,
                )
            except OSError as err:
                log.warning(f"Manual snapshot archive save failed: {err}")

    return send_file(temp_path, mimetype="image/jpeg", as_attachment=False)
