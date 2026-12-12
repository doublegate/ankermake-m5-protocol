"""Service lifecycle of the web app: register (and stop) the per-printer MQTT, PPPP and video
services and the file transfer service from the current config, and reopen the history and
filament databases. Called when the server starts, on a config reload and on a printer switch.
"""

import logging
import os
from typing import Any

import web.service.filetransfer
import web.service.mqtt
import web.service.pppp
import web.service.video
from web import runtime

log = logging.getLogger("web")


def _reinit_databases():
    """Re-open the databases a backup restore may have replaced; return failure descriptions.

    Runs schema creation and migrations once per database file; further stores on the same
    file (several printers share history.db) only reconnect. The service list is snapshotted
    under the service manager's lock. Failures are logged and returned, never swallowed.
    """
    from contextlib import nullcontext

    lock = getattr(runtime.app.svc, "_lock", None)
    with lock if lock is not None else nullcontext():
        services = list(getattr(runtime.app.svc, "svcs", {}).values())
    stores = [getattr(runtime.app, "filaments", None)] + [getattr(svc, "_history", None) for svc in services]
    migrated = set()
    failures = []
    for store in stores:
        if store is None or not hasattr(store, "reinit_schema"):
            continue
        path = os.fspath(getattr(store, "_db_path", None) or getattr(store, "db_path", "") or "")
        key = os.path.realpath(path) if path and path != ":memory:" else id(store)
        first = key not in migrated
        migrated.add(key)
        try:
            store.reinit_schema(migrate=first)
        except Exception as err:
            name = os.path.basename(path) or type(store).__name__
            log.error("Re-initialising %s (%s) failed: %s", type(store).__name__, name, err)
            failures.append(f"{name}: {type(err).__name__}: {err}")
    return failures


def register_services(app: Any) -> None:
    config = app.config.get("config")
    if not config:
        return

    with config.open() as cfg:
        if not cfg:
            return
        supported_indexes, camera_supported_indexes = _supported_printer_indexes(cfg)

    wanted_mqtt_services = {runtime.mqtt_service_name(index) for index in supported_indexes}
    wanted_video_services = {runtime.video_service_name(index) for index in camera_supported_indexes}
    wanted_pppp_services = {runtime.pppp_service_name(index) for index in camera_supported_indexes}
    for name, svc in list(runtime.iter_mqtt_services()):
        if name not in wanted_mqtt_services:
            # Active WebSocket handlers holding a reference would lose their MQTT connection.
            _retire_service(app, name, svc, "MQTT")

    for prefix, legacy_name, wanted_names, label in (
        (runtime.VIDEO_SERVICE_PREFIX, runtime.LEGACY_VIDEO_SERVICE_NAME, wanted_video_services, "video"),
        (runtime.PPPP_SERVICE_PREFIX, runtime.LEGACY_PPPP_SERVICE_NAME, wanted_pppp_services, "PPPP"),
    ):
        for name, svc in list(getattr(app.svc, "svcs", {}).items()):
            if (name.startswith(prefix) or name == legacy_name) and name not in wanted_names:
                _retire_service(app, name, svc, label)

    if supported_indexes:
        _register_printer_services(app, supported_indexes, camera_supported_indexes)


def _supported_printer_indexes(cfg: Any) -> tuple[list[int], list[int]]:
    """(printers ankerctl serves, those of them with a camera), by index."""
    supported_indexes = []
    camera_supported_indexes = []
    for index, printer in enumerate(getattr(cfg, "printers", [])):
        if printer.model in runtime.UNSUPPORTED_PRINTERS:
            continue
        supported_indexes.append(index)
        if printer.model not in runtime.PRINTERS_WITHOUT_CAMERA:
            camera_supported_indexes.append(index)
    return supported_indexes, camera_supported_indexes


def _retire_service(app: Any, name: str, svc: Any, label: str) -> None:
    """Stop and unregister a service no printer needs any more, unless something still holds
    a reference to it: then it is left for the next reload."""
    if app.svc.refs.get(name, 0) > 0:
        log.warning(
            f"Skipping stop of {label} service {name!r}: "
            f"{app.svc.refs[name]} active reference(s); will retry on next reload"
        )
        return
    svc.stop()
    try:
        svc.await_stopped()
    except Exception as exc:
        log.debug(f"Service {name} stop wait failed: {exc}")
    app.svc.unregister(name)


def _register_printer_services(app: Any, supported_indexes: list[int], camera_supported_indexes: list[int]) -> None:
    if "filetransfer" not in app.svc:
        app.svc.register("filetransfer", web.service.filetransfer.FileTransferService())

    for printer_index in camera_supported_indexes:
        pppp_name = runtime.pppp_service_name(printer_index)
        if pppp_name not in app.svc:
            app.svc.register(pppp_name, web.service.pppp.PPPPService(printer_index=printer_index))

        video_name = runtime.video_service_name(printer_index)
        if video_name not in app.svc:
            app.svc.register(video_name, web.service.video.VideoQueue(printer_index=printer_index))

    for printer_index in supported_indexes:
        name = runtime.mqtt_service_name(printer_index)
        if name in app.svc:
            continue
        svc = web.service.mqtt.MqttQueue(printer_index=printer_index)
        app.svc.register(name, svc)
        svc.start()
