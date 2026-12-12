"""Snapshots of the selected camera through the local web server (QUAL-05).

The snapshot route (``web/routes/camera.py``), the Apprise notifier (``web/notifications.py``)
and the timelapse (``web/service/timelapse.py``) each used to assemble the same ffmpeg call:
the local host and port of ``/video``, a temp file and the authentication header. The copies
drifted (the timelapse ignored ``webserver run --port``; one copy once put the API key into
ffmpeg's URL). This module is the one place that builds that call:

- host and port come from ``runtime._local_web_host_port()`` (``FLASK_HOST``/``FLASK_PORT``,
  else the port the server was started with);
- ffmpeg authenticates to ``/video`` with ``auth._internal_video_header``, passed as a factory
  so every ffmpeg run spends its own single-use token, never the API key (SEC-08, T-02.9-02);
- the capture itself, its timeouts and the cleanup of a failed output file stay in
  ``web.camera.capture_camera_snapshot_to_file``.

ffmpeg's path is looked up by the caller (``runtime._ffmpeg_path()``), which reports a missing
binary in its own way.
"""

from collections.abc import Mapping
from typing import Any

import web.camera
from web import auth, runtime


def capture_local_snapshot(
    camera_settings: Mapping[str, Any],
    ffmpeg_path: str,
    output_path: str,
    *,
    timeout: float,
    for_timelapse: bool = False,
    scale: tuple[int, int] | None = None,
) -> None:
    """Capture one JPEG from the selected camera into ``output_path``.

    Raises what ``web.camera.capture_camera_snapshot_to_file`` raises (``CameraCaptureError``,
    ``subprocess.TimeoutExpired``, ``OSError``); ``output_path`` is removed on failure.
    """
    host, port = runtime._local_web_host_port()
    web.camera.capture_camera_snapshot_to_file(
        camera_settings,
        ffmpeg_path,
        output_path,
        host=host,
        port=port,
        timeout=timeout,
        for_timelapse=for_timelapse,
        scale=scale,
        extra_headers=auth._internal_video_header,  # a fresh single-use token per ffmpeg run
    )


def capture_local_snapshot_temp(
    camera_settings: Mapping[str, Any],
    ffmpeg_path: str,
    *,
    timeout: float,
    for_timelapse: bool = False,
    scale: tuple[int, int] | None = None,
) -> str:
    """Like :func:`capture_local_snapshot`, into a new ``.jpg`` temp file; returns its path.

    The caller owns the file. On failure it has already been removed.
    """
    output_path = web.camera.create_temp_snapshot_file()
    capture_local_snapshot(
        camera_settings, ffmpeg_path, output_path, timeout=timeout, for_timelapse=for_timelapse, scale=scale
    )
    return output_path
