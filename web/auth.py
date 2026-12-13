"""Request authentication and the app-wide request checks (blueprint `auth`).

The API key, browser sessions and the key-failure lockout, the internal video tokens that
ffmpeg uses to read /video, the camera token, websocket authentication, the Host and Origin
checks, the printer guards and the security response headers. The blueprint has no routes:
it registers app-wide hooks, which `web/__init__.py` then orders so that authentication runs first.
"""

import hashlib
import hmac
import json
import logging
import secrets
import threading
import time

from flask import Blueprint, Response, g, jsonify, request, session, url_for

import web.hosts
import web.octoprint
from web import runtime

log = logging.getLogger("web")
bp = Blueprint("auth", __name__)


def _split_request_host(host):
    """Split a Host header value into (host, port) for display.

    An IPv6 literal keeps its brackets ("[::1]:4470" -> ("[::1]", "4470")),
    so "host:port" rebuilt from the parts stays valid. The port defaults to
    "80" when absent.
    """
    if host.startswith("["):
        end = host.find("]")
        if end != -1:
            port = host[end + 1 :]
            return host[: end + 1], (port[1:] if port.startswith(":") and port[1:] else "80")
    if ":" in host:
        name, port = host.split(":", 1)
        return name, port or "80"
    return host, "80"


def _mark_session_authenticated():
    """Record a successful login in a persistent session cookie.

    Without ``session.permanent`` Flask issues a browser-session cookie, so the
    API-key login is lost whenever the browser closes and every write then fails
    with 401. The lifetime is PERMANENT_SESSION_LIFETIME, set above.

    The session also records a fingerprint of the API key in force, so changing
    the key logs out every browser that authenticated with the old one.
    """
    session.clear()  # a sign-in starts a fresh session: nothing planted earlier survives it
    session.permanent = True
    session["authenticated"] = True
    session["api_key_fp"] = _api_key_fingerprint(runtime.app.config.get("api_key"))


_INTERNAL_VIDEO_HEADER = "X-Ankerctl-Internal-Video"


# Tokens for internal ffmpeg readers of /video: one per ffmpeg process, spent by its single
# connection, and unused ones expire (T-02.9-02).
_INTERNAL_VIDEO_TOKEN_TTL_S = 60.0


_INTERNAL_VIDEO_TOKENS_MAX = 256


_INTERNAL_VIDEO_TOKENS: dict[str, float] = {}


_INTERNAL_VIDEO_TOKENS_LOCK = threading.Lock()


def _internal_video_header():
    """Header line an internal ffmpeg reader sends to /video (SEC-08, T-02.9-02).

    The token still reaches ffmpeg's argv (``-headers``), readable by any local user in
    /proc/<pid>/cmdline, but it is single-use and short-lived: ffmpeg spends it on its one
    connection, so by the time it can be read it opens nothing. It never is the API key.
    """
    token = secrets.token_urlsafe(32)
    now = time.monotonic()
    with _INTERNAL_VIDEO_TOKENS_LOCK:
        for stale in [t for t, expiry in _INTERNAL_VIDEO_TOKENS.items() if expiry <= now]:
            del _INTERNAL_VIDEO_TOKENS[stale]
        while len(_INTERNAL_VIDEO_TOKENS) >= _INTERNAL_VIDEO_TOKENS_MAX:
            del _INTERNAL_VIDEO_TOKENS[next(iter(_INTERNAL_VIDEO_TOKENS))]
        _INTERNAL_VIDEO_TOKENS[token] = now + _INTERNAL_VIDEO_TOKEN_TTL_S
    return f"{_INTERNAL_VIDEO_HEADER}: {token}\r\n"  # ffmpeg -headers lines end in CRLF


# Read-only camera endpoints a camera token opens (SEC-08). Home Assistant's MJPEG camera can
# only authenticate through its URL, and that URL is visible to everyone who can see the HA
# integration, so it carries this token rather than the API key.
_CAMERA_TOKEN_PATHS = frozenset({"/api/camera/stream", "/api/camera/frame", "/api/snapshot", "/video"})


def _camera_token_valid(supplied):
    expected = runtime.app.config.get("camera_token")
    return bool(expected and supplied and secrets.compare_digest(supplied, expected))


def _camera_token_allows(req):
    if req.method not in ("GET", "HEAD") or req.path not in _CAMERA_TOKEN_PATHS:
        return False
    # A snapshot saved to the gallery writes to disk: that needs the API key.
    return not (req.path == "/api/snapshot" and _truthy_query_flag(req.args.get("save")))


def _is_internal_video_request():
    """True for a request carrying an unspent, unexpired internal video token (spends it).

    The answer is kept for the rest of the request, since several checks may ask.
    """
    cached = g.get("_internal_video_ok")
    if cached is not None:
        return cached
    supplied = request.headers.get(_INTERNAL_VIDEO_HEADER, "")
    ok = False
    if supplied:
        with _INTERNAL_VIDEO_TOKENS_LOCK:
            expiry = _INTERNAL_VIDEO_TOKENS.pop(supplied, None)
        ok = expiry is not None and expiry > time.monotonic()
    g._internal_video_ok = ok
    return ok


def _api_key_fingerprint(api_key):
    """HMAC-SHA256 of the API key under the Flask secret, truncated to 128 bits.

    Flask session cookies are signed, not encrypted, so they must never carry
    the key itself; a keyed hash also cannot be checked offline against guesses.
    """
    secret = runtime.app.secret_key
    if isinstance(secret, str):
        secret = secret.encode("utf-8")
    # A domain label keeps this MAC distinct from any other use of the Flask secret (SEC-17).
    message = b"ankerctl-api-key-fp-v1:" + (api_key or "").encode("utf-8")
    return hmac.new(secret, message, hashlib.sha256).hexdigest()[:32]


def _session_is_authenticated():
    """True only for a session authenticated under the currently configured API key."""
    if not session.get("authenticated"):
        return False
    stored = session.get("api_key_fp")
    if not isinstance(stored, str) or not stored:
        return False
    return hmac.compare_digest(stored, _api_key_fingerprint(runtime.app.config.get("api_key")))


def _ws_request_authorized():
    """True if this WebSocket handshake carries valid auth (or no API key is configured)."""
    api_key = runtime.app.config.get("api_key")
    if not api_key:
        return True
    if _session_is_authenticated():
        return True
    header_key = request.headers.get("X-Api-Key")
    if header_key and secrets.compare_digest(header_key, api_key):
        return True
    query_key = request.args.get("apikey")
    return bool(query_key and secrets.compare_digest(query_key, api_key))


def _validate_ws_auth(sock):
    """Check API key auth for WebSocket routes.

    Flask's before_request runs for WebSocket routes too, but doesn't block
    unauthenticated GETs (WS paths aren't in _PROTECTED_GET_PATHS) — so each
    handler must call this explicitly to enforce auth when a key is
    configured.  Auth succeeds if ANY of:
      - No API key is configured (backwards compatible)
      - Session cookie has authenticated=True
      - X-Api-Key header matches the configured key
      - ?apikey= query parameter matches the configured key

    Returns True if authorized, False otherwise.  On failure, sends an
    error JSON message and the caller should return to close the socket.
    """
    api_key = runtime.app.config.get("api_key")
    if not api_key:
        return True
    if _session_is_authenticated():
        return True
    header_key = request.headers.get("X-Api-Key")
    if header_key and secrets.compare_digest(header_key, api_key):
        return True
    query_key = request.args.get("apikey")
    if query_key and secrets.compare_digest(query_key, api_key):
        return True
    try:
        sock.send(json.dumps({"error": "unauthorized"}))
    except Exception as exc:
        log.debug(f"WS auth rejection send failed (client may have disconnected): {exc}")
    return False


def _truthy_query_flag(value):
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


@bp.after_app_request
def add_security_headers(response: Response) -> Response:
    """Add security-relevant HTTP headers to every response."""
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Server"] = "ankerctl"
    # setdefault: responses with a stricter policy of their own (the sandboxed preview proxy) keep it.
    response.headers.setdefault(
        "Content-Security-Policy",
        (
            "default-src 'self'; "
            "script-src 'self'; "
            "object-src 'none'; "
            "base-uri 'self'; "
            "frame-ancestors 'self'; "
            "form-action 'self'; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; "
            "connect-src 'self' ws: wss:; "
            "media-src 'self' blob:;"
        ),
    )
    return response


# GET endpoints that modify state or expose sensitive debug information
# and therefore require auth even though they are GET requests.
# With an API key configured, every GET under /api/ requires authentication except these.
# Deny by default: a new route is protected unless it is added here deliberately
# (tests/test_auth_coverage.py enumerates app.url_map to enforce it).  /api/version is the
# OctoPrint-compatible connection test slicers call; /api/health is a liveness probe.
_PUBLIC_API_GET_PATHS = {"/api/health", "/api/version"}

# Paths outside /api/ that need the API key like an /api/ read (T-07.2-02): the Prometheus
# metrics. A key in their URL authorizes the request only, as under /api/ (scrapers keep no
# cookies).
_PROTECTED_NON_API_PATHS = {"/metrics"}


def _api_like(path):
    return path.startswith("/api/") or path in _PROTECTED_NON_API_PATHS


# Kept as documentation and for tests: paths that were explicitly protected before the
# deny-by-default rule.  Everything here is under /api/ and therefore still protected.
_PROTECTED_GET_PATHS = {
    "/api/ankerctl/server/reload",
    "/api/console/logs",
    "/api/debug/state",
    "/api/debug/logs",
    "/api/debug/services",
    "/api/camera/frame",
    "/api/camera/stream",
    "/api/snapshot",
    # Sensitive credential exposure: HA MQTT password, Apprise URLs/keys
    "/api/settings/mqtt",
    "/api/settings/filament-service",
    "/api/settings/filament-service/advanced",
    "/api/settings/timelapse",
    "/api/notifications/settings",
    # Exposes printer serial numbers, IP addresses, and MAC addresses
    "/api/printers",
    # Exposes printer serial number and internal camera stream/snapshot URLs
    "/api/settings/camera",
    "/api/printer/bed-leveling",
    "/api/printer/bed-leveling/last",
    "/api/printer/settings-summary",
    "/api/printer/z-offset",
    # Exposes full print history (filenames, timestamps, durations)
    "/api/filaments",
    "/api/filaments/service/swap",
    "/api/history",
    "/api/timelapses",
    "/api/timelapse-snapshots",
    # Live filename/task/preview_url/progress state, same sensitivity as the
    # already-protected /api/debug/state and /api/history
    "/api/printer/runtime-state",
    # Proxies an outbound HTTP fetch of an externally-influenced preview_url
    # (see _fetch_remote_image) — unauthenticated access makes this an SSRF
    # trigger, not just a data leak
    "/api/files/printer/thumbnail",
}


# POST endpoints needed for initial printer setup (config import / login)
# URL path prefixes that send commands to the printer and must be blocked
# when the active device is not supported (e.g. eufyMake E1 UV printer).
# Any request whose path starts with one of these prefixes is rejected.
# "/api/filaments" covers both "/api/filaments" (list/create) and
# "/api/filaments/<id>/apply" (preheat), so no separate exact-match set is needed.
_PRINTER_CONTROL_PREFIXES = (
    "/api/printer/",
    "/api/files/",
    "/api/filaments",
)


@bp.before_app_request
def _require_printer_for_control():
    """Return 503 on printer-control endpoints when no printer is configured yet."""
    if runtime.app.config["login"]:
        return None
    if request.path.startswith("/static/"):
        return None
    if any(request.path.startswith(prefix) for prefix in _PRINTER_CONTROL_PREFIXES):
        return jsonify({"error": "No printer configured. Please set up ankerctl first."}), 503
    return None


@bp.before_app_request
def _block_unsupported_device():
    """Block printer-control endpoints when the active device is unsupported.

    This guard runs before auth so that the 503 is returned even on
    unauthenticated requests — the device must simply never be commanded.
    Static assets and config/setup paths are always allowed so the UI
    remains reachable for configuration changes. Scoped to the requested
    printer_index (not just whichever printer is globally "active"), so a
    blocked device mixed into the same account doesn't shadow requests for
    a different, fully-supported printer.
    """
    path = request.path

    # Always allow static assets
    if path.startswith("/static/"):
        return None

    # Block printer-control paths
    if any(path.startswith(prefix) for prefix in _PRINTER_CONTROL_PREFIXES) and runtime._printer_is_unsupported(
        printer_index=runtime._requested_printer_index()
    ):
        return jsonify({"error": "Active device is not supported by ankerctl"}), 503

    return None


def _safe_same_site_redirect_target(path, params=None):
    """Build a redirect target that is guaranteed to stay on this app."""
    from urllib.parse import urlencode, urlparse

    target = path or "/"
    if params:
        query = urlencode(params, doseq=True)
        if query:
            target = f"{target}?{query}"

    # Browsers accept several malformed slash variants as external URLs.
    normalized = target.replace("\\", "")
    parsed = urlparse(normalized)
    if parsed.scheme or parsed.netloc or normalized.startswith("//"):
        return url_for("config.app_root")

    if not normalized.startswith("/"):
        normalized = "/" + normalized.lstrip("/")
    return normalized


_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


# Wrong API keys per client: more than _KEY_FAILURE_LIMIT in _KEY_FAILURE_WINDOW seconds locks
# that client out for the window, so the key cannot be probed at speed (SEC-10). The client is
# request.remote_addr: the real peer behind Caddy only with ANKERCTL_TRUST_PROXY.
_KEY_FAILURE_LIMIT = 10


_KEY_FAILURE_WINDOW = 60.0


_KEY_FAILURES: dict[str, list[float]] = {}


_KEY_FAILURES_LOCK = threading.Lock()


_SHARED_PEER_WARNED: list[bool] = []


def _key_failure_client():
    """The client the lockout applies to, or None if clients cannot be told apart.

    Behind a reverse proxy that ankerctl does not trust (ANKERCTL_TRUST_PROXY unset), every
    request comes from the proxy's loopback address, so locking that address would lock out
    every client at once. Keys have a minimum length that makes guessing impractical anyway,
    so in that case nobody is locked out and the operator is told how to fix it.
    """
    addr = request.remote_addr or "?"
    proxied = bool(request.headers.get("X-Forwarded-For"))
    if proxied and addr in ("127.0.0.1", "::1") and not runtime.app.config.get("TRUST_PROXY"):
        if not _SHARED_PEER_WARNED:
            _SHARED_PEER_WARNED.append(True)
            log.warning(
                "Requests arrive through a reverse proxy that is not trusted, so the API-key "
                "lockout cannot tell clients apart and is off. Set ANKERCTL_TRUST_PROXY=true "
                "when ankerctl is reachable only through that proxy."
            )
        return None
    return addr


def _key_lockout_response():
    resp = jsonify({"error": "Too many failed API key attempts; try again in a minute."})
    resp.status_code = 429
    resp.headers["Retry-After"] = str(int(_KEY_FAILURE_WINDOW))
    return resp


def _key_failure_times(client, now):
    times = _KEY_FAILURES.get(client, [])
    return [t for t in times if now - t < _KEY_FAILURE_WINDOW]


def _key_attempts_blocked():
    client = _key_failure_client()
    if client is None:
        return False
    now = time.monotonic()
    with _KEY_FAILURES_LOCK:
        recent = _key_failure_times(client, now)
        _KEY_FAILURES[client] = recent
        return len(recent) >= _KEY_FAILURE_LIMIT


def _record_key_failure():
    client = _key_failure_client()
    if client is None:
        return
    now = time.monotonic()
    with _KEY_FAILURES_LOCK:
        recent = _key_failure_times(client, now)
        recent.append(now)
        _KEY_FAILURES[client] = recent
        if len(_KEY_FAILURES) > 4096:  # bound memory under address churn
            _KEY_FAILURES.pop(next(iter(_KEY_FAILURES)))


def _request_from_own_origin():
    """True unless the browser says this request comes from another origin (SEC-02).

    Sibling hosts on the same tailnet are *same-site*, so SameSite cookies do not stop their
    form posts or WebSocket handshakes.  ``Origin`` (sent by browsers on POST and WebSocket
    handshakes) must name this host; without it, ``Sec-Fetch-Site`` must not say same-site or
    cross-site.  Requests with neither header are not from a modern browser and pass.
    """
    from urllib.parse import urlsplit

    origin = request.headers.get("Origin")
    if origin is not None:
        if origin == "null":
            return False
        parts = urlsplit(origin)
        scheme = parts.scheme.lower()
        if scheme not in ("http", "https") or (request.is_secure and scheme != "https"):
            return False
        return parts.netloc.lower() == (request.host or "").lower()
    return request.headers.get("Sec-Fetch-Site") in (None, "", "same-origin", "none")


@bp.before_app_request
def _check_request_host():
    """Without an API key, refuse public host names (DNS rebinding)."""
    if runtime.app.config.get("api_key") or web.hosts.is_trusted_host(request.host):
        return None
    log.warning("Refused request for unknown host name %r", request.host)
    return jsonify({"error": "Unknown host name. Set an API key or list the name in ANKERCTL_ALLOWED_HOSTS."}), 403


@bp.before_app_request
def _check_request_origin():
    """Refuse cross-origin browser writes and WebSocket handshakes; authenticate WS pre-upgrade."""
    is_ws = request.path.startswith("/ws/")
    # GET /api/snapshot?save=1 archives a frame and prunes old ones: a write, so a sibling
    # host's <img> or prefetch must not trigger it with the operator's cookie.
    is_write_get = request.path == "/api/snapshot" and _truthy_query_flag(request.args.get("save"))
    if request.method in _SAFE_METHODS and not is_ws and not is_write_get:
        return None
    if (request.headers.get("X-Api-Key") or _compat_bearer_token()) and not is_ws:
        # A web page cannot add a custom header cross-origin without a CORS preflight, which
        # this server never grants, so header clients (slicers, scripts) are not forged forms.
        return None
    if not _request_from_own_origin():
        log.warning("Refused cross-origin %s %s", request.method, request.path)
        return jsonify({"error": "Cross-origin request refused"}), 403
    if is_ws:
        offered_key = request.headers.get("X-Api-Key") or request.args.get("apikey")
        if offered_key and not _session_is_authenticated() and _key_attempts_blocked():
            return _key_lockout_response()
        if not _ws_request_authorized():
            # Before flask_sock completes the 101 upgrade, not after it. Wrong keys count
            # toward the same lockout as HTTP requests.
            if offered_key:
                _record_key_failure()
            return jsonify({"error": "Unauthorized"}), 401
    return None


# _check_api_key's helpers answer with the hook's own result (None lets the request through,
# anything else is the response) or _NEXT_CHECK to fall through to the next check (T-07.6-02).
_NEXT_CHECK = object()


def _camera_token_verdict(camera_token):
    if _camera_token_valid(camera_token):
        if _camera_token_allows(request):
            return None  # this request only; no session
        return jsonify({"error": "The camera token only grants camera access."}), 403
    _record_key_failure()
    return _NEXT_CHECK


def _url_key_verdict(url_key, api_key):
    if not (url_key and secrets.compare_digest(url_key, api_key)):
        return _NEXT_CHECK
    if _api_like(request.path) or request.path == "/video" or request.path.startswith("/ws/"):
        # Authorizes this request only: a key in an API URL never mints a year-long
        # browser session (SEC-10).
        return None
    _mark_session_authenticated()
    from flask import redirect

    params = {key: values for key, values in request.args.lists() if key != "apikey"}
    clean_url = _safe_same_site_redirect_target(request.path, params)
    return redirect(clean_url)


def _is_open_read():
    return request.method in ("GET", "HEAD", "OPTIONS") and (
        not _api_like(request.path) or request.path in _PUBLIC_API_GET_PATHS
    )


# --- The OctoPrint-compatible layer (ADR 0014) ------------------------------------------------------

ADMIN_PRINCIPAL = "admin"


def _compat_bearer_token():
    """The token of an ``Authorization: Bearer`` header on OctoPrint's paths, else None.

    Other schemes (Cura and reverse proxies send Basic) are ignored: they belong to Caddy.
    """
    if not web.octoprint.is_compat_path(request.path):
        return None
    scheme, _, value = (request.headers.get("Authorization") or "").strip().partition(" ")
    if scheme.lower() != "bearer":
        return None
    return value.strip() or None


def _compat_forbidden(message="Forbidden: a valid API key with the needed scope is required."):
    return jsonify({"error": message}), 403


def human_session_ok():
    """True for a request from a person signed in to ankerctl's UI (or when no key is set at all).

    Pairing decisions are a person's act in a browser, so an API key in a header never counts.
    """
    if not runtime.app.config.get("api_key"):
        return True
    if request.headers.get("X-Api-Key"):
        return False
    # A reverse proxy's Basic credentials travel beside the browser's cookie and are ignored;
    # any other Authorization scheme (Bearer) is a client presenting a key, not a person.
    scheme = (request.headers.get("Authorization") or "").strip().partition(" ")[0].lower()
    if scheme and scheme != "basic":
        return False
    return _session_is_authenticated()


def octoprint_scope_allows(scope):
    """True when the request's credential on the compatibility layer includes ``scope``."""
    principal = g.get("octoprint_principal")
    if principal is None:
        return not runtime.app.config.get("api_key")
    if principal == ADMIN_PRINCIPAL:
        return True
    return scope in principal.get("scopes", ())


def _webcam_token_verdict(token):
    """The camera token (admin) or an application key's webcam token, on the webcam GET routes only."""
    if _key_attempts_blocked():
        return _key_lockout_response()
    if _camera_token_valid(token):
        g.octoprint_principal = ADMIN_PRINCIPAL
        return None
    store = getattr(runtime.app, "appkeys", None)
    record = store.lookup_webcam_token(token) if store is not None else None
    if record is None:
        _record_key_failure()
        return _compat_forbidden("Invalid webcam token.")
    g.octoprint_principal = record
    return None


def octoprint_principal():
    """The credential of this request on the compatibility layer: ADMIN_PRINCIPAL, a key record or None."""
    return g.get("octoprint_principal")


def _check_octoprint_auth(api_key):
    """Authentication on the OctoPrint-compatible routes (ADR 0014); None lets the request through.

    Credentials: the admin key and a signed-in session (everything), or an application key
    (within its scopes). Keys come from ``X-Api-Key`` or ``Authorization: Bearer`` (the same key
    when both are sent), or from ``?apikey=`` on GET and HEAD only. Every refusal is 403, as
    OctoPrint answers; wrong keys count toward the lockout.
    """
    path = request.path
    if path.startswith("/plugin/appkeys/"):
        # Probe, request, poll and the auth dialog are open by design; the decision checks the
        # session in its view (403 there), so nothing is decided here.
        return None
    header_key = request.headers.get("X-Api-Key")
    bearer = _compat_bearer_token()
    url_key = request.args.get("apikey")
    safe = request.method in ("GET", "HEAD")
    if header_key and bearer and not secrets.compare_digest(header_key, bearer):
        _record_key_failure()
        return _compat_forbidden("X-Api-Key and Authorization carry different keys.")
    offered = header_key or bearer
    if not offered and url_key:
        if not safe:
            return _compat_forbidden("A key in the URL is accepted on GET and HEAD only; send it in X-Api-Key.")
        offered = url_key
    if offered and not _session_is_authenticated() and _key_attempts_blocked():
        return _key_lockout_response()
    public = safe and path in _PUBLIC_API_GET_PATHS
    webcam_token = request.args.get("token")
    if not offered and webcam_token and safe and path in web.octoprint.WEBCAM_PATHS:
        return _webcam_token_verdict(webcam_token)
    if offered:
        if secrets.compare_digest(offered, api_key):
            g.octoprint_principal = ADMIN_PRINCIPAL
            return None
        store = getattr(runtime.app, "appkeys", None)
        record = store.lookup(offered) if store is not None else None
        if record is None:
            _record_key_failure()
            return None if public else _compat_forbidden()
        g.octoprint_principal = record
        store.touch(record["id"], request.remote_addr)
        needed = web.octoprint.required_scope(request.method, path)
        if needed not in record.get("scopes", ()):
            log.info(f"OctoPrint application key {record['id']} lacks scope {needed!r} for {request.method} {path}")
            return _compat_forbidden(f"This application key lacks the {needed!r} scope.")
        return None
    if public:
        return None
    if _session_is_authenticated():
        g.octoprint_principal = ADMIN_PRINCIPAL
        return None
    return _compat_forbidden()


@bp.before_app_request
def _check_api_key():
    """Middleware: enforce API key on write operations (POST/PUT/DELETE).

    Read-only requests (GET) are allowed without auth so the WebUI
    stays accessible.  The API key is only required for mutations.

    There is no setup-time exemption: if an operator has already configured
    an API key (env var or config file) before first-run setup, that key is
    required for the setup endpoints too. If no key is configured at all,
    the early return above already allows everything, including setup.
    """
    api_key = runtime.app.config.get("api_key")
    if not api_key:
        # No key configured → allow all requests (backwards compatible)
        return None

    # Allow static assets without auth
    if request.path.startswith("/static/"):
        return None

    if web.octoprint.is_compat_path(request.path):
        return _check_octoprint_auth(api_key)

    # Check ?apikey= URL parameter. For browser UI navigation we redirect to
    # strip the key from the visible URL and set a session cookie instead.
    # API endpoints and /video are accessed by programmatic clients (HA, ffmpeg,
    # Frigate) that don't persist session cookies across redirects, so skip the
    # redirect entirely and let the request proceed directly.  WebSocket
    # handshakes never follow redirects, so /ws/* must be exempt too.
    url_key = request.args.get("apikey")
    header_key = request.headers.get("X-Api-Key")
    camera_token = request.args.get("camera_token")
    if (url_key or header_key or camera_token) and not _session_is_authenticated() and _key_attempts_blocked():
        return _key_lockout_response()
    if camera_token and not url_key and not header_key:
        verdict = _camera_token_verdict(camera_token)
        if verdict is not _NEXT_CHECK:
            return verdict
    verdict = _url_key_verdict(url_key, api_key)
    if verdict is not _NEXT_CHECK:
        return verdict

    # Check X-Api-Key header (slicer / programmatic access)
    if header_key and secrets.compare_digest(header_key, api_key):
        return None
    if url_key or header_key:
        _record_key_failure()

    # Read-only requests outside /api/ pass here: "/" renders a locked page for an
    # unauthenticated browser (app_root), and /video and /ws/* check auth in their handlers.
    # Under /api/, reads are denied by default (SEC-05); only _PUBLIC_API_GET_PATHS are open.
    if _is_open_read():
        return None

    # --- From here on, auth is required ---

    # Check session cookie (browser), bound to the current API key
    if _session_is_authenticated():
        return None

    # Unauthorized
    return jsonify({"error": "Unauthorized. Provide API key via X-Api-Key header or ?apikey= parameter."}), 401
