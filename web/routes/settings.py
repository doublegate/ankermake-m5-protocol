"""Settings routes (blueprint `settings`): notifications (Apprise) and the test message, camera,
timelapse, MQTT and Home Assistant, filament service and its advanced command file, and the
Windows launcher. Secrets are masked on the way out and only replaced when the client sends a
new value.
"""

import re

from flask import Blueprint, Response, request
from flask.typing import ResponseReturnValue

import cli.model
import web.camera
import web.timelapse_settings
from cli.model import default_apprise_config, default_notifications_config, merge_dict_defaults
from libflagship.notifications import AppriseClient
from web import filament_swap, runtime, util

bp = Blueprint("settings", __name__)


# An absolute Windows path (drive letter or UNC) with none of cmd.exe's special characters:
# the value is expanded inside a .bat file, so &, |, <, >, ^, (, ), !, %, " or a control
# character would let it run commands (SEC-07).
_WINDOWS_INSTALL_DIR_RE = re.compile(r'^(?:[A-Za-z]:\\|\\\\[^\\/:*?"<>|&^()!%\x00-\x1f]+\\)[^"&|<>^()!%\x00-\x1f]*$')


def _build_windows_launcher_bat(install_dir):
    install_dir = str(install_dir or "").strip()
    if not install_dir:
        raise ValueError("Install directory is required.")
    if not _WINDOWS_INSTALL_DIR_RE.fullmatch(install_dir):
        raise ValueError(
            "Install directory must be an absolute Windows path (for example C:\\ankerctl) "
            'without any of these characters: " & | < > ^ ( ) ! %'
        )

    lines = [
        "@echo off",
        "setlocal",
        f'set "ANKERCTL_DIR={install_dir}"',
        'cd /d "%ANKERCTL_DIR%" || (',
        "    echo Could not open the Ankerctl folder:",
        '    echo "%ANKERCTL_DIR%"',
        "    pause",
        "    exit /b 1",
        ")",
        "echo Starting ankerctl web server...",
        "where py >nul 2>&1",
        "if %errorlevel%==0 (",
        "    py .\\ankerctl.py webserver run",
        ") else (",
        "    python .\\ankerctl.py webserver run",
        ")",
        "echo.",
        "echo ankerctl exited.",
        "pause",
    ]
    return "\r\n".join(lines) + "\r\n"


def _deep_update(base, updates):
    if not isinstance(base, dict):
        base = {}
    if not isinstance(updates, dict):
        return base
    for key, value in updates.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            base[key] = _deep_update(base.get(key), value)
        else:
            base[key] = value
    return base


def _resolve_notifications(cfg):
    return merge_dict_defaults(getattr(cfg, "notifications", None), default_notifications_config())


def _resolve_apprise(cfg):
    notifications = _resolve_notifications(cfg)
    apprise = merge_dict_defaults(notifications.get("apprise"), default_apprise_config())
    progress = apprise.get("progress")
    if isinstance(progress, dict):
        progress.pop("max_value", None)
    return apprise


# Write-only secrets in settings responses (SEC-14): GET returns this placeholder and a *_set
# flag; a POST carrying the placeholder back keeps the stored value.
_SECRET_MASK = "********"  # noqa: S105 -- the placeholder shown instead of a secret


_HA_SECRET_FIELDS = ("mqtt_password", "ha_token")


_APPRISE_SECRET_FIELDS = ("key",)


def _mask_secrets(data, fields):
    out = dict(data or {})
    for field in fields:
        out[f"{field}_set"] = bool(out.get(field))
        if out.get(field):
            out[field] = _SECRET_MASK
    return out


def _drop_masked_secrets(payload, fields):
    return {k: v for k, v in payload.items() if not (k in fields and v == _SECRET_MASK)}


# Where each secret is sent. Keeping a secret (posting the mask) while changing its destination
# would let a key holder send the stored secret to a host of their choice (T-02.9-01).
_SECRET_DESTINATIONS = {
    "key": ("server_url",),
    "mqtt_password": ("mqtt_host", "mqtt_port"),
    "ha_token": ("ha_base_url",),
}


def _masked_secret_redirect(payload, current, fields):
    """An error response when ``payload`` keeps a stored secret but changes where it goes.

    A secret is kept when it is posted as the mask or left out; only a new value may travel
    to a new destination. With no stored secret there is nothing to protect.
    """
    for field in fields:
        if field in payload and payload[field] != _SECRET_MASK:
            continue  # a new secret (or an explicit empty one) goes with the new destination
        if not current.get(field):
            continue
        for destination in _SECRET_DESTINATIONS.get(field, ()):
            new = str(payload.get(destination, "")).strip()
            if destination in payload and new != str(current.get(destination, "")).strip():
                return {
                    "error": f"Changing {destination} needs the {field} entered again (the stored one is not "
                    f"sent to a new destination)"
                }, 400
    return None


@bp.get("/api/notifications/settings")
def app_api_notifications_settings() -> ResponseReturnValue:
    config = runtime.app.config["config"]
    with config.open() as cfg:
        if not cfg:
            return {"error": "No printers configured"}, 400
        apprise_config = _resolve_apprise(cfg)

    return {"apprise": _mask_secrets(apprise_config, _APPRISE_SECRET_FIELDS)}


@bp.post("/api/notifications/settings")
def app_api_notifications_settings_update() -> ResponseReturnValue:
    config = runtime.app.config["config"]
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return {"error": "Invalid JSON payload"}, 400

    apprise_payload = payload.get("apprise") if "apprise" in payload else payload
    if not isinstance(apprise_payload, dict):
        return {"error": "Invalid apprise payload"}, 400
    raw_apprise_payload = apprise_payload
    apprise_payload = _drop_masked_secrets(apprise_payload, _APPRISE_SECRET_FIELDS)

    with config.modify() as cfg:
        if not cfg:
            return {"error": "No printers configured"}, 400
        notifications = _resolve_notifications(cfg)
        apprise_config = _resolve_apprise(cfg)
        refused = _masked_secret_redirect(raw_apprise_payload, apprise_config, _APPRISE_SECRET_FIELDS)
        if refused:
            return refused
        apprise_config = _deep_update(apprise_config, apprise_payload)
        apprise_config = merge_dict_defaults(apprise_config, default_apprise_config())
        notifications["apprise"] = apprise_config
        cfg.notifications = notifications

    return {"status": "ok", "apprise": _mask_secrets(apprise_config, _APPRISE_SECRET_FIELDS)}


@bp.post("/api/notifications/test")
def app_api_notifications_test() -> ResponseReturnValue:
    config = runtime.app.config["config"]
    payload = request.get_json(silent=True)
    apprise_payload = None
    if isinstance(payload, dict):
        apprise_payload = payload.get("apprise") if "apprise" in payload else payload
        if apprise_payload is not None and not isinstance(apprise_payload, dict):
            return {"error": "Invalid apprise payload"}, 400
    raw_apprise_payload = apprise_payload
    if isinstance(apprise_payload, dict):
        apprise_payload = _drop_masked_secrets(apprise_payload, _APPRISE_SECRET_FIELDS)

    with config.open() as cfg:
        if not cfg:
            return {"error": "No printers configured"}, 400
        apprise_config = _resolve_apprise(cfg)
    if isinstance(raw_apprise_payload, dict):
        refused = _masked_secret_redirect(raw_apprise_payload, apprise_config, _APPRISE_SECRET_FIELDS)
        if refused:
            return refused

    if apprise_payload is not None:
        apprise_config = _deep_update(apprise_config, apprise_payload)
        apprise_config = merge_dict_defaults(apprise_config, default_apprise_config())

    # Use explicit settings for snapshot generation test
    from web.notifications import AppriseNotifier

    notifier = AppriseNotifier(config, settings=apprise_config)
    attachments, cleanup = notifier.build_attachments()

    try:
        client = AppriseClient(apprise_config)
        # Manually send via _post to bypass event checks for testing
        ok, message = client._post(
            "Ankerctl Test", "Test notification sent from ankerctl settings page.", attachments=attachments
        )
    finally:
        notifier.cleanup_attachments(cleanup)
    if ok:
        return {"status": "ok", "message": message}
    return {"error": message}, 400


def _add_camera_source_urls(integration, camera_config, base, suffix):
    """Per-source stream URLs when the printer camera and an external one both exist.

    resolve_camera_settings() keeps the flag at external.configured; the old check read a
    top-level "external_configured" key that never exists, so these URLs were never offered
    (BUG-21). Returns True when it added them.
    """
    external = camera_config.get("external") or {}
    if not (camera_config.get("printer_supported") and external.get("configured")):
        return False
    integration["printer_stream_url"] = f"{base}/api/camera/stream{suffix}&source=printer"
    integration["external_stream_url"] = f"{base}/api/camera/stream{suffix}&source=external"
    return True


def _enrich_camera_integration(camera_config, printer_index):
    integration = dict(camera_config.get("integration") or {})
    ffmpeg_path = runtime._ffmpeg_path()
    integration["ffmpeg_available"] = bool(ffmpeg_path)
    api_key = runtime.app.config.get("api_key")
    integration["api_key_required"] = bool(api_key)
    base = request.host_url.rstrip("/")
    pi = int(printer_index)
    suffix = f"?printer_index={pi}"
    if api_key:
        # A placeholder, never the key: these URLs are shown for copying into Home Assistant
        # or Frigate, and a settings response must not hand out the master key (SEC-08).
        suffix += "&apikey=YOUR_API_KEY"
    integration["stream_url"] = f"{base}/api/camera/stream{suffix}"
    integration["snapshot_url"] = f"{base}/api/snapshot{suffix}"
    if not _add_camera_source_urls(integration, camera_config, base, suffix):
        integration["printer_stream_url"] = None
        integration["external_stream_url"] = None
    return {**camera_config, "integration": integration}


@bp.get("/api/settings/camera")
def app_api_settings_camera() -> ResponseReturnValue:
    config = runtime.app.config["config"]
    printer_index = runtime._requested_printer_index()
    with config.open() as cfg:
        if not cfg:
            return {"error": "No printers configured"}, 400
        camera_config = runtime._resolve_camera_settings(cfg, printer_index=printer_index)
    return {"camera": _enrich_camera_integration(camera_config, printer_index)}


@bp.post("/api/settings/camera")
def app_api_settings_camera_update() -> ResponseReturnValue:
    config = runtime.app.config["config"]
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return {"error": "Invalid JSON payload"}, 400

    camera_payload = payload.get("camera") if "camera" in payload else payload
    if not isinstance(camera_payload, dict):
        return {"error": "Invalid camera payload"}, 400

    printer_index = runtime._requested_printer_index()
    with config.modify() as cfg:
        if not cfg:
            return {"error": "No printers configured"}, 400
        try:
            camera_config = web.camera.update_camera_settings(cfg, printer_index, camera_payload)
        except ValueError as exc:
            return {"error": str(exc)}, 400

    return {"status": "ok", "camera": _enrich_camera_integration(camera_config, printer_index)}


@bp.post("/api/settings/launcher-bat")
def app_api_settings_launcher_bat() -> ResponseReturnValue:
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return {"error": "Invalid JSON payload"}, 400

    install_dir = payload.get("install_dir")
    try:
        script = _build_windows_launcher_bat(install_dir)
    except ValueError as exc:
        return {"error": str(exc)}, 400

    return Response(
        script,
        mimetype="text/plain",
        headers={
            "Content-Disposition": 'attachment; filename="ankerctl-launcher.bat"',
        },
    )


@bp.get("/api/settings/timelapse")
def app_api_settings_timelapse() -> ResponseReturnValue:
    config = runtime.app.config["config"]
    printer_index = runtime._requested_printer_index()
    with config.open() as cfg:
        if not cfg:
            return {"error": "No printers configured"}, 400
        timelapse_config = web.timelapse_settings.resolve_timelapse_settings(
            cfg,
            printer_index=printer_index,
        )
    return {"timelapse": timelapse_config}


@bp.post("/api/settings/timelapse")
def app_api_settings_timelapse_update() -> ResponseReturnValue:
    config = runtime.app.config["config"]
    printer_index = runtime._requested_printer_index()
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return {"error": "Invalid JSON payload"}, 400

    tl_payload = payload.get("timelapse") if "timelapse" in payload else payload
    if not isinstance(tl_payload, dict):
        return {"error": "Invalid timelapse payload"}, 400

    with config.modify() as cfg:
        if not cfg:
            return {"error": "No printers configured"}, 400
        try:
            new_config = web.timelapse_settings.update_timelapse_settings(
                cfg,
                printer_index,
                tl_payload,
                config_root=getattr(config, "config_root", None),
            )
        except ValueError as exc:
            return {"error": str(exc)}, 400

    # Reload all printer-local timelapse helpers.
    for _, mqtt in runtime.iter_mqtt_services():
        if mqtt and mqtt.timelapse:
            mqtt.timelapse.reload_config(config)

    return {"status": "ok", "timelapse": new_config}


@bp.get("/api/settings/mqtt")
def app_api_settings_mqtt() -> ResponseReturnValue:
    config = runtime.app.config["config"]
    with config.open() as cfg:
        if not cfg:
            return {"error": "No printers configured"}, 400
        ha_config = cli.model.merge_dict_defaults(
            getattr(cfg, "home_assistant", {}), cli.model.default_home_assistant_config()
        )
    return {"home_assistant": _mask_secrets(ha_config, _HA_SECRET_FIELDS)}


@bp.post("/api/settings/mqtt")
def app_api_settings_mqtt_update() -> ResponseReturnValue:
    config = runtime.app.config["config"]
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return {"error": "Invalid JSON payload"}, 400

    ha_payload = payload.get("home_assistant") if "home_assistant" in payload else payload
    if not isinstance(ha_payload, dict):
        return {"error": "Invalid home_assistant payload"}, 400
    raw_ha_payload = ha_payload
    ha_payload = _drop_masked_secrets(ha_payload, _HA_SECRET_FIELDS)

    if "mqtt_port" in ha_payload:
        try:
            mqtt_port = int(ha_payload["mqtt_port"])
        except (TypeError, ValueError):
            return {"error": "mqtt_port must be an integer"}, 400
        if not (1 <= mqtt_port <= 65535):
            return {"error": "mqtt_port must be between 1 and 65535"}, 400
        ha_payload["mqtt_port"] = mqtt_port

    with config.modify() as cfg:
        if not cfg:
            return {"error": "No printers configured"}, 400

        current = cli.model.merge_dict_defaults(
            getattr(cfg, "home_assistant", {}), cli.model.default_home_assistant_config()
        )
        refused = _masked_secret_redirect(raw_ha_payload, current, _HA_SECRET_FIELDS)
        if refused:
            return refused
        new_config = _deep_update(current, ha_payload)
        cfg.home_assistant = new_config

    # Reload all printer-local Home Assistant bridges.
    for _, mqtt in runtime.iter_mqtt_services():
        if mqtt and mqtt.ha:
            mqtt.ha.reload_config(config)

    return {"status": "ok", "home_assistant": _mask_secrets(new_config, _HA_SECRET_FIELDS)}


@bp.get("/api/settings/filament-service")
def app_api_settings_filament_service() -> ResponseReturnValue:
    config = runtime.app.config["config"]
    printer_index = runtime._requested_printer_index()
    with config.open() as cfg:
        if not cfg:
            return {"error": "No printers configured"}, 400
        filament_config = filament_swap._normalize_filament_service_settings(
            filament_swap._resolve_filament_service_settings(cfg), printer_index=printer_index, cfg=cfg
        )
        filament_config["all_metal_hotend"] = filament_swap._hotend_all_metal_enabled(cfg, printer_index)
        filament_config["nozzle_max_temp"] = filament_swap._hotend_nozzle_max_c(cfg, printer_index=printer_index)
    return {"filament_service": filament_config}


@bp.post("/api/settings/filament-service")
def app_api_settings_filament_service_update() -> ResponseReturnValue:
    config = runtime.app.config["config"]
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return {"error": "Invalid JSON payload"}, 400

    fs_payload = payload.get("filament_service") if "filament_service" in payload else payload
    if not isinstance(fs_payload, dict):
        return {"error": "Invalid filament_service payload"}, 400

    printer_index = runtime._requested_printer_index()
    all_metal_hotend = None
    if "all_metal_hotend" in fs_payload:
        all_metal_hotend = filament_swap._filament_service_bool(fs_payload.pop("all_metal_hotend"))
    if "allow_legacy_swap" in fs_payload:
        fs_payload["allow_legacy_swap"] = filament_swap._filament_service_bool(fs_payload["allow_legacy_swap"])
    if "manual_swap_preheat_temp_c" in fs_payload:
        try:
            fs_payload["manual_swap_preheat_temp_c"] = int(fs_payload["manual_swap_preheat_temp_c"])
        except (TypeError, ValueError):
            return {"error": "manual_swap_preheat_temp_c must be an integer"}, 400
    for key in ("quick_move_length_mm", "swap_prime_length_mm", "swap_unload_length_mm", "swap_load_length_mm"):
        if key in fs_payload:
            try:
                fs_payload[key] = filament_swap._filament_service_length({key: fs_payload[key]}, key)
            except ValueError as exc:
                return {"error": str(exc)}, 400
    if "swap_home_pause_s" in fs_payload:
        try:
            fs_payload["swap_home_pause_s"] = filament_swap._filament_service_seconds(fs_payload, "swap_home_pause_s")
        except ValueError as exc:
            return {"error": str(exc)}, 400

    with config.modify() as cfg:
        if not cfg:
            return {"error": "No printers configured"}, 400

        current = filament_swap._resolve_filament_service_settings(cfg)
        new_config = _deep_update(current, fs_payload)
        if all_metal_hotend is not None:
            printer_sn = filament_swap._printer_sn(cfg, printer_index)
            if not printer_sn:
                return {"error": "No printer at requested printer_index"}, 400
            per_printer = new_config.get("per_printer")
            if not isinstance(per_printer, dict):
                per_printer = {}
            entry = per_printer.get(printer_sn)
            entry = dict(entry) if isinstance(entry, dict) else {}
            entry["all_metal_hotend"] = all_metal_hotend
            per_printer[printer_sn] = entry
            new_config["per_printer"] = per_printer
        # Assign before normalizing so the manual-swap clamp sees an
        # all_metal_hotend value changed in this same request.
        cfg.filament_service = new_config
        new_config = filament_swap._normalize_filament_service_settings(
            new_config, printer_index=printer_index, cfg=cfg
        )
        cfg.filament_service = new_config
        response_all_metal = filament_swap._hotend_all_metal_enabled(cfg, printer_index)
        response_nozzle_max = filament_swap._hotend_nozzle_max_c(cfg, printer_index=printer_index)

    result = dict(new_config)
    result["all_metal_hotend"] = response_all_metal
    result["nozzle_max_temp"] = response_nozzle_max
    return {"status": "ok", "filament_service": result}


@bp.get("/api/settings/filament-service/advanced")
def app_api_settings_filament_service_advanced() -> ResponseReturnValue:
    config_data, path, created = filament_swap._ensure_filament_swap_advanced_config()
    return {
        "status": "ok",
        "path": str(path) if path else None,
        "created": created,
        "config": config_data,
    }


@bp.post("/api/settings/filament-service/advanced/open")
def app_api_settings_filament_service_advanced_open() -> ResponseReturnValue:
    # Launching a desktop program on the server is only meaningful for someone sitting at it:
    # refuse proxied or remote requests (SEC-11). They can edit the returned config instead.
    if request.remote_addr not in ("127.0.0.1", "::1") or request.headers.get("X-Forwarded-For"):
        return {
            "error": "Opening files on the server is only available from the server itself; "
            "edit filament_swap_commands.json in the ankerctl config directory."
        }, 403
    config_data, path, created = filament_swap._ensure_filament_swap_advanced_config()
    if path is None:
        return {"error": "No local config path is available for advanced filament swap commands"}, 500

    try:
        opened = filament_swap._open_file_with_default_app(path)
    except OSError as exc:
        return util._internal_error(exc, "Could not open the advanced filament swap command config")

    if not opened:
        return {"error": f"No system file opener found. Edit this file manually: {path}"}, 500

    return {
        "status": "ok",
        "path": str(path),
        "created": created,
        "config": config_data,
    }
