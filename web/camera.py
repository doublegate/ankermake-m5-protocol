import contextlib
import os
import queue
import subprocess
import tempfile
import threading
from collections.abc import Callable, Hashable, Iterator, Mapping
from typing import Any

import cli.model


def _scrub_url_credentials(text):
    """Remove embedded credentials from URLs in ffmpeg error output."""
    import re

    return re.sub(r"([a-z]+://)([^:@/\s]+:[^@/\s]+@)", r"\1***@", text)


CAMERA_SOURCE_PRINTER = "printer"
CAMERA_SOURCE_EXTERNAL = "external"
DEFAULT_EXTERNAL_REFRESH_SEC = 3
PRINTERS_WITHOUT_CAMERA = {"V8110"}
RTSP_LOW_LATENCY_INPUT_ARGS = ["-fflags", "nobuffer", "-probesize", "32768", "-analyzeduration", "0"]
_ALLOWED_CAMERA_URL_SCHEMES = {"http", "https", "rtsp", "rtmp"}
# ffmpeg protocols allowed for camera inputs: never "file", so a playlist or manifest served by a
# camera URL cannot make ffmpeg read local files (SEC-03).
FFMPEG_NETWORK_PROTOCOLS = "http,https,tcp,tls,rtsp,rtmp,udp,rtp"
_MJPEG_STALE_READ_TIMEOUT_SEC = 10.0
_MJPEG_READER_QUEUE_SIZE = 4
_MJPEG_READ_DONE = object()


class CameraCaptureError(RuntimeError):
    pass


def _validate_camera_url(url: str | None, field_name: str) -> None:
    if not url:
        return
    from urllib.parse import urlparse

    scheme = urlparse(url).scheme.lower()
    if scheme not in _ALLOWED_CAMERA_URL_SCHEMES:
        raise ValueError(
            f"{field_name} uses disallowed scheme '{scheme}'. Allowed: {', '.join(sorted(_ALLOWED_CAMERA_URL_SCHEMES))}"
        )
    from web.lib.outbound import BlockedURL, check_configured_url

    try:
        check_configured_url(url, schemes=_ALLOWED_CAMERA_URL_SCHEMES)
    except BlockedURL as exc:
        raise ValueError(f"{field_name}: {exc}") from exc


def default_camera_settings() -> dict[str, Any]:
    return {
        "source": CAMERA_SOURCE_PRINTER,
        "external": {
            "name": "",
            "stream_url": "",
            "snapshot_url": "",
            "refresh_sec": DEFAULT_EXTERNAL_REFRESH_SEC,
        },
        "integration": {
            "enabled": False,
        },
    }


def normalize_integration_settings(data: object) -> dict[str, bool]:
    if not isinstance(data, dict):
        data = {}
    return {"enabled": bool(data.get("enabled"))}


def printer_supports_camera(printer_or_model: object) -> bool:
    model = getattr(printer_or_model, "model", printer_or_model)
    if not model:
        return False
    return str(model) not in PRINTERS_WITHOUT_CAMERA


def _normalize_source(value, default=CAMERA_SOURCE_PRINTER):
    fallback = default if default in {CAMERA_SOURCE_PRINTER, CAMERA_SOURCE_EXTERNAL} else CAMERA_SOURCE_PRINTER
    source = str(value or fallback).strip().lower()
    if source not in {CAMERA_SOURCE_PRINTER, CAMERA_SOURCE_EXTERNAL}:
        return fallback
    return source


def _normalize_refresh_sec(value):
    try:
        refresh_sec = int(value)
    except (TypeError, ValueError):
        refresh_sec = DEFAULT_EXTERNAL_REFRESH_SEC
    return max(1, min(refresh_sec, 30))


def normalize_external_camera_settings(data: object) -> dict[str, Any]:
    merged = cli.model.merge_dict_defaults(data, default_camera_settings()["external"])
    return {
        "name": str(merged.get("name") or "").strip(),
        "stream_url": str(merged.get("stream_url") or "").strip(),
        "snapshot_url": str(merged.get("snapshot_url") or "").strip(),
        "refresh_sec": _normalize_refresh_sec(merged.get("refresh_sec")),
    }


def _printer_from_config(cfg, printer_index):
    printers = getattr(cfg, "printers", None) or []
    if printer_index < 0 or printer_index >= len(printers):
        return None
    return printers[printer_index]


def resolve_camera_settings(
    cfg: cli.model.Config | None, printer_index: int = 0, source_override: str | None = None
) -> dict[str, Any]:
    printer = _printer_from_config(cfg, printer_index)
    printer_name = getattr(printer, "name", None)
    printer_sn = getattr(printer, "sn", None)
    printer_supported = printer_supports_camera(printer)

    root = cli.model.merge_dict_defaults(getattr(cfg, "camera", None), cli.model.default_camera_config())
    per_printer = root.get("per_printer")
    if not isinstance(per_printer, dict):
        per_printer = {}

    raw_entry = per_printer.get(printer_sn, {}) if printer_sn else {}
    entry = cli.model.merge_dict_defaults(raw_entry, default_camera_settings())
    configured_source = _normalize_source(entry.get("source"))
    source = configured_source
    if source_override is not None:
        source = _normalize_source(source_override, default=configured_source)
    external = normalize_external_camera_settings(entry.get("external"))
    external_configured = bool(external["stream_url"] or external["snapshot_url"])
    integration = normalize_integration_settings(entry.get("integration"))

    effective_source = None
    if source == CAMERA_SOURCE_PRINTER and printer_supported:
        effective_source = CAMERA_SOURCE_PRINTER
    elif (source == CAMERA_SOURCE_EXTERNAL and external_configured) or (
        source == CAMERA_SOURCE_PRINTER and not printer_supported and external_configured
    ):
        effective_source = CAMERA_SOURCE_EXTERNAL

    if effective_source == CAMERA_SOURCE_PRINTER:
        detail = "Using the printer camera."
    elif source == CAMERA_SOURCE_EXTERNAL and not external_configured:
        detail = "External camera is selected, but no stream or snapshot URL is configured yet."
    elif not printer_supported and not external_configured:
        detail = "This printer does not expose a built-in camera. Configure an external feed in Setup -> Camera."
    elif effective_source == CAMERA_SOURCE_EXTERNAL:
        detail = (
            "Using external camera live stream."
            if external["stream_url"]
            else "Using external camera snapshot preview."
        )
    else:
        detail = "No camera source is ready yet."

    return {
        "printer_index": printer_index,
        "printer_name": printer_name,
        "printer_sn": printer_sn,
        "source": source,
        "configured_source": configured_source,
        "effective_source": effective_source,
        "printer_supported": printer_supported,
        "feature_available": bool(printer_supported or external_configured),
        "detail": detail,
        "external": {
            **external,
            "configured": external_configured,
        },
        "integration": {**integration},
    }


def update_camera_settings(cfg: cli.model.Config, printer_index: int, payload: object) -> dict[str, Any]:
    if not isinstance(payload, dict):
        payload = {}

    printer = _printer_from_config(cfg, printer_index)
    if not printer:
        raise ValueError("No active printer is configured.")

    current = resolve_camera_settings(cfg, printer_index)
    source = _normalize_source(payload.get("source", current.get("source")))
    external_payload = payload.get("external")
    merged_external = normalize_external_camera_settings(
        cli.model.merge_dict_defaults(
            external_payload if isinstance(external_payload, dict) else {},
            current.get("external"),  # type: ignore[arg-type]  # resolve_camera_settings always sets it
        )
    )
    _validate_camera_url(merged_external.get("stream_url"), "stream_url")
    _validate_camera_url(merged_external.get("snapshot_url"), "snapshot_url")

    integration_payload = payload.get("integration")
    merged_integration = normalize_integration_settings(
        cli.model.merge_dict_defaults(
            integration_payload if isinstance(integration_payload, dict) else {},
            current.get("integration") or {},
        )
    )

    root = cli.model.merge_dict_defaults(getattr(cfg, "camera", None), cli.model.default_camera_config())
    per_printer = root.get("per_printer")
    if not isinstance(per_printer, dict):
        per_printer = {}
    per_printer[printer.sn] = {
        "source": source,
        "external": merged_external,
        "integration": merged_integration,
    }
    root["per_printer"] = per_printer
    cfg.camera = root
    return resolve_camera_settings(cfg, printer_index)


def runtime_camera_state(camera_settings: Mapping[str, Any]) -> dict[str, Any]:
    external = camera_settings.get("external") or {}
    stream_url = str(external.get("stream_url") or "")
    return {
        "source": camera_settings.get("source"),
        "effective_source": camera_settings.get("effective_source"),
        "printer_supported": bool(camera_settings.get("printer_supported")),
        "feature_available": bool(camera_settings.get("feature_available")),
        "detail": camera_settings.get("detail"),
        "external_name": external.get("name") or None,
        "external_configured": bool(external.get("configured")),
        "external_refresh_sec": external.get("refresh_sec") or DEFAULT_EXTERNAL_REFRESH_SEC,
        "external_stream_preview": bool(stream_url),
    }


def mjpeg_part(frame: bytes) -> bytes:
    """One JPEG as a part of a ``multipart/x-mixed-replace; boundary=frame`` stream."""
    return (
        b"--frame\r\n"
        b"Content-Type: image/jpeg\r\n"
        b"Cache-Control: no-store\r\n"
        b"Content-Length: " + str(len(frame)).encode("ascii") + b"\r\n\r\n" + frame + b"\r\n"
    )


def create_temp_snapshot_file() -> str:
    with tempfile.NamedTemporaryFile(delete=False, suffix=".jpg") as temp_file:
        return temp_file.name


def build_printer_video_url(
    host: str, port: int | str, *, for_timelapse: bool = False, printer_index: int | None = None
) -> str:
    """URL of the local /video stream for internal ffmpeg readers.

    It never carries the API key: callers authenticate with ``web.auth._internal_video_header()``
    in ffmpeg's ``-headers``, so the key cannot appear in a process's argv (SEC-08).
    """
    url = f"http://{host}:{port}/video"
    query = []
    if for_timelapse:
        query.append("for_timelapse=1")
    if printer_index is not None:
        query.append(f"printer_index={int(printer_index)}")
    if query:
        url = f"{url}?{'&'.join(query)}"
    return url


def _scale_filter(scale):
    if not scale:
        return None
    width, height = scale
    return (
        f"scale={int(width)}:{int(height)}:force_original_aspect_ratio=decrease,"
        f"pad={int(width)}:{int(height)}:(ow-iw)/2:(oh-ih)/2"
    )


def _run_ffmpeg_snapshot(
    ffmpeg_path, input_url, output_path, *, timeout, input_args=None, format_hint=None, scale=None
):
    attempts = []
    if format_hint:
        attempts.append(["-f", format_hint])
    attempts.append([])

    last_stderr = ""
    scale_filter = _scale_filter(scale)
    for hint_args in attempts:
        # A callable gives fresh arguments per ffmpeg process: the internal /video token in
        # them is single-use (T-02.9-02), so a retry cannot reuse the first attempt's.
        attempt_input_args = input_args() if callable(input_args) else input_args
        cmd = [ffmpeg_path, "-loglevel", "error", "-nostdin", "-y", "-protocol_whitelist", FFMPEG_NETWORK_PROTOCOLS]
        if attempt_input_args:
            cmd.extend(attempt_input_args)
        cmd.extend(hint_args)
        cmd.extend(["-i", input_url, "-frames:v", "1"])
        if scale_filter:
            cmd.extend(["-vf", scale_filter])
        cmd.append(output_path)
        result = subprocess.run(  # noqa: S603 -- argument list, no shell: the resolved ffmpeg binary
            cmd,
            capture_output=True,
            timeout=timeout,
        )
        if result.returncode == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 0:
            return
        last_stderr = result.stderr.decode("utf-8", errors="replace").strip()

    with contextlib.suppress(OSError):
        os.remove(output_path)
    raise CameraCaptureError(_scrub_url_credentials(last_stderr) or "Snapshot capture failed")


def _header_args(extra_headers):
    """ffmpeg ``-headers`` arguments; for a callable (a token factory), new ones per process."""
    if callable(extra_headers):
        return lambda: ["-headers", extra_headers()]
    return ["-headers", extra_headers] if extra_headers else None


def _external_input_url(camera_settings):
    external = (camera_settings or {}).get("external") or {}
    return external.get("snapshot_url") or external.get("stream_url") or ""


def external_stream_url(camera_settings: Mapping[str, Any] | None) -> str:
    external = (camera_settings or {}).get("external") or {}
    return str(external.get("stream_url") or "").strip()


def _rtsp_snapshot_input_arg_attempts():
    return [
        ["-rtsp_transport", "tcp", *RTSP_LOW_LATENCY_INPUT_ARGS],
        [*RTSP_LOW_LATENCY_INPUT_ARGS],
    ]


def _mjpeg_filter(scale):
    filters = []
    scale_filter = _scale_filter(scale)
    if scale_filter:
        filters.append(scale_filter)
    return ",".join(filters) if filters else None


def open_external_mjpeg_stream(
    ffmpeg_path: str, input_url: str | None, *, scale: tuple[int, int] | None = None
) -> subprocess.Popen[bytes]:
    input_url = str(input_url or "").strip()
    if not input_url:
        raise CameraCaptureError("External camera live preview requires a stream URL.")

    cmd = [
        ffmpeg_path,
        "-loglevel",
        "error",
        "-nostdin",
    ]
    _validate_camera_url(input_url, "stream_url")  # again, right before use
    cmd.extend(["-protocol_whitelist", FFMPEG_NETWORK_PROTOCOLS])
    if input_url.lower().startswith("rtsp://"):
        cmd.extend(["-rtsp_transport", "tcp", *RTSP_LOW_LATENCY_INPUT_ARGS])
    cmd.extend(["-i", input_url, "-an", "-sn", "-dn"])
    vf = _mjpeg_filter(scale)
    if vf:
        cmd.extend(["-vf", vf])
    cmd.extend(["-f", "image2pipe", "-vcodec", "mjpeg", "-q:v", "5", "pipe:1"])

    try:
        return subprocess.Popen(  # noqa: S603 -- argument list, no shell: the resolved ffmpeg binary
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
        )
    except OSError as exc:
        raise CameraCaptureError(f"External camera stream could not start ffmpeg: {exc}") from exc


def open_printer_mjpeg_stream(
    ffmpeg_path: str,
    video_url: str,
    *,
    fps: int = 5,
    scale: tuple[int, int] | None = None,
    quality: int = 5,
    extra_headers: str | None = None,
) -> subprocess.Popen[bytes]:
    """Open an MJPEG stream by transcoding the printer's raw H.264 /video endpoint."""
    cmd = [
        ffmpeg_path,
        "-loglevel",
        "error",
        "-nostdin",
        "-f",
        "h264",
    ]
    if extra_headers:
        cmd.extend(["-headers", extra_headers])
    cmd.extend(
        [
            "-i",
            video_url,
            "-an",
            "-sn",
            "-dn",
            "-r",
            str(fps),
        ]
    )
    vf = _mjpeg_filter(scale)
    if vf:
        cmd.extend(["-vf", vf])
    cmd.extend(["-f", "image2pipe", "-vcodec", "mjpeg", "-q:v", str(quality), "pipe:1"])
    try:
        return subprocess.Popen(  # noqa: S603 -- argument list, no shell: the resolved ffmpeg binary
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
        )
    except OSError as exc:
        raise CameraCaptureError(f"Printer MJPEG stream could not start ffmpeg: {exc}") from exc


def iter_mjpeg_frames(
    proc: subprocess.Popen[bytes],
    *,
    chunk_size: int = 8192,
    max_buffer: int = 4 * 1024 * 1024,
    stale_timeout: float = _MJPEG_STALE_READ_TIMEOUT_SEC,
) -> Iterator[bytes]:
    stdout = getattr(proc, "stdout", None)
    if stdout is None:
        return

    # bytes chunks, then an Exception and/or the _MJPEG_READ_DONE sentinel.
    chunks: queue.Queue[Any] = queue.Queue(maxsize=_MJPEG_READER_QUEUE_SIZE)
    threading.Thread(
        target=_pump_mjpeg_pipe, args=(proc, stdout, chunks, chunk_size), daemon=True, name="external-mjpeg-reader"
    ).start()

    buffer = bytearray()
    while True:
        try:
            read_timeout = max(0.001, float(stale_timeout))
        except (TypeError, ValueError):
            read_timeout = _MJPEG_STALE_READ_TIMEOUT_SEC
        try:
            chunk = chunks.get(timeout=read_timeout)
        except queue.Empty:
            break
        if chunk is _MJPEG_READ_DONE or isinstance(chunk, Exception) or not chunk:
            break
        buffer.extend(chunk)
        yield from _take_jpeg_frames(buffer, max_buffer)


def _pump_mjpeg_pipe(proc: Any, stdout: Any, chunks: "queue.Queue[Any]", chunk_size: int) -> None:
    """iter_mjpeg_frames' reader thread: ffmpeg's stdout into ``chunks``. Gives up on a full
    queue once ffmpeg has exited; always ends with the _MJPEG_READ_DONE sentinel."""
    try:
        while True:
            chunk = stdout.read(chunk_size)
            while True:
                try:
                    chunks.put(chunk, timeout=0.5)
                    break
                except queue.Full:
                    if getattr(proc, "poll", lambda: None)() is not None:
                        return
            if not chunk:
                break
    except Exception as exc:
        with contextlib.suppress(queue.Full):
            chunks.put(exc, timeout=0.5)
    finally:
        with contextlib.suppress(queue.Full):
            chunks.put(_MJPEG_READ_DONE, timeout=0.5)


def _take_jpeg_frames(buffer: bytearray, max_buffer: int) -> Iterator[bytes]:
    """Remove and yield the complete JPEG frames at the front of ``buffer``, keeping it within
    ``max_buffer`` while it holds no complete frame."""
    while True:
        start = buffer.find(b"\xff\xd8")
        if start < 0:
            if len(buffer) > max_buffer:
                del buffer[:-2]
            return
        end = buffer.find(b"\xff\xd9", start + 2)
        if end < 0:
            if start > 0:
                del buffer[:start]
            if len(buffer) > max_buffer:
                # A start marker with no end marker within max_buffer: drop
                # the partial frame instead of buffering without bound.
                buffer.clear()
            return
        frame = bytes(buffer[start : end + 2])
        del buffer[: end + 2]
        yield frame


def stop_external_mjpeg_stream(proc: subprocess.Popen[bytes] | None) -> None:
    if not proc:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                # Reap the killed process so it does not linger as a zombie.
                proc.wait(timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        pass
    finally:
        stdout = getattr(proc, "stdout", None)
        if stdout is not None:
            with contextlib.suppress(OSError, ValueError):
                stdout.close()


# Shared MJPEG streams (T-05.4-02): one ffmpeg transcode per camera stream configuration, fanned
# out to every viewer, instead of one H.264 -> MJPEG transcode per HTTP client (Home Assistant,
# Frigate and a browser each used to start their own on a Pi 3B).
_MJPEG_SHARE_GRACE_SEC = 5.0  # keep ffmpeg this long after the last viewer, for reconnects


class _SharedMjpegStream:
    """One ffmpeg process; every subscriber sees its newest frame (slow ones skip frames)."""

    def __init__(self, registry, key, proc, *, frame_timeout):
        self.key = key
        self.proc = proc
        self._registry = registry
        self._frame_timeout = frame_timeout
        self._cond = threading.Condition()
        self._frame = None
        self._seq = 0
        self._done = False
        self._closing = False
        self.subscribers = 0
        self.generation = 0  # bumped on every subscribe and last-viewer release (registry lock)
        threading.Thread(target=self._pump, daemon=True, name="shared-mjpeg").start()

    @property
    def done(self):
        return self._done

    def _pump(self):
        try:
            for frame in iter_mjpeg_frames(self.proc):
                with self._cond:
                    if self._done:
                        break
                    self._frame = frame
                    self._seq += 1
                    self._cond.notify_all()
        finally:
            self.close()

    def close(self):
        with self._cond:
            if self._closing:
                return
            self._closing = True
        # Reap ffmpeg before any viewer can see the end: a response that finished because the
        # stream ended must not leave the process running behind it.
        self._registry._forget(self)
        stop_external_mjpeg_stream(self.proc)
        with self._cond:
            self._done = True
            self._cond.notify_all()

    def frames(self):
        last = 0
        while True:
            with self._cond:
                ready = self._cond.wait_for(
                    lambda seen=last: self._seq != seen or self._done, timeout=self._frame_timeout
                )
                if not ready or self._seq == last:
                    return  # no frame within the timeout, or the stream ended
                frame, last = self._frame, self._seq
            yield frame


class MjpegSubscription:
    """A viewer's handle: iterate frames(); release() (idempotent) when the response closes."""

    def __init__(self, registry: "MjpegShareRegistry", stream: _SharedMjpegStream) -> None:
        self._registry = registry
        self._stream = stream
        self._released = False
        self._lock = threading.Lock()

    def frames(self) -> Iterator[bytes]:
        try:
            yield from self._stream.frames()
        finally:
            self.release()

    def release(self) -> None:
        with self._lock:
            if self._released:
                return
            self._released = True
        self._registry._release(self._stream)


class MjpegShareRegistry:
    def __init__(
        self, *, grace: float = _MJPEG_SHARE_GRACE_SEC, frame_timeout: float = _MJPEG_STALE_READ_TIMEOUT_SEC
    ) -> None:
        self._lock = threading.Lock()
        self._streams: dict[Hashable, _SharedMjpegStream] = {}
        self._grace = grace
        self._frame_timeout = frame_timeout

    def acquire(self, key: Hashable, opener: Callable[[], subprocess.Popen[bytes]]) -> MjpegSubscription:
        """Subscribe to the stream for `key`, starting it with opener() (which returns an ffmpeg
        Popen and may raise CameraCaptureError) if none is running."""
        with self._lock:
            stream = self._streams.get(key)
            if stream is None or stream.done:
                stream = _SharedMjpegStream(self, key, opener(), frame_timeout=self._frame_timeout)
                self._streams[key] = stream
            stream.subscribers += 1
            stream.generation += 1  # any pending grace timer is now stale
        return MjpegSubscription(self, stream)

    def _release(self, stream):
        with self._lock:
            stream.subscribers -= 1
            if stream.subscribers > 0:
                return
            stream.generation += 1
            generation = stream.generation
        timer = threading.Timer(self._grace, self._stop_if_idle, args=(stream, generation))
        timer.daemon = True
        timer.start()

    def _stop_if_idle(self, stream, generation):
        # Decide and retire in one step: once the stream leaves the registry, a viewer arriving
        # now starts a fresh ffmpeg instead of attaching to this one while it is stopped. A timer
        # from an earlier departure finds a newer generation and leaves the stream alone.
        with self._lock:
            if stream.subscribers > 0 or stream.generation != generation:
                return
            if self._streams.get(stream.key) is stream:
                del self._streams[stream.key]
        stream.close()

    def _forget(self, stream):
        with self._lock:
            if self._streams.get(stream.key) is stream:
                del self._streams[stream.key]

    def active_streams(self) -> int:
        with self._lock:
            return len(self._streams)


shared_mjpeg_streams = MjpegShareRegistry()


def capture_camera_snapshot_to_file(
    camera_settings: Mapping[str, Any], ffmpeg_path: str, output_path: str, **kwargs: Any
) -> None:
    """Capture one JPEG from the selected camera into ``output_path``.

    On any failure ``output_path`` is removed before the error propagates, so a
    caller's pre-created temp file never leaks on a timeout or capture error.
    """
    try:
        _capture_camera_snapshot_to_file(camera_settings, ffmpeg_path, output_path, **kwargs)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(output_path)
        raise


def _capture_camera_snapshot_to_file(
    camera_settings,
    ffmpeg_path,
    output_path,
    *,
    host,
    port,
    timeout=30,
    for_timelapse=False,
    scale=None,
    extra_headers=None,  # str, or a callable giving a fresh header per ffmpeg run
):
    effective_source = (camera_settings or {}).get("effective_source")
    if effective_source == CAMERA_SOURCE_PRINTER:
        input_url = build_printer_video_url(
            host,
            port,
            for_timelapse=for_timelapse,
            printer_index=(camera_settings or {}).get("printer_index"),
        )
        _run_ffmpeg_snapshot(
            ffmpeg_path,
            input_url,
            output_path,
            timeout=timeout,
            input_args=_header_args(extra_headers),
            format_hint="h264",
            scale=scale,
        )
        return

    if effective_source == CAMERA_SOURCE_EXTERNAL:
        input_url = _external_input_url(camera_settings)
        if not input_url:
            raise CameraCaptureError("External camera is selected, but no stream or snapshot URL is configured.")
        try:
            _validate_camera_url(input_url, "snapshot_url")  # saved settings may predate the check
        except ValueError as exc:
            raise CameraCaptureError(str(exc)) from exc
        rtsp_url = input_url.lower().startswith("rtsp://")
        attempt_input_args = _rtsp_snapshot_input_arg_attempts() if rtsp_url else [[]]
        last_error = None
        for input_args in attempt_input_args:
            try:
                _run_ffmpeg_snapshot(
                    ffmpeg_path,
                    input_url,
                    output_path,
                    timeout=timeout,
                    input_args=input_args,
                    scale=scale,
                )
                return
            except CameraCaptureError as exc:
                last_error = exc
        raise last_error or CameraCaptureError("Snapshot capture failed")

    source = (camera_settings or {}).get("source")
    if source == CAMERA_SOURCE_EXTERNAL:
        raise CameraCaptureError("External camera is selected, but no stream or snapshot URL is configured.")
    raise CameraCaptureError("No camera source is available for this printer.")
