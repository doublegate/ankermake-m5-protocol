"""Page, setup and configuration routes (blueprint `config`): the web UI page `/`, health and
version, printer list, LAN search and printer switch, ankerctl config upload, slicer import,
login, manual setup, encrypted export and import, the upload rate, and the server reload.
Also the template context processors for the reload URL and the ankerctl version.
"""

import contextlib
import ipaddress
import json
import logging
import os
import secrets
import threading
import time
from types import SimpleNamespace

from flask import Blueprint, Response, jsonify, render_template, request, session, url_for
from flask.typing import ResponseReturnValue

import cli.backup
import cli.config
import cli.countrycodes
import cli.model
import cli.pppp
import cli.util
import cli.version
import web.config
import web.platform
import web.service.video
import web.util
from cli.model import UPLOAD_RATE_MBPS_CHOICES
from libflagship import ROOT_DIR
from web import auth, filament_swap, lifecycle, runtime

log = logging.getLogger("web")
bp = Blueprint("config", __name__)


# Static: serialised once instead of on every page load (T-05.2-02).
_COUNTRY_CODES_JSON = json.dumps(cli.countrycodes.country_codes)


class _RootConfig(SimpleNamespace):
    """What the home page shows from the configuration; the defaults are the no-config page."""

    anker_config = "No printers found, please load your login config..."
    config_existing_email = ""
    cloud_account = None
    account_user_id_missing = False
    printer = None
    upload_rate_mbps = None
    upload_rate_config = None
    upload_rate_source = None
    country = ""


def _root_config(cfg, active_printer_index):
    """The home page's view of ``cfg`` (T-07.6-02: moved out of app_root)."""
    if not cfg:
        return _RootConfig(printers=[], active_printer_index=active_printer_index)
    page = _RootConfig()
    page.anker_config = str(web.config.config_show(cfg))
    page.config_existing_email = cfg.account.email if cfg.account else ""
    page.cloud_account = cli.model.has_cloud_account(cfg)
    page.account_user_id_missing = not (cfg.account and cfg.account.user_id)
    printers = getattr(cfg, "printers", []) or []
    if printers and not (0 <= active_printer_index < len(printers)):
        active_printer_index = 0
    page.active_printer_index = active_printer_index
    page.printer = printers[active_printer_index] if printers else None
    if not printers:
        page.anker_config = (
            "No printers are configured for this account. Import from eufyMake Studio or log in again from Setup."
        )
    page.upload_rate_mbps, page.upload_rate_source = cli.util.resolve_upload_rate_mbps_with_source(cfg)
    page.upload_rate_config = getattr(cfg, "upload_rate_mbps", None)
    page.country = cfg.account.country if cfg.account else ""
    page.printers = [
        {
            "index": i,
            "name": p.name,
            "sn": p.sn,
            "model": p.model,
            "supported": p.model not in runtime.UNSUPPORTED_PRINTERS,
        }
        for i, p in enumerate(printers)
    ]
    return page


@bp.get("/")
def app_root() -> ResponseReturnValue:
    """
    Renders the html template for the root route, which is the homepage of the Flask app
    """
    # With an API key configured, an unauthenticated browser gets a locked page: the full
    # template embeds the account email, printer serials, LAN IPs, MACs, P2P identifiers and
    # the install path (SEC-05), and its API calls would be refused anyway.
    api_key = runtime.app.config.get("api_key")
    header_key = request.headers.get("X-Api-Key")
    header_ok = bool(api_key and header_key and secrets.compare_digest(header_key, api_key))
    if api_key and not header_ok and not auth._session_is_authenticated():
        return render_template("locked.html")
    config = runtime.app.config["config"]
    with config.open() as cfg:
        page = _root_config(cfg, runtime._service_printer_index(runtime.app.config.get("printer_index", 0)))
        active_printer_index = page.active_printer_index
        printer = page.printer

        active_camera = (
            runtime._resolve_camera_settings(cfg, printer_index=active_printer_index)
            if cfg
            else runtime._resolve_camera_settings(None)
        )
        printer_video_supported = bool(runtime.app.config.get("video_supported", False) and printer is not None)
        show_camera_ffmpeg_warning = bool(
            printer_video_supported or (active_camera.get("external") or {}).get("configured")
        )

        request_host, request_port = auth._split_request_host(request.host)
        nozzle_max_temp = (
            filament_swap._hotend_nozzle_max_c(cfg, printer_index=active_printer_index)
            if cfg
            else cli.model.HOTEND_STANDARD_NOZZLE_MAX_C
        )

        return render_template(
            "index.html",
            request_host=request_host,
            request_port=request_port,
            nozzle_max_temp=nozzle_max_temp,
            configure=bool(runtime.app.config["login"] and printer is not None),
            login_file_path=web.platform.login_path(web.platform.current_platform()),
            anker_config=page.anker_config,
            config_existing_email=page.config_existing_email,
            cloud_account=page.cloud_account,
            account_user_id_missing=page.account_user_id_missing,
            country_codes=_COUNTRY_CODES_JSON,
            current_country=page.country,
            video_supported=printer_video_supported,
            printer_video_supported=printer_video_supported,
            camera_features_available=bool(active_camera.get("feature_available")),
            active_camera=active_camera,
            show_camera_ffmpeg_warning=show_camera_ffmpeg_warning,
            ffmpeg_available=runtime._ffmpeg_available(),
            upload_rate_mbps=page.upload_rate_mbps,
            upload_rate_config=page.upload_rate_config,
            upload_rate_source=page.upload_rate_source,
            upload_rate_env=os.getenv("UPLOAD_RATE_MBPS"),
            upload_rate_choices=UPLOAD_RATE_MBPS_CHOICES,
            printer=printer,
            video_profiles=web.service.video.VIDEO_PROFILES,
            video_profile_default=web.service.video.VIDEO_PROFILE_DEFAULT_ID,
            printers=page.printers,
            active_printer_index=active_printer_index,
            printer_index_locked=runtime.app.config.get("printer_index_locked", False),
            unsupported_device=runtime.app.config.get("unsupported_device", False),
            ankerctl_root=os.path.realpath(ROOT_DIR),
        )


@bp.get("/api/health")
def app_api_health() -> ResponseReturnValue:
    """Lightweight liveness probe — always returns 200 OK (no auth required)."""
    return {"status": "ok"}


@bp.get("/api/printers")
def app_api_printers() -> ResponseReturnValue:
    """Return list of configured printers and the currently active index."""
    config = runtime.app.config["config"]
    with config.open() as cfg:
        printers = []
        if cfg:
            for i, p in enumerate(cfg.printers):
                printers.append(
                    {
                        "index": i,
                        "name": p.name,
                        "sn": p.sn,
                        "model": p.model,
                        "ip_addr": p.ip_addr,
                        "supported": p.model not in runtime.UNSUPPORTED_PRINTERS,
                    }
                )
        return jsonify(
            {
                "printers": printers,
                "active_index": runtime.app.config["printer_index"],
                "locked": runtime.app.config.get("printer_index_locked", False),
            }
        )


@bp.post("/api/printers/lan-search")
def app_api_printers_lan_search() -> ResponseReturnValue:
    """Broadcast LAN search, persist matching printer IPs, and report findings."""
    config = runtime.app.config["config"]
    with config.open() as cfg:
        if not cfg or not getattr(cfg, "printers", None):
            return jsonify({"error": "No printers configured"}), 400
        active_index = runtime.app.config.get("printer_index", 0)
        active_printer = cfg.printers[active_index] if active_index < len(cfg.printers) else None

    discovered = cli.pppp.lan_search(config, timeout=1.0, dumpfile=runtime.app.config.get("pppp_dump"))
    if not discovered:
        return jsonify(
            {
                "error": "No printers responded within timeout. Are you connected to the same network as the printer?",
            }
        ), 404

    active_result = None
    if active_printer:
        for result in discovered:
            if result["duid"] == active_printer.p2p_duid:
                active_result = result
                break

    return jsonify(
        {
            "status": "ok",
            "discovered": discovered,
            "saved_count": sum(1 for item in discovered if item["persisted"]),
            "active_printer": {
                "name": getattr(active_printer, "name", None),
                "duid": getattr(active_printer, "p2p_duid", None),
                "ip_addr": active_result["ip_addr"] if active_result else getattr(active_printer, "ip_addr", ""),
                "updated": bool(active_result),
            },
        }
    )


def _parse_printer_ipv4(value: object) -> str | None:
    """Return a unicast IPv4 address in dotted-quad form, or None.

    The PPPP sockets are AF_INET, so hostnames (no lookup here) and IPv6 are refused, as are
    addresses no printer can have: unspecified, limited broadcast, multicast and loopback.
    """
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        addr = ipaddress.IPv4Address(value.strip())
    except ValueError:
        return None
    if addr.is_unspecified or addr.is_multicast or addr.is_loopback or addr == ipaddress.IPv4Address("255.255.255.255"):
        return None
    return str(addr)


@bp.post("/api/printers/ip")
def app_api_printers_set_ip() -> ResponseReturnValue:
    """Save the active printer's IPv4 address by hand (when the LAN search cannot reach it)."""
    payload = request.get_json(silent=True)
    ip_addr = _parse_printer_ipv4(payload.get("ip_addr") if isinstance(payload, dict) else None)
    if ip_addr is None:
        return jsonify({"error": "Enter the printer's IPv4 address, for example 192.168.1.50"}), 400

    config = runtime.app.config["config"]
    with config.open() as cfg:
        if not cfg or not getattr(cfg, "printers", None):
            return jsonify({"error": "No printers configured"}), 400
        active_index = runtime.app.config.get("printer_index", 0)
        if not 0 <= active_index < len(cfg.printers):
            return jsonify({"error": "No active printer"}), 400
        active_printer = cfg.printers[active_index]
        name, duid = active_printer.name, active_printer.p2p_duid

    if not cli.pppp.persist_printer_ip(config, duid, ip_addr, printer_index=active_index):
        return jsonify({"error": "Could not save the printer IP"}), 500

    return jsonify(
        {
            "status": "ok",
            "active_printer": {"name": name, "duid": duid, "ip_addr": ip_addr, "updated": True},
        }
    )


@bp.post("/api/printers/active")
def app_api_set_active_printer() -> ResponseReturnValue:
    """Switch the active printer. Blocked when PRINTER_INDEX env var is set."""
    if runtime.app.config.get("printer_index_locked"):
        return jsonify({"error": "Printer selection locked by PRINTER_INDEX environment variable"}), 403

    payload = request.get_json(silent=True) or {}
    new_index = payload.get("index")
    if not isinstance(new_index, int):
        return jsonify({"error": "Missing or invalid 'index' parameter"}), 400

    config = runtime.app.config["config"]
    # Serializes concurrent switch requests so register()/unregister() (unlocked
    # in ServiceManager) and the config read-modify-write can't interleave.
    with runtime.app.printer_switch_lock:
        with config.open() as cfg:
            if not cfg or new_index < 0 or new_index >= len(cfg.printers):
                return jsonify({"error": f"Printer index {new_index} out of range"}), 400

            # Block switching to an unsupported device (e.g. eufyMake E1 UV printer)
            if cfg.printers[new_index].model in runtime.UNSUPPORTED_PRINTERS:
                return jsonify({"error": f"Device {cfg.printers[new_index].model} is not supported by ankerctl"}), 403

            printer = cfg.printers[new_index]
            video_supported = printer.model not in runtime.PRINTERS_WITHOUT_CAMERA
            unsupported = printer.model in runtime.UNSUPPORTED_PRINTERS

        old_index = runtime.app.config["printer_index"]
        if new_index == old_index:
            return jsonify({"status": "ok", "message": "Already active"})

        # Update in-memory state
        runtime.app.config["printer_index"] = new_index
        runtime.app.config["video_supported"] = video_supported
        runtime.app.config["unsupported_device"] = unsupported

        # Persist selection to config file
        with config.modify() as cfg:
            cfg.active_printer_index = new_index

        rich_service_manager = (
            hasattr(runtime.app.svc, "svcs")
            and hasattr(runtime.app.svc, "register")
            and hasattr(runtime.app.svc, "unregister")
        )
        if rich_service_manager:
            # Per-printer video/PPPP services stay attached to their own printer so
            # background timelapses can continue even when the UI switches printers.
            lifecycle.register_services(runtime.app)
        else:
            restart_all = getattr(runtime.app.svc, "restart_all", None)
            if restart_all is not None:
                restart_all(await_ready=False)

    log.info(f"Switched active printer: index {old_index} -> {new_index} ({printer.name})")
    return jsonify({"status": "ok", "printer": {"index": new_index, "name": printer.name, "sn": printer.sn}})


def _queue_post_reload_flash(message: str, category: str = "info"):
    session["post_reload_flash"] = {"message": message, "category": category}


def _config_import_status_message(action: str, source: str):
    prefix = f"Configuration {action}"
    if source:
        prefix += f" from {source}"

    try:
        with runtime.app.config["config"].open() as cfg:
            account = getattr(cfg, "account", None) if cfg else None
            printers = list(getattr(cfg, "printers", []) or []) if cfg else []
    except Exception as exc:
        log.debug(f"Could not read the imported config for the status message: {exc}")
        return prefix + "."

    details = []
    email = getattr(account, "email", "") if account else ""
    if email:
        details.append(f"for {email}")

    if printers:
        printer_count = len(printers)
        label = "printer" if printer_count == 1 else "printers"
        details.append(f"with {printer_count} {label}")

    if details:
        return prefix + " " + " ".join(details) + "."
    return prefix + "."


def _mint_session_for_browser():
    """Sign the browser in after a setup action, but never for API-key clients (SEC-10).

    A request that carried the key itself (X-Api-Key header or ?apikey=) authorises that
    request only; only a browser session (or an install without any key) gets a session.
    """
    if request.headers.get("X-Api-Key") or request.args.get("apikey"):
        return
    auth._mark_session_authenticated()


@bp.post("/api/ankerctl/config/upload")
def app_api_ankerctl_config_upload() -> ResponseReturnValue:
    """
    Handles the uploading of configuration file to Flask server

    Returns:
        A HTML redirect response
    """
    # Check the declared size before touching request.files: Werkzeug would otherwise parse a
    # body of up to MAX_CONTENT_LENGTH into a temporary file first (SEC-06).
    limit = web.config.MAX_LOGIN_FILE_BYTES + 64 * 1024  # file plus multipart framing
    if request.content_length is None or request.content_length > limit:
        return {
            "error": f"Login file is too large (must be under {web.config.MAX_LOGIN_FILE_BYTES // (1024 * 1024)}MB)"
        }, 413
    if "login_file" not in request.files:
        return web.util.flash_redirect(url_for("config.app_root"), "No file found", "danger")
    file = request.files["login_file"]

    try:
        web.config.config_import(file, runtime.app.config["config"])
        _mint_session_for_browser()
        _queue_post_reload_flash(_config_import_status_message("imported", "selected login file"), "success")
        return web.util.flash_redirect(_reload_url())
    except web.config.ConfigImportError as err:
        log.exception(f"Config import failed: {err}")
        return web.util.flash_redirect(url_for("config.app_root"), f"Config import failed: {err}", "danger")
    except Exception as err:
        log.exception(f"Config import failed: {err}")
        return web.util.flash_redirect(
            url_for("config.app_root"), "An unexpected error occurred. Check server logs for details.", "danger"
        )


@bp.post("/api/ankerctl/config/import-slicer")
def app_api_ankerctl_config_import_slicer() -> ResponseReturnValue:
    """
    Auto-detect and import the active slicer login cache from the local machine.
    """
    login_path = web.platform.autodetect_login_path()
    if not login_path:
        return web.util.flash_redirect(
            url_for("config.app_root"),
            "Could not auto-detect the slicer cache. Make sure eufyMake Studio is open and signed in, then try again.",
            "danger",
        )

    try:
        with open(login_path, "rb") as fh:
            web.config.config_import(SimpleNamespace(stream=fh), runtime.app.config["config"])
        _mint_session_for_browser()
        _queue_post_reload_flash(_config_import_status_message("imported", "open eufyMake Studio"), "success")
        return web.util.flash_redirect(_reload_url())
    except web.config.ConfigImportError as err:
        log.exception(f"Slicer cache import failed: {err}")
        return web.util.flash_redirect(
            url_for("config.app_root"),
            f"Slicer cache import failed: {err}",
            "danger",
        )
    except Exception as err:
        log.exception(f"Slicer cache import failed: {err}")
        return web.util.flash_redirect(
            url_for("config.app_root"),
            "An unexpected error occurred while importing from the slicer cache. Check server logs for details.",
            "danger",
        )


@bp.post("/api/ankerctl/config/login")
def app_api_ankerctl_config_login() -> ResponseReturnValue:
    form_data = request.form.to_dict()

    for key in ["login_email", "login_password", "login_country"]:
        if key not in form_data:
            return jsonify({"error": f"Error: Missing form entry '{key}'"})

    login_email = (form_data.get("login_email") or "").strip()
    login_country = (form_data.get("login_country") or "").strip().upper()

    if not cli.countrycodes.code_to_country(login_country):
        return jsonify({"error": f"Error: Invalid country code '{login_country}'"})

    try:
        web.config.config_login(
            login_email,
            form_data["login_password"],
            login_country,
            form_data.get("login_captcha_id", ""),
            form_data.get("login_captcha_text", ""),
            runtime.app.config["config"],
        )
        _mint_session_for_browser()
        _queue_post_reload_flash(_config_import_status_message("fetched", "AnkerMake server"), "success")
        return jsonify({"redirect": _reload_url()})
    except web.config.ConfigImportError as err:
        if err.captcha:
            return jsonify({"captcha_id": err.captcha["id"], "captcha_url": err.captcha["img"]})
        err_message = str(err)
        log.exception(f"Config login failed: {err_message}")
        return jsonify({"error": f"Login failed: {err_message}"})
    except Exception as err:
        log.exception(f"Config login failed: {err}")
        return jsonify({"error": "An unexpected error occurred while logging in. Check server logs for details."})


# One backup export, restore or manual save at a time: scrypt costs 32 MiB, an upload up to
# 64 MB, and two concurrent saves would race on default.json. Busy requests get 429 before
# their body is parsed.
_backup_crypto_lock = threading.Lock()


_BACKUP_BUSY = ({"error": "Another backup export, restore or manual setup is running; try again shortly"}, 429)


_SMALL_FORM_MAX_BYTES = 64 * 1024


def _clamp_request_limit(limit):
    """Lower the per-request body limit to ``limit``; never raise it above MAX_CONTENT_LENGTH.

    The operator's UPLOAD_MAX_MB (MAX_CONTENT_LENGTH) may already be lower. Returns the limit
    now in force; Werkzeug enforces it while reading, also for chunked bodies.
    """
    current = request.max_content_length
    effective = limit if current is None else min(current, limit)
    request.max_content_length = effective
    return effective


def _small_form_too_large():
    """413 for a form body above 64 KiB or without Content-Length, before Werkzeug reads it.

    A chunked body has no Content-Length, so it is refused outright; the per-request limit is
    also set so Werkzeug stops reading at 64 KiB whatever the header claims.
    """
    limit = _clamp_request_limit(_SMALL_FORM_MAX_BYTES)
    length = request.content_length
    if length is None or length > limit:
        return {"error": "Request body too large or without Content-Length"}, 413
    return None


@bp.post("/api/ankerctl/config/export")
def app_api_ankerctl_config_export() -> ResponseReturnValue:
    """Download an encrypted backup of the config, print history and filament profiles.

    The archive carries the printer keys the AnkerMake cloud issued, so the web export always
    encrypts, and it is refused while no API key protects the web UI (anyone on the network
    could otherwise download the keys). The passphrase is never logged or echoed.
    """
    if not runtime.app.config.get("api_key"):
        return {
            "error": "Set an API key first (ankerctl config set-password): the backup contains the printer keys"
        }, 403
    too_large = _small_form_too_large()
    if too_large:
        return too_large
    if not _backup_crypto_lock.acquire(blocking=False):
        return _BACKUP_BUSY
    try:
        passphrase = request.form.get("passphrase", "")
        data = cli.backup.export_bytes(runtime.app.config["config"].config_root, passphrase=passphrase)
    except cli.backup.BackupError as err:
        return {"error": str(err)}, 400
    finally:
        _backup_crypto_lock.release()
    log.info("Configuration backup exported (%d bytes, encrypted)", len(data))
    stamp = time.strftime("%Y%m%d-%H%M%S")
    resp = Response(data, mimetype="application/octet-stream")
    resp.headers["Content-Disposition"] = f'attachment; filename="ankerctl-backup-{stamp}.ankerctl"'
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.post("/api/ankerctl/config/import")
def app_api_ankerctl_config_import() -> ResponseReturnValue:
    """Restore a backup made by export (web or CLI), with no cloud call.

    Answers 409 with ``confirm_required`` when a configuration exists and the form did not
    set ``confirm_overwrite``; the replaced state is kept under ``backups/`` in the config
    directory. Success returns the one-time service reload URL.
    """
    too_large = {"error": f"Backup file is too large (max {cli.backup.MAX_ARCHIVE_BYTES // (1024 * 1024)} MB)"}, 413
    # Check the declared size before touching request.files (SEC-06).
    limit = _clamp_request_limit(cli.backup.MAX_ARCHIVE_BYTES + 64 * 1024)
    if request.content_length is None or request.content_length > limit:
        return too_large
    if not _backup_crypto_lock.acquire(blocking=False):
        return _BACKUP_BUSY
    try:
        upload = request.files.get("backup_file")
        if upload is None:
            return {"error": "No backup file selected"}, 400
        blob = upload.stream.read(cli.backup.MAX_ARCHIVE_BYTES + 1)
        if len(blob) > cli.backup.MAX_ARCHIVE_BYTES:
            return too_large
        passphrase = request.form.get("passphrase") or None
        confirmed = request.form.get("confirm_overwrite") in ("1", "on", "true", "yes")
        store = getattr(runtime.app, "appkeys", None)
        # The key store is held from before the files are replaced until it is reloaded, so an
        # OctoPrint client's request in between cannot write the old keys back.
        with store.held() if store is not None else contextlib.nullcontext():
            summary = cli.backup.restore(runtime.app.config["config"], blob, passphrase=passphrase, overwrite=confirmed)
            # The running store must see the restored keys now: a key revoked in the backup stops
            # working at once, and the restored ones (under the restored secret) work.
            if store is not None and any(name in summary["files"] for name in cli.backup.SECRET_FILE_MEMBERS):
                store.reload(runtime.app.config["config"].config_root / cli.backup.APP_KEYS_SECRET_MEMBER)
        log.info("Configuration restored from backup (%d printer(s))", summary["printers"])
        # Open connections must see the restored schema now, not only after a reload (which a
        # cookie-less API client never follows). Still under the lock, so another import or a
        # manual save cannot rewrite the files while they are re-opened.
        failures = lifecycle._reinit_databases()
    except cli.backup.ConfirmationRequired as err:
        return {"error": str(err), "confirm_required": True}, 409
    except cli.backup.BackupError as err:
        return {"error": str(err)}, 400
    finally:
        _backup_crypto_lock.release()
    _mint_session_for_browser()
    result = {"redirect": _reload_url(), "app_keys_notice": summary.get("app_keys_notice")}
    if failures:
        result["warning"] = (
            "Restored, but re-opening a database failed (" + "; ".join(failures) + "). Restart ankerctl."
        )
        _queue_post_reload_flash(result["warning"], "warning")
    elif result["app_keys_notice"]:
        _queue_post_reload_flash(
            f"Configuration restored from backup with {summary['printers']} printer(s). " + result["app_keys_notice"],
            "warning",
        )
    else:
        _queue_post_reload_flash(
            f"Configuration restored from backup with {summary['printers']} printer(s).", "success"
        )
    return result


@bp.post("/api/ankerctl/config/manual")
def app_api_ankerctl_config_manual() -> ResponseReturnValue:
    """Save a configuration entered by hand ("Offline / manual"), with no cloud call.

    Same validation as ``ankerctl config manual``. A field error answers 400 with the field's
    name; the submitted value is never echoed. Replacing a config needs ``confirm_overwrite``
    (409 ``confirm_required`` otherwise) and keeps the old state under ``backups/``.
    """
    too_large = _small_form_too_large()
    if too_large:
        return too_large
    if not _backup_crypto_lock.acquire(blocking=False):
        return _BACKUP_BUSY
    try:
        form = request.form
        try:
            cfg = cli.config.build_manual_config(
                **{
                    field: form.get(f"manual_{field}", "")
                    for field in (
                        "sn",
                        "mqtt_key",
                        "p2p_duid",
                        "p2p_key",
                        "ip_addr",
                        "user_id",
                        "email",
                        "region",
                        "name",
                        "model",
                    )
                }
            )
        except cli.config.ManualConfigError as err:
            return {"error": f"Invalid {err}", "field": err.field}, 400
        confirmed = form.get("confirm_overwrite") in ("1", "on", "true", "yes")
        cli.config.save_manual_config(runtime.app.config["config"], cfg, overwrite=confirmed)
    except cli.backup.ConfirmationRequired as err:
        return {"error": str(err), "confirm_required": True}, 409
    except cli.backup.BackupError as err:
        return {"error": str(err)}, 400
    finally:
        _backup_crypto_lock.release()
    log.info("Manual configuration saved (no cloud account)")
    _mint_session_for_browser()
    _queue_post_reload_flash("Manual configuration saved. Cloud-only features are unavailable.", "success")
    return {"redirect": _reload_url()}


def _reload_url():
    """URL of the service reload with a one-time token bound to this session (SEC-12).

    The reload is a GET (ankerctl redirects there after a config import), so it must not be
    triggerable by an <img>, prefetch or foreign link: only URLs issued here carry the token.
    """
    token = secrets.token_urlsafe(16)
    session["reload_token"] = token
    return url_for("config.app_api_ankerctl_server_reload", token=token)


@bp.app_context_processor
def _inject_reload_url():
    return {"reload_url": _reload_url}


@bp.app_context_processor
def _inject_ankerctl_version():
    return {"ankerctl_version": cli.version.display_version()}


@bp.get("/api/ankerctl/server/reload")
def app_api_ankerctl_server_reload() -> ResponseReturnValue:
    """
    Reloads the Flask server

    Returns:
        A HTML redirect response
    """
    expected = session.pop("reload_token", None)
    supplied = request.args.get("token", "")
    if not (expected and supplied and secrets.compare_digest(supplied, expected)):
        return {"error": "Reload link expired or invalid; reload from the Setup page."}, 403
    config = runtime.app.config["config"]

    with config.open() as cfg:
        runtime.app.config["login"] = bool(cfg)
        if not cfg:
            return web.util.flash_redirect(url_for("config.app_root"), "No printers found in config", "warning")
        pending_flash = session.pop("post_reload_flash", None)
        if "_flashes" in session:
            session["_flashes"].clear()

        printer_index = runtime.app.config.get("printer_index", 0)
        if not 0 <= printer_index < len(cfg.printers):
            # The reloaded config has fewer printers than before; fall back to the first.
            log.warning(
                f"Active printer index {printer_index} is out of range for "
                f"{len(cfg.printers)} configured printer(s); using printer 0"
            )
            printer_index = 0
            runtime.app.config["printer_index"] = printer_index
        active_model = cfg.printers[printer_index].model if printer_index < len(cfg.printers) else None
        runtime.app.config["video_supported"] = bool(
            active_model and active_model not in runtime.PRINTERS_WITHOUT_CAMERA
        )
        unsupported = active_model in runtime.UNSUPPORTED_PRINTERS
        runtime.app.config["unsupported_device"] = unsupported
        if unsupported:
            log.warning(
                f"Active device {active_model} is not supported by ankerctl — "
                "only supported printers will get background MQTT observers."
            )

        # Always reconcile: register_services() is idempotent, adds services for newly
        # added printers and stops those of printers no longer in the config.
        lifecycle.register_services(runtime.app)

        # Re-open the databases while every worker is stopped: a backup restore may have
        # replaced them (older schema, no seed rows).
        reinit_failures = []
        try:
            runtime.app.svc.restart_all(
                await_ready=False, before_start=lambda: reinit_failures.extend(lifecycle._reinit_databases())
            )
        except Exception as err:
            log.exception(err)
            return web.util.flash_redirect(
                url_for("config.app_root"), f"Ankerctl could not be reloaded: {err}", "danger"
            )
        if reinit_failures:
            return web.util.flash_redirect(
                url_for("config.app_root"),
                "Reloaded, but re-opening a database failed (" + "; ".join(reinit_failures) + "). Restart ankerctl.",
                "warning",
            )

        if pending_flash and pending_flash.get("message"):
            return web.util.flash_redirect(
                url_for("config.app_root"),
                pending_flash["message"],
                pending_flash.get("category", "success"),
            )
        return web.util.flash_redirect(url_for("config.app_root"), "Ankerctl reloaded successfully", "success")


@bp.post("/api/ankerctl/config/upload-rate")
def app_api_ankerctl_config_upload_rate() -> ResponseReturnValue:
    config = runtime.app.config["config"]
    if "upload_rate_mbps" not in request.form:
        return {"error": "upload_rate_mbps missing"}, 400

    try:
        rate_limit_mbps = int(request.form["upload_rate_mbps"])
    except ValueError:
        return {"error": "upload_rate_mbps must be an integer"}, 400

    if rate_limit_mbps not in UPLOAD_RATE_MBPS_CHOICES:
        return {"error": f"upload_rate_mbps must be one of {', '.join(map(str, UPLOAD_RATE_MBPS_CHOICES))}"}, 400

    with config.modify() as cfg:
        if not cfg:
            return {"error": "No printers configured"}, 400
        cfg.upload_rate_mbps = rate_limit_mbps

    with config.open() as cfg:
        effective_rate_mbps, effective_rate_source = cli.util.resolve_upload_rate_mbps_with_source(cfg)

    return {
        "status": "ok",
        "upload_rate_mbps": rate_limit_mbps,
        "effective_upload_rate_mbps": effective_rate_mbps,
        "effective_upload_rate_source": effective_rate_source,
    }
