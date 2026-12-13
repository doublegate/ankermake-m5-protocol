"""
The ankerctl web server for the AnkerMake M5: the Flask app and its setup.

This module creates and configures the app (secret key, request limits, proxy and cookie
settings, session lifetime, websocket keepalive), binds it to `web.runtime`, registers the
blueprints and starts the server (`webserver()`). The routes live in `web/routes/`, one blueprint
per area; the app-wide request checks in `web/auth.py`; the services in `web/service/`, registered
by `web/lifecycle.py`. `tests/data/route_inventory.json` lists every route and hook.
"""

import logging
import math
import os
import stat
import threading
from pathlib import Path
from secrets import token_urlsafe as token

from flask import Flask

import cli.config
import cli.redact
import web.appkeys
import web.hosts
from cli.env import env_bool, env_int
from libflagship import ROOT_DIR
from web import auth, lifecycle, logbuffers, runtime
from web.lib.service import ServiceManager, ServiceUnavailableError
from web.routes import appkeys as appkeys_routes
from web.routes import camera as camera_routes
from web.routes import config as config_routes
from web.routes import debug
from web.routes import filaments as filaments_routes
from web.routes import files as files_routes
from web.routes import health as health_routes
from web.routes import history as history_routes
from web.routes import octoprint as octoprint_routes
from web.routes import printer as printer_routes
from web.routes import settings as settings_routes
from web.routes import timelapse as timelapse_routes
from web.routes import ws as ws_routes
from web.service.filament import FilamentStore

log = logging.getLogger("web")


app = Flask(__name__, root_path=ROOT_DIR, static_folder="static", template_folder="static")
# Pending OctoPrint app-key requests and the pairing window live in memory only (ADR 0014).
app.pairing = web.appkeys.Pairing()
runtime.app = app  # the shared runtime state (web/runtime.py) uses this app
app.config.from_prefixed_env()
# secret_key is required for session cookies and flash() to function.
# Run after from_prefixed_env() so env var wins; fall back to a random token
# if FLASK_SECRET_KEY is absent or set to an empty string.
if not app.secret_key:
    app.secret_key = token(24)
app.svc = ServiceManager()
app.filament_swap_lock = threading.Lock()
app.filament_swap_state = {}
app.filament_swap_threads = {}
app.pppp_probe_lock = threading.Lock()
app.printer_switch_lock = threading.Lock()


app.pppp_probe = {
    "per_printer": {},
}


def _configure_request_limits(flask_app, env=None):
    # Keep large GCode uploads configurable, but bound multipart metadata more
    # tightly. These form limits apply to multipart parsing, not the file size.
    max_upload_mb = env_int("UPLOAD_MAX_MB", 512, min_value=1, env=env)
    max_form_memory_kb = env_int("UPLOAD_MAX_FORM_MEMORY_KB", 512, min_value=1, env=env)
    max_form_parts = env_int("UPLOAD_MAX_FORM_PARTS", 20, min_value=1, env=env)

    flask_app.config["MAX_CONTENT_LENGTH"] = max_upload_mb * 1024 * 1024
    flask_app.config["MAX_FORM_MEMORY_SIZE"] = max_form_memory_kb * 1024
    flask_app.config["MAX_FORM_PARTS"] = max_form_parts


_configure_request_limits(app)


def _ensure_private_secret_file(path, nbytes=24):
    """Return the secret in ``path``, creating it 0600 from the first byte if missing (SEC-16).

    An existing file with looser permissions is tightened to 0600.
    """
    path = Path(path)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        if stat.S_IMODE(os.stat(path).st_mode) != 0o600:
            os.chmod(path, 0o600)
    else:
        with os.fdopen(fd, "w") as fh:
            fh.write(token(nbytes))
    return path.read_text().strip()


def _configure_proxy_and_cookies(flask_app, env):
    """Reverse-proxy support and the session cookie's Secure flag (FEAT-03, SEC-09).

    ANKERCTL_TRUST_PROXY=true trusts one proxy hop (X-Forwarded-For/Proto/Host), which is right
    only when ankerctl is reachable solely through that proxy (the reference deployment binds
    127.0.0.1 behind Caddy). The Secure flag then defaults on; FLASK_SESSION_COOKIE_SECURE or
    SESSION_COOKIE_SECURE override it, parsed as booleans (Flask's own env loading ignored
    "True" and stored strings).
    """
    trust_proxy = env_bool("ANKERCTL_TRUST_PROXY", False, env=env)
    flask_app.config["TRUST_PROXY"] = trust_proxy
    if trust_proxy:
        from werkzeug.middleware.proxy_fix import ProxyFix

        flask_app.wsgi_app = ProxyFix(flask_app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    secure = env_bool("FLASK_SESSION_COOKIE_SECURE", None, env=env)
    if secure is None:
        secure = env_bool("SESSION_COOKIE_SECURE", None, env=env)
    flask_app.config["SESSION_COOKIE_SECURE"] = trust_proxy if secure is None else secure


# Session cookie security
_configure_proxy_and_cookies(app, os.environ)
app.config["SESSION_COOKIE_SAMESITE"] = "Strict"
app.config["SESSION_COOKIE_HTTPONLY"] = True


def _configure_session_lifetime(flask_app, env):
    """A logged-in browser stays logged in for a year (renewed on every request) unless
    FLASK_PERMANENT_SESSION_LIFETIME gives a positive number of seconds.

    from_prefixed_env() kept an empty or non-numeric value as a string, and Flask then failed
    on every request that set the session cookie; such values fall back to the default.
    """
    from datetime import timedelta as _timedelta

    default_seconds = int(_timedelta(days=365).total_seconds())
    seconds = env_int("FLASK_PERMANENT_SESSION_LIFETIME", default_seconds, min_value=1, env=env)
    flask_app.config["PERMANENT_SESSION_LIFETIME"] = _timedelta(seconds=seconds)


_configure_session_lifetime(app, os.environ)


app.record_printer_alert = logbuffers._record_printer_alert


# Ping/pong keepalive: without it, half-open clients (laptop sleep, network
# partition) leave zombie WS threads and service queue taps alive indefinitely.
app.config["SOCK_SERVER_OPTIONS"] = {"ping_interval": 25}


@app.errorhandler(ServiceUnavailableError)
def _service_unavailable(err):
    body = {
        "error": "The printer's MQTT connection is not available right now, so status and "
        "controls cannot be used. ankerctl keeps reconnecting; try again shortly."
    }
    retry_after = getattr(err, "retry_after", None)
    if retry_after:
        # A known back-off (a silent or switched-off printer): expected, answered at once, and
        # already visible in the access log, so no warning per poll.
        log.debug(f"Request answered 503 during a reconnect back-off: {err}")
        return body, 503, {"Retry-After": str(math.ceil(retry_after))}
    log.warning(f"Request needed a service that is not ready: {err}")
    return body, 503


def shutdown(timeout=None):
    """Stop the services (PPPP last) and close the filament store: on SIGTERM/SIGINT and at exit.

    Runs once per ServiceManager (later calls wait for the first); bounded by ``timeout`` seconds,
    default ``web.lib.service.SHUTDOWN_TIMEOUT_SECONDS`` (OPS-03).
    """
    if timeout is None:
        app.svc.atexit()
    else:
        app.svc.atexit(timeout=timeout)
    filaments = getattr(app, "filaments", None)
    if filaments is not None and hasattr(filaments, "close"):
        filaments.close()


def webserver(config, printer_index, host, port, insecure=False, server="werkzeug", threads=None, **kwargs):
    """
    Starts the web server and serves until SIGTERM or SIGINT.

    Args:
        - config: A configuration object containing configuration information
        - host: A string containing host address to start the server
        - port: An integer specifying the port number of server
        - server: "gunicorn" (production) or "werkzeug" (Flask's development server); see web/server.py
        - threads: gunicorn's request threads (default web.server.DEFAULT_THREADS)
        - **kwargs: A dictionary containing additional configuration information

    Returns:
        - None
    """
    from web import server as web_server

    def prepare():
        _prepare(config, printer_index, host, port, insecure, **kwargs)

    if server == "gunicorn":
        web_server.run_gunicorn(
            app,
            prepare,
            shutdown,
            host,
            port,
            threads=threads or web_server.DEFAULT_THREADS,
        )
        return

    prepare()
    try:
        # app.run() returns on Ctrl-C, and on SIGTERM through this handler.
        with web_server.sigterm_as_keyboard_interrupt():
            app.run(host=host, port=port)
    finally:
        shutdown()


def _prepare(config, printer_index, host, port, insecure=False, **kwargs):
    """Configure the app and register the services (in gunicorn's worker: after the fork)."""
    logbuffers._get_console_log_buffer()

    # Filament profile store — initialized once at startup (closing any earlier one, so a
    # second webserver() call in the same process does not leak its connection).
    config_root = config.config_root
    previous = getattr(app, "filaments", None)
    if previous is not None and hasattr(previous, "close"):
        previous.close()
    app.filaments = FilamentStore(db_path=str(config_root / "filament.db"))

    # Ensure a stable Flask secret key that survives container restarts.
    # FLASK_SECRET_KEY env var takes precedence (set at import via from_prefixed_env).
    # Without the env var, the import-time key is a random ephemeral token that
    # changes on every restart.  Replace it with a value persisted in the config dir.
    if not os.getenv("FLASK_SECRET_KEY"):
        persisted = _ensure_private_secret_file(config_root / "flask_secret.key")
        app.secret_key = persisted or token(24)

    # Resolve API key: ENV var takes precedence over config file
    api_key = cli.config.resolve_api_key(config)
    app.config["api_key"] = api_key
    # Camera-only credential for clients that can authenticate only through a URL (SEC-08).
    camera_token = os.getenv("ANKERCTL_CAMERA_TOKEN") or _ensure_private_secret_file(
        config_root / "camera_token.key", nbytes=32
    )
    app.config["camera_token"] = camera_token
    # OctoPrint application keys (ADR 0014): keyed hashes only, under a secret of their own so a
    # changed FLASK_SECRET_KEY does not void them.
    app.appkeys = web.appkeys.AppKeyStore(
        config_root / "octoprint_app_keys.json",
        _ensure_private_secret_file(config_root / "octoprint_app_keys.secret", nbytes=32),
    )
    cli.redact.set_secrets([api_key, camera_token])
    cli.redact.install()
    if api_key:
        log.info("API key authentication enabled")
    else:
        log.info("No API key set. Authentication disabled.")
    exposure = web.hosts.exposure_warning(host, port, api_key)
    if exposure:
        log.warning(exposure)

    printer_index_locked = os.getenv("PRINTER_INDEX") is not None
    app.config["printer_index_locked"] = printer_index_locked

    with config.open() as cfg:
        # If PRINTER_INDEX env var is not set, use the persisted active_printer_index
        # from the config file (only if it is within valid range).
        if not printer_index_locked and cfg and hasattr(cfg, "active_printer_index"):
            saved = cfg.active_printer_index
            if 0 <= saved < len(cfg.printers):
                printer_index = saved

        if cfg and printer_index >= len(cfg.printers):
            log.critical(f"Printer number {printer_index} out of range, max printer number is {len(cfg.printers) - 1} ")
        video_supported = False
        active_model = None
        if cfg and printer_index < len(cfg.printers):
            active_model = cfg.printers[printer_index].model
            video_supported = active_model not in runtime.PRINTERS_WITHOUT_CAMERA
        unsupported = active_model in runtime.UNSUPPORTED_PRINTERS if active_model else False
        app.config["config"] = config
        app.config["login"] = bool(cfg)
        app.config["printer_index"] = printer_index
        app.config["port"] = port
        app.config["host"] = host
        app.config["insecure"] = insecure
        app.config["video_supported"] = video_supported
        app.config["unsupported_device"] = unsupported
        app.config.update(kwargs)
        has_supported_printer = (
            any(printer.model not in runtime.UNSUPPORTED_PRINTERS for printer in getattr(cfg, "printers", []))
            if cfg
            else False
        )
        if cfg and has_supported_printer:
            lifecycle.register_services(app)
        if cfg and unsupported:
            log.warning(
                f"Active device {active_model} is not supported by ankerctl — "
                "printer-control endpoints stay blocked, but supported printers keep their MQTT observers."
            )

    @app.context_processor
    def inject_debug():
        return {"debug_mode": runtime.dev_mode_enabled()}

    logbuffers._configure_access_log_noise()


app.register_blueprint(debug.create_blueprint())
app.register_blueprint(config_routes.bp)
app.register_blueprint(ws_routes.bp)
app.register_blueprint(settings_routes.bp)
app.register_blueprint(filaments_routes.bp)
app.register_blueprint(timelapse_routes.bp)
app.register_blueprint(history_routes.bp)
app.register_blueprint(camera_routes.bp)
app.register_blueprint(files_routes.bp)
app.register_blueprint(octoprint_routes.bp)
app.register_blueprint(appkeys_routes.bp)
app.register_blueprint(printer_routes.bp)
app.register_blueprint(health_routes.bp)
app.register_blueprint(auth.bp)

# Authentication runs before every other request hook, so an unauthenticated request gets 401
# and never learns printer state from a 503 (SEC-12). Order: origin check, then the API key.
_hooks = app.before_request_funcs.setdefault(None, [])
for _hook in (auth._check_api_key, auth._check_request_origin):
    _hooks.remove(_hook)
    _hooks.insert(0, _hook)
