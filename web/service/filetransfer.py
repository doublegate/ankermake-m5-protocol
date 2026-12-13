import logging
import time
import uuid
from typing import TYPE_CHECKING, Any

import cli.pppp
import cli.util
from cli.util import extract_filament_info, extract_layer_count, patch_gcode_time
from libflagship.notifications.events import EVENT_GCODE_UPLOADED
from libflagship.pppp import FileTransfer
from libflagship.ppppapi import FileUploadInfo, PPPPError
from web import runtime

from ..lib.service import Service
from ..notifications import AppriseNotifier, format_bytes
from .history import ArchiveQuotaError
from .pppp import reserve_session

if TYPE_CHECKING:
    from werkzeug.datastructures import FileStorage

log = logging.getLogger(__name__)

# How long to wait for the PPPP thread before closing its socket anyway.
_PPPP_STOP_TIMEOUT = 5.0


def _close_pppp_api(api):
    """Stop the PPPP thread (bounded) and release its UDP socket."""
    try:
        if not api.stop(timeout=_PPPP_STOP_TIMEOUT):
            log.warning("PPPP upload thread did not stop in time; closing its socket")
    finally:
        sock = getattr(api, "sock", None)
        if sock is not None:
            try:
                sock.close()
            except OSError as exc:
                log.debug(f"PPPP socket close failed: {exc}")


class FileTransferService(Service):
    REPLY_TIMEOUT = 10.0
    # Generous window for the initial connect, since it now retries (see
    # cli.pppp.pppp_open) instead of failing on the printer's first
    # rejection — the printer can need a few seconds to free its PPPP
    # session slot after reserve_session() stops the shared video session.
    # Field data showed a genuinely active video stream can hold the
    # printer's session slot for well over 25s; uploads are not
    # latency-sensitive, so a slow success beats a hard failure.
    CONNECT_TIMEOUT = 60.0
    PROGRESS_INTERVAL = 0.25

    def worker_init(self) -> None:
        self._notifier = AppriseNotifier(runtime.app.config["config"])
        self._notifiers: dict[int, AppriseNotifier] = {}

    def _notifier_for(self, printer_index):
        """Notifier using the given printer's notification settings."""
        if printer_index is None:
            return self._notifier
        notifiers = self.__dict__.setdefault("_notifiers", {})
        notifier = notifiers.get(printer_index)
        if notifier is None:
            notifier = AppriseNotifier(runtime.app.config["config"], printer_index=printer_index)
            notifiers[printer_index] = notifier
        return notifier

    def worker_run(self, timeout: float) -> None:
        self.idle(timeout=timeout)

    def _notify_upload(self, payload):
        try:
            self.notify(payload)
        except Exception as e:
            log.warning(f"Upload progress notify failed: {e}")

    def send_file(
        self,
        fd: "FileStorage",
        user_name: str,
        rate_limit_mbps: int | None = None,
        start_print: bool = True,
        printer_index: int | None = None,
    ) -> dict[str, Any] | None:
        # Werkzeug spools large uploads to a temporary file.  Read it once, straight into a
        # buffer of the final size with the ;TIME: marker already spliced in, instead of
        # holding the raw upload and a patched copy at the same time (send_bytes' own
        # patch_gcode_time then finds the marker and returns the buffer unchanged).
        stream = getattr(fd, "stream", None)
        if stream is not None and all(hasattr(stream, name) for name in ("seek", "read", "readline")):
            raw = cli.util.read_upload(stream)
        else:
            raw = fd.read()
        return self.send_bytes(
            raw,
            fd.filename,
            user_name,
            rate_limit_mbps=rate_limit_mbps,
            start_print=start_print,
            printer_index=printer_index,
        )

    def send_bytes(
        self,
        raw: bytes | bytearray,
        filename: str | None,
        user_name: str,
        rate_limit_mbps: int | None = None,
        start_print: bool = True,
        printer_index: int | None = None,
        archive_info: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Send ``raw`` to the printer (and start it with ``start_print``).

        Every upload is archived first (T-09.3-03), printed or not, and kept as a file of the
        OctoPrint-compatible API once the transfer succeeded. Returns the archive's
        ``archive_relpath``/``archive_size`` (the given ``archive_info`` for a reprint), or None
        when archiving failed; the transfer goes ahead either way.
        """
        layer_count = extract_layer_count(raw)
        filament_info = extract_filament_info(raw)
        data = patch_gcode_time(raw)
        start_print_flag = bool(start_print)
        if layer_count is not None or filament_info:
            _store_gcode_metadata(layer_count, filament_info, printer_index)
        user_id = _upload_user_id()
        file_uuid = uuid.uuid4().hex.upper()
        fui = FileUploadInfo.from_data(data, filename, user_name=user_name, user_id=user_id, machine_id=file_uuid)  # type: ignore[arg-type]  # the upload route refuses a missing file name (T-07.6-05)
        log.info(f"Going to upload {fui.size} bytes as {fui.name!r}")
        upload_name = fui.name
        new_archive = archive_info is None
        if new_archive:
            archive_info = _archive_upload(upload_name, data, printer_index, start_print_flag)
        # A print of a file already archived: protected from now on; unmarked again if the start
        # request never reaches the printer.
        marked = bool(not new_archive and start_print_flag and archive_info)
        if marked:
            _mark_print_requested(printer_index, upload_name, archive_info, True)
        start_sent = False
        self._notify_upload({"status": "start", "name": upload_name, "size": fui.size, "start_print": start_print_flag})
        if rate_limit_mbps:
            log.info(f"Using upload rate limit: {rate_limit_mbps} Mbps")
        pppp_dump = runtime.app.config.get("pppp_dump")
        last_emit = 0.0

        def progress_cb(sent, total):
            nonlocal last_emit
            now = time.monotonic()
            if sent < total and now - last_emit < self.PROGRESS_INTERVAL:
                return
            last_emit = now
            self._notify_upload(
                {
                    "status": "progress",
                    "name": upload_name,
                    "size": total,
                    "sent": sent,
                    "start_print": start_print_flag,
                }
            )

        effective_printer_index = (
            printer_index if printer_index is not None else runtime.app.config.get("printer_index", 0)
        )
        with reserve_session(effective_printer_index):
            try:
                api = cli.pppp.pppp_open(
                    runtime.app.config["config"],
                    effective_printer_index,
                    timeout=self.CONNECT_TIMEOUT,
                    dumpfile=pppp_dump,
                )
            except Exception as e:
                self._notify_upload(
                    {"status": "error", "name": upload_name, "error": str(e), "start_print": start_print_flag}
                )
                if marked:
                    _mark_print_requested(printer_index, upload_name, archive_info, False)
                raise ConnectionError(f"No pppp connection to printer: {e}") from e
            try:
                cli.pppp.pppp_send_file(
                    api,
                    fui,
                    data,
                    rate_limit_mbps=rate_limit_mbps,
                    progress_cb=progress_cb,
                    show_progress=False,
                )
                if start_print:
                    log.info("File upload complete. Requesting print start of job.")
                    start_sent = True
                    api.aabb_request(b"", frametype=FileTransfer.END, timeout=15.0)
                    _mark_print_pending(printer_index, upload_name, archive_info)
                else:
                    log.info("File upload complete (upload-only)")
            except Exception as e:
                log.error(f"Could not send print job: {e}")
                if marked and not start_sent:
                    _mark_print_requested(printer_index, upload_name, archive_info, False)
                self._notify_upload(
                    {"status": "error", "name": upload_name, "error": str(e), "start_print": start_print_flag}
                )
                # ConnectionError and anything unexpected propagate as they are; a protocol or
                # socket failure becomes the ConnectionError the upload route answers with 503.
                if isinstance(e, (PPPPError, OSError, EOFError, TimeoutError)) and not isinstance(e, ConnectionError):
                    raise ConnectionError(f"PPPP transfer failed: {e}") from e
                raise
            else:
                if new_archive and archive_info:
                    _record_upload(printer_index, upload_name, archive_info, start_print_flag)
                if start_print:
                    log.info("Successfully sent print job")
                else:
                    log.info("Successfully uploaded file")
                self._notify_upload(
                    {
                        "status": "done",
                        "name": upload_name,
                        "size": fui.size,
                        "sent": fui.size,
                        "start_print": start_print_flag,
                    }
                )
            finally:
                _close_pppp_api(api)
        # Outside reserve_session(): the Apprise POST can take seconds and
        # must not keep video and timelapse off the printer meanwhile.
        self._notify_apprise_upload(upload_name, fui.size, start_print, printer_index=effective_printer_index)
        return archive_info

    def _notify_apprise_upload(self, filename, size_bytes, start_print, printer_index=None):
        payload = {
            "filename": filename,
            "size": format_bytes(size_bytes),
            "size_bytes": size_bytes,
            "start_print": bool(start_print),
        }
        self._notifier_for(printer_index).send(EVENT_GCODE_UPLOADED, payload=payload)


def _store_gcode_metadata(layer_count: int | None, filament_info: dict[str, Any], printer_index: int | None) -> None:
    """Hand the G-code header's layer count and filament to the printer's MQTT service."""
    try:
        with runtime.borrow_mqtt(printer_index) as mqtt:
            if layer_count is not None:
                mqtt.set_gcode_layer_count(layer_count)  # type: ignore[union-attr]  # a None service raises AttributeError, caught below
            if filament_info:
                mqtt.set_gcode_filament_info(**filament_info)  # type: ignore[union-attr]  # a None service raises AttributeError, caught below
        if layer_count is not None:
            log.info(f"GCode layer count from header: {layer_count}")
        if filament_info:
            log.info(
                "GCode filament metadata: vendor=%r type=%r",
                filament_info.get("vendor"),
                filament_info.get("type"),
            )
    except Exception as e:
        log.warning(f"Could not store GCode metadata in mqttqueue: {e}")


def _upload_user_id() -> str:
    """The account's user ID for the upload header, or "-" without one."""
    try:
        with runtime.app.config["config"].open() as cfg:
            if cfg and cfg.account and cfg.account.user_id:
                return cfg.account.user_id
    except Exception as exc:
        log.debug(f"Upload: could not read the account from the config, sending no user ID: {exc}")
    return "-"


def _archive_upload(
    upload_name: str, data: bytes | bytearray, printer_index: int | None, start_print: bool = True
) -> dict[str, Any] | None:
    """Archive an uploaded G-code (printed or not) in the print archive, best effort.

    A file the archive quota cannot hold is refused before anything is sent when it is only
    stored (ArchiveQuotaError, the upload route answers 507); a print still goes out, unarchived.
    """
    try:
        with runtime.borrow_mqtt(printer_index) as mqtt:
            history = getattr(mqtt, "history", None)
            if history and hasattr(history, "archive_upload"):
                return history.archive_upload(upload_name, data, print_requested=start_print)
    except ArchiveQuotaError as e:
        if not start_print:
            raise
        log.warning(f"Printing without archiving the upload: {e}")
    except Exception as e:
        log.warning(f"Could not archive uploaded GCode locally: {e}")
    return None


def _record_upload(
    printer_index: int | None, upload_name: str, archive_info: dict[str, Any], start_print: bool
) -> None:
    """List a sent upload among the archive's files (OctoPrint's ``local`` storage), best effort."""
    try:
        with runtime.borrow_mqtt(printer_index) as mqtt:
            history = getattr(mqtt, "history", None)
            if history and hasattr(history, "record_upload"):
                history.record_upload(upload_name, print_requested=start_print, **archive_info)
    except Exception as e:
        log.warning(f"Could not list the uploaded GCode among the archived files: {e}")


def _mark_print_requested(
    printer_index: int | None, upload_name: str, archive_info: dict[str, Any] | None, requested: bool
) -> None:
    """Protect an archived file that is printed again until its start is reported (``requested``),
    or drop that protection when the start request never reached the printer; best effort."""
    relpath = (archive_info or {}).get("archive_relpath")
    if not relpath or archive_info is None:
        return
    try:
        with runtime.borrow_mqtt(printer_index) as mqtt:
            history = getattr(mqtt, "history", None)
            if requested and history and hasattr(history, "mark_print_requested"):
                history.mark_print_requested(relpath, upload_name, archive_info.get("archive_size"))
            elif not requested and history and hasattr(history, "clear_print_requested"):
                history.clear_print_requested(relpath)
    except Exception as e:
        log.warning(f"Could not protect the archived GCode being printed: {e}")


def _mark_print_pending(printer_index: int | None, upload_name: str, archive_info: dict[str, Any] | None) -> None:
    try:
        with runtime.borrow_mqtt(printer_index) as mqtt:
            try:
                mqtt.mark_pending_print_start(upload_name, archive_info=archive_info)  # type: ignore[union-attr]  # a None service raises AttributeError, caught below
            except TypeError:
                mqtt.mark_pending_print_start(upload_name)  # type: ignore[union-attr]  # a None service raises AttributeError, caught below
    except Exception as e:
        log.warning(f"Could not mark pending print start in mqttqueue: {e}")
