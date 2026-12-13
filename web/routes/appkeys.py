"""Application keys and pairing for the OctoPrint-compatible API (blueprint `appkeys`, ADR 0014).

Two groups of routes:

- OctoPrint's app-key flow, with its paths and status codes so Cura, Home Assistant and OctoPod
  use it unmodified: ``/plugin/appkeys/probe``, ``request``, ``request/<app_token>`` (poll),
  ``auth/<app_token>`` (the dialog link) and ``decision/<user_token>``. Probe, request and poll
  need no credentials, as in OctoPrint, but answer only while a signed-in user has opened the
  pairing window; the decision needs that signed-in session and never accepts a key header.
- ankerctl's own management routes for the Setup page, ``/api/octoprint/appkeys`` and
  ``/api/octoprint/pairing``, protected like every native ``/api/`` route.

Storage and the pairing state are in `web/appkeys.py`.
"""

import json
import logging

from flask import Blueprint, redirect, request, url_for
from flask.typing import ResponseReturnValue

from web import appkeys, auth, runtime

log = logging.getLogger("web")
bp = Blueprint("appkeys", __name__)

_NO_STORE = {"Cache-Control": "no-store"}


def _store() -> appkeys.AppKeyStore:
    store = getattr(runtime.app, "appkeys", None)
    if store is None:
        raise RuntimeError("the application key store is not configured")
    return store


def _pairing() -> appkeys.Pairing:
    return runtime.app.pairing


def _json_object():
    payload = request.get_json(silent=True)
    return payload if isinstance(payload, dict) else None


# --- OctoPrint's app-key flow -----------------------------------------------------------------


@bp.get("/plugin/appkeys/probe")
def app_appkeys_probe() -> ResponseReturnValue:
    if _pairing().is_open():
        return "", 204
    # Outside the window clients fall back to asking for a key by hand.
    return {"error": "Pairing is not open"}, 404


@bp.post("/plugin/appkeys/request")
def app_appkeys_request() -> ResponseReturnValue:
    if auth._key_attempts_blocked():
        return auth._key_lockout_response()
    if not _pairing().is_open():
        # Refused before the body is read (outside the window nobody may make the server parse).
        auth._record_key_failure()
        return {"error": "Pairing is not open. Open it in ankerctl: Setup -> OctoPrint Apps."}, 403
    if (request.content_length or 0) > appkeys.MAX_REQUEST_BODY:
        return {"error": "Request body too large"}, 413
    # Read at most one byte past the cap ourselves, so a chunked body (no Content-Length) is
    # bounded too instead of being read whole under the global upload limit.
    raw = request.stream.read(appkeys.MAX_REQUEST_BODY + 1)
    if len(raw) > appkeys.MAX_REQUEST_BODY:
        return {"error": "Request body too large"}, 413
    try:
        payload = json.loads(raw) if raw else None
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        payload = None
    if payload is None or "app" not in payload:
        return {"error": "Expected a JSON object with 'app'"}, 400
    try:
        pending = _pairing().request(
            payload.get("app"), payload.get("user"), request.remote_addr, request.headers.get("User-Agent", "")
        )
    except appkeys.AppKeyError as err:
        return {"error": str(err)}, 400
    except appkeys.PairingError as err:
        if err.status == 403:
            auth._record_key_failure()  # requests outside the window count toward the lockout
        headers = {"Retry-After": str(err.retry_after)} if err.retry_after else {}
        return {"error": str(err)}, err.status, headers
    poll_url = url_for("appkeys.app_appkeys_poll", app_token=pending.app_token, _external=True)
    body = {
        "app_token": pending.app_token,
        "auth_dialog": url_for("appkeys.app_appkeys_auth_dialog", app_token=pending.app_token, _external=True),
    }
    return body, 201, {"Location": poll_url, **_NO_STORE}


@bp.get("/plugin/appkeys/request/<app_token>")
def app_appkeys_poll(app_token: str) -> ResponseReturnValue:
    if auth._key_attempts_blocked():
        return auth._key_lockout_response()
    pending = _pairing().poll(app_token)
    if pending is None:
        auth._record_key_failure()  # unknown tokens count toward the lockout
        return {"error": "No such request (denied, expired or unknown)"}, 404, _NO_STORE
    if pending.scopes is None:
        return {}, 202, _NO_STORE
    try:
        record, key = _store().create(pending.app, pending.scopes, source="approval")
    except appkeys.AppKeyError as err:
        log.warning(f"Approved OctoPrint app-key request from {pending.app!r} could not be issued: {err}")
        return {"error": str(err)}, 409, _NO_STORE
    log.info(f"OctoPrint application key {record['id']} delivered to {pending.app!r} at {request.remote_addr}")
    # The only response that ever carries a key: the one successful poll after approval.
    return {"api_key": key}, 200, _NO_STORE


@bp.get("/plugin/appkeys/auth/<app_token>")
def app_appkeys_auth_dialog(app_token: str) -> ResponseReturnValue:
    """OctoPrint's ``auth_dialog`` link: the approval happens on ankerctl's Setup page.

    The token is not carried over (it is the requesting client's secret); without a session the
    page shows ankerctl's sign-in first.
    """
    del app_token
    return redirect(url_for("config.app_root") + "#octoprint-apps")


@bp.post("/plugin/appkeys/decision/<user_token>")
def app_appkeys_decision(user_token: str) -> ResponseReturnValue:
    if not auth.human_session_ok():
        return {"error": "Approving an application needs a signed-in ankerctl session."}, 403
    payload = _json_object()
    if payload is None or not isinstance(payload.get("decision"), bool):
        return {"error": "Expected {'decision': true|false}"}, 400
    approve = payload["decision"]
    if approve and len(_store()) >= appkeys.MAX_KEYS:
        return {"error": f"At most {appkeys.MAX_KEYS} application keys; revoke one first."}, 409
    try:
        _pairing().decide(user_token, approve, payload.get("scopes"), request.remote_addr)
    except appkeys.AppKeyError as err:
        return {"error": str(err)}, 400
    except appkeys.PairingError as err:
        return {"error": str(err)}, err.status
    return "", 204


# --- ankerctl's management routes (Setup -> OctoPrint Apps) ----------------------------------------


@bp.get("/api/octoprint/appkeys")
def app_api_octoprint_appkeys() -> ResponseReturnValue:
    status = _pairing().status()
    if not auth.human_session_ok():
        # The pending requests' user tokens go to the signed-in UI only.
        status["pending"] = [{k: v for k, v in item.items() if k != "user_token"} for item in status["pending"]]
    return (
        {
            "keys": _store().list_public(),
            "max_keys": appkeys.MAX_KEYS,
            "scopes": list(appkeys.SCOPES),
            "default_scopes": list(appkeys.DEFAULT_APPROVAL_SCOPES),
            "pairing": status,
        },
        200,
        _NO_STORE,
    )


@bp.post("/api/octoprint/appkeys")
def app_api_octoprint_appkeys_create() -> ResponseReturnValue:
    payload = _json_object()
    if payload is None:
        return {"error": "Expected a JSON object with 'name' and 'scopes'"}, 400
    if len(_store()) >= appkeys.MAX_KEYS:
        return {"error": f"At most {appkeys.MAX_KEYS} application keys; revoke one first."}, 409
    try:
        record, key = _store().create(payload.get("name"), payload.get("scopes"), source="manual")
    except appkeys.AppKeyError as err:
        return {"error": str(err)}, 400
    # Shown once; the server keeps only a keyed hash.
    return {"key": key, "record": record}, 201, _NO_STORE


@bp.delete("/api/octoprint/appkeys/<key_id>")
def app_api_octoprint_appkeys_revoke(key_id: str) -> ResponseReturnValue:
    if not _store().revoke(key_id):
        return {"error": "No such application key"}, 404
    return "", 204


@bp.post("/api/octoprint/pairing")
def app_api_octoprint_pairing_open() -> ResponseReturnValue:
    if not auth.human_session_ok():
        return {"error": "Opening the pairing window needs a signed-in ankerctl session."}, 403
    expires_in = _pairing().open(request.remote_addr)
    return {"open": True, "expires_in": int(expires_in)}


@bp.delete("/api/octoprint/pairing")
def app_api_octoprint_pairing_close() -> ResponseReturnValue:
    _pairing().close(request.remote_addr)
    return "", 204
