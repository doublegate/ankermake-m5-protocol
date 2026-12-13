"""Application keys, scopes and the pairing flow of the OctoPrint-compatible API (ADR 0014).

T-09.2-05 (store, credentials, scopes, 403 on the layer) and T-09.2-06 (the app-key flow).
"""

import io
import json
import logging
import os
import stat
import time

import pytest

import cli.redact
import web
import web.appkeys
import web.auth

ADMIN_KEY = "admin-key-0123456789abcdef0123456789"


class FakeMqtt:
    def __init__(self):
        self.last_message_time = time.time()
        self.is_printing = False
        self.has_pending_print_start = False
        self.is_preparing_print = False

    def get_state(self):
        return {"temperature": {"nozzle": 20, "bed": 20}}


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def store(tmp_path):
    return web.appkeys.AppKeyStore(tmp_path / "octoprint_app_keys.json", "s" * 43)


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def client(monkeypatch, store, clock):
    monkeypatch.setitem(web.app.config, "api_key", ADMIN_KEY)
    monkeypatch.setitem(web.app.config, "login", True)
    monkeypatch.setattr(web.app, "appkeys", store, raising=False)
    monkeypatch.setattr(web.app, "pairing", web.appkeys.Pairing(clock=clock))
    monkeypatch.setattr(web.runtime, "get_mqtt_service", lambda *_: FakeMqtt())
    web.auth._KEY_FAILURES.clear()
    yield web.app.test_client()
    web.auth._KEY_FAILURES.clear()


def _sign_in(client):
    with client.session_transaction() as sess:
        sess["authenticated"] = True
        sess["api_key_fp"] = web.auth._api_key_fingerprint(ADMIN_KEY)


def _key(store, *scopes):
    return store.create("Test app", list(scopes) or ["read"], source="manual")[1]


# --- the store ------------------------------------------------------------------------------------


def test_the_store_keeps_only_a_keyed_hash_in_a_0600_file(store, tmp_path):
    record, key = store.create("OrcaSlicer", ["files"], source="manual")
    path = tmp_path / "octoprint_app_keys.json"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    text = path.read_text()
    assert key not in text
    assert record["scopes"] == ["read", "files"]  # read is always included
    assert "hash" not in record
    stored = json.loads(text)["keys"][0]
    assert stored["hash"] != key and len(stored["hash"]) == 64
    assert store.lookup(key)["id"] == record["id"]
    assert store.lookup(key + "x") is None


def test_a_copied_store_is_useless_without_its_secret(store, tmp_path):
    _, key = store.create("app", ["read"], source="manual")
    other = web.appkeys.AppKeyStore(tmp_path / "octoprint_app_keys.json", "another-secret")
    assert other.lookup(key) is None


def test_keys_survive_a_restart_and_revoking_removes_them(store, tmp_path):
    record, key = store.create("app", ["read"], source="manual")
    reopened = web.appkeys.AppKeyStore(tmp_path / "octoprint_app_keys.json", "s" * 43)
    assert reopened.lookup(key)["id"] == record["id"]
    assert reopened.revoke(record["id"]) is True
    assert reopened.revoke(record["id"]) is False
    assert web.appkeys.AppKeyStore(tmp_path / "octoprint_app_keys.json", "s" * 43).lookup(key) is None


def test_at_most_32_keys(store):
    for i in range(web.appkeys.MAX_KEYS):
        store.create(f"app {i}", ["read"], source="manual")
    with pytest.raises(web.appkeys.AppKeyError):
        store.create("one too many", ["read"], source="manual")


@pytest.mark.parametrize("scopes", [["admin"], "read", [1], ["read", "everything"]])
def test_unknown_scopes_are_refused(store, scopes):
    with pytest.raises(web.appkeys.AppKeyError):
        store.create("app", scopes, source="manual")


def test_a_damaged_store_validates_nothing(tmp_path, caplog):
    path = tmp_path / "octoprint_app_keys.json"
    path.write_text("{not json")
    assert web.appkeys.AppKeyStore(path, "secret").lookup("anything") is None
    assert "could not be read" in caplog.text


# --- credentials on the compatibility layer ---------------------------------------------------------


def test_missing_credentials_answer_403_on_the_layer_and_401_natively(client):
    resp = client.get("/api/printer")
    assert resp.status_code == 403 and resp.is_json
    assert client.get("/api/job").status_code == 403
    assert client.get("/api/printers").status_code == 401  # native routes keep 401


def test_the_admin_key_works_in_x_api_key_and_bearer(client):
    assert client.get("/api/printer", headers={"X-Api-Key": ADMIN_KEY}).status_code == 200
    assert client.get("/api/printer", headers={"Authorization": f"Bearer {ADMIN_KEY}"}).status_code == 200


def test_two_different_keys_are_refused(client, store):
    key = _key(store)
    resp = client.get("/api/printer", headers={"X-Api-Key": ADMIN_KEY, "Authorization": f"Bearer {key}"})
    assert resp.status_code == 403


def test_basic_authentication_is_ignored(client):
    basic = {"Authorization": "Basic dXNlcjpwYXNz"}
    assert client.get("/api/printer", headers=basic).status_code == 403
    assert client.get("/api/printer", headers={**basic, "X-Api-Key": ADMIN_KEY}).status_code == 200
    assert not any(web.auth._KEY_FAILURES.values())  # a Basic header is not a failed key


def test_wrong_keys_count_toward_the_lockout(client):
    for _ in range(web.auth._KEY_FAILURE_LIMIT):
        assert client.get("/api/printer", headers={"X-Api-Key": "wrong"}).status_code == 403
    resp = client.get("/api/printer", headers={"X-Api-Key": ADMIN_KEY})
    assert resp.status_code == 429 and resp.headers["Retry-After"]


def test_an_application_key_reads_the_layer(client, store):
    key = _key(store, "read")
    assert client.get("/api/printer", headers={"X-Api-Key": key}).status_code == 200
    assert client.get("/api/job", headers={"Authorization": f"Bearer {key}"}).status_code == 200
    assert client.get("/api/job", query_string={"apikey": key}).status_code == 200


def test_an_application_key_is_worthless_off_the_layer(client, store):
    key = _key(store, "read", "files", "control")
    assert client.get("/api/printers", headers={"X-Api-Key": key}).status_code == 401
    assert client.get("/api/health/details", headers={"X-Api-Key": key}).status_code == 401
    assert client.post("/api/printer/gcode", headers={"X-Api-Key": key}, json={"gcode": "M115"}).status_code == 401
    assert client.get("/metrics", query_string={"apikey": key}).status_code == 401


def test_an_application_key_never_signs_in(client, store):
    key = _key(store, "read", "files", "control")
    client.get("/", query_string={"apikey": key})
    client.get("/api/printer", headers={"X-Api-Key": key})
    with client.session_transaction() as sess:
        assert not sess.get("authenticated")


def test_a_revoked_key_is_refused(client, store):
    record, key = store.create("app", ["read"], source="manual")
    assert client.get("/api/printer", headers={"X-Api-Key": key}).status_code == 200
    store.revoke(record["id"])
    assert client.get("/api/printer", headers={"X-Api-Key": key}).status_code == 403


def test_a_key_in_the_url_does_not_authorize_writes(client, store):
    resp = client.post("/api/files/local", query_string={"apikey": ADMIN_KEY}, data={"print": "false"})
    assert resp.status_code == 403
    assert "X-Api-Key" in resp.get_json()["error"]


def test_upload_scopes(client, store):
    reader = _key(store, "read")
    uploader = _key(store, "files")
    printer = _key(store, "files", "control")
    # No file part: a request that passes authentication ends at 400 in the view.
    assert client.post("/api/files/local", headers={"X-Api-Key": reader}, data={}).status_code == 403
    assert client.post("/api/files/local", headers={"X-Api-Key": uploader}, data={}).status_code == 400
    resp = client.post("/api/files/local", headers={"X-Api-Key": uploader}, data={"print": "true"})
    assert resp.status_code == 403 and "control" in resp.get_json()["error"]
    assert client.post("/api/files/local", headers={"X-Api-Key": printer}, data={"print": "true"}).status_code == 400


def test_a_signed_in_session_reaches_the_layer(client):
    _sign_in(client)
    assert client.get("/api/printer").status_code == 200


def test_the_version_banner_stays_public(client):
    assert client.get("/api/version").status_code == 200
    assert client.get("/api/version", headers={"X-Api-Key": "wrong"}).status_code == 200


def test_last_use_is_recorded_and_a_new_address_logged(client, store, caplog):
    caplog.set_level(logging.INFO, logger="web")
    record, key = store.create("app", ["read"], source="manual")
    client.get("/api/printer", headers={"X-Api-Key": key}, environ_base={"REMOTE_ADDR": "192.0.2.7"})
    listed = store.list_public()[0]
    assert listed["last_address"] == "192.0.2.7" and listed["last_used"]
    assert f"{record['id']}" in caplog.text and "new address 192.0.2.7" in caplog.text


# --- pairing ------------------------------------------------------------------------------------


def _open_window(client):
    _sign_in(client)
    resp = client.post("/api/octoprint/pairing")
    assert resp.status_code == 200 and resp.get_json()["open"] is True


def _request_key(client, app="Home Assistant", addr="192.0.2.10"):
    return client.post("/plugin/appkeys/request", json={"app": app, "user": "me"}, environ_base={"REMOTE_ADDR": addr})


def test_probe_answers_only_inside_the_window(client):
    assert client.get("/plugin/appkeys/probe").status_code == 404
    _open_window(client)
    assert client.get("/plugin/appkeys/probe").status_code == 204


def test_a_request_outside_the_window_is_refused_and_counted(client):
    resp = _request_key(client)
    assert resp.status_code == 403
    assert any(web.auth._KEY_FAILURES.values())


def test_the_full_flow_issues_one_key_after_approval(client, store, clock):
    _open_window(client)
    other = client.application.test_client()  # the requesting app: no session
    resp = _request_key(other)
    assert resp.status_code == 201
    body = resp.get_json()
    token = body["app_token"]
    assert resp.headers["Location"].endswith(f"/plugin/appkeys/request/{token}")
    assert body["auth_dialog"].endswith(f"/plugin/appkeys/auth/{token}")
    assert other.get(f"/plugin/appkeys/request/{token}").status_code == 202

    pending = client.get("/api/octoprint/appkeys").get_json()["pairing"]["pending"]
    assert [p["app"] for p in pending] == ["Home Assistant"]
    assert token not in json.dumps(pending)  # the client's token is not shown to the UI either
    user_token = pending[0]["user_token"]
    assert client.post(f"/plugin/appkeys/decision/{user_token}", json={"decision": True}).status_code == 204

    resp = other.get(f"/plugin/appkeys/request/{token}")
    assert resp.status_code == 200
    key = resp.get_json()["api_key"]
    assert resp.headers["Cache-Control"] == "no-store"
    assert other.get(f"/plugin/appkeys/request/{token}").status_code == 404  # delivered once
    assert store.lookup(key)["scopes"] == ["read", "files"]  # the approval default
    assert other.get("/api/printer", headers={"X-Api-Key": key}).status_code == 200
    # One key per window: it closed with the approval.
    assert client.get("/plugin/appkeys/probe").status_code == 404


def test_the_approver_picks_the_scopes(client, store):
    _open_window(client)
    token = _request_key(client).get_json()["app_token"]
    user_token = client.get("/api/octoprint/appkeys").get_json()["pairing"]["pending"][0]["user_token"]
    resp = client.post(f"/plugin/appkeys/decision/{user_token}", json={"decision": True, "scopes": ["control"]})
    assert resp.status_code == 204
    key = client.get(f"/plugin/appkeys/request/{token}").get_json()["api_key"]
    assert store.lookup(key)["scopes"] == ["read", "control"]


def test_a_denied_request_gets_nothing(client, store):
    _open_window(client)
    token = _request_key(client).get_json()["app_token"]
    user_token = client.get("/api/octoprint/appkeys").get_json()["pairing"]["pending"][0]["user_token"]
    assert client.post(f"/plugin/appkeys/decision/{user_token}", json={"decision": False}).status_code == 204
    assert client.get(f"/plugin/appkeys/request/{token}").status_code == 404
    assert len(store) == 0


def test_no_key_without_a_decision(client, store, clock):
    _open_window(client)
    token = _request_key(client).get_json()["app_token"]
    for _ in range(100):
        clock.now += 1
        assert client.get(f"/plugin/appkeys/request/{token}").status_code in (202, 404)
    assert len(store) == 0


def test_the_decision_needs_a_signed_in_session(client):
    _open_window(client)
    _request_key(client)
    user_token = client.get("/api/octoprint/appkeys").get_json()["pairing"]["pending"][0]["user_token"]
    stranger = client.application.test_client()
    assert stranger.post(f"/plugin/appkeys/decision/{user_token}", json={"decision": True}).status_code == 403
    # The admin key in a header is not a person in a browser.
    resp = stranger.post(
        f"/plugin/appkeys/decision/{user_token}", json={"decision": True}, headers={"X-Api-Key": ADMIN_KEY}
    )
    assert resp.status_code == 403
    # Even with the session, a header key is refused, and so is another origin.
    resp = client.post(
        f"/plugin/appkeys/decision/{user_token}", json={"decision": True}, headers={"X-Api-Key": ADMIN_KEY}
    )
    assert resp.status_code == 403
    resp = client.post(
        f"/plugin/appkeys/decision/{user_token}",
        json={"decision": True},
        headers={"Origin": "https://evil.example"},
    )
    assert resp.status_code == 403
    assert len(web.app.appkeys) == 0


def test_opening_the_window_needs_a_session(client):
    assert client.post("/api/octoprint/pairing").status_code == 401
    assert client.post("/api/octoprint/pairing", headers={"X-Api-Key": ADMIN_KEY}).status_code == 403


def test_the_window_closes_after_five_minutes(client, clock):
    _open_window(client)
    clock.now += web.appkeys.PAIRING_WINDOW_SEC + 1
    assert client.get("/plugin/appkeys/probe").status_code == 404
    assert _request_key(client).status_code == 403


def test_an_unpolled_request_expires_after_five_seconds(client, clock):
    _open_window(client)
    token = _request_key(client).get_json()["app_token"]
    clock.now += 6
    assert client.get(f"/plugin/appkeys/request/{token}").status_code == 404
    assert client.get("/api/octoprint/appkeys").get_json()["pairing"]["pending"] == []


def test_request_limits(client, clock):
    _open_window(client)
    assert _request_key(client, addr="192.0.2.1").status_code == 201
    resp = _request_key(client, addr="192.0.2.1")  # same address within 10 s
    assert resp.status_code == 429 and resp.headers["Retry-After"]
    assert _request_key(client, addr="192.0.2.2").status_code == 201
    assert _request_key(client, addr="192.0.2.3").status_code == 201
    assert _request_key(client, addr="192.0.2.4").status_code == 429  # at most 3 pending
    big = client.post("/plugin/appkeys/request", data=json.dumps({"app": "x" * 5000}), content_type="application/json")
    assert big.status_code == 413
    assert client.post("/plugin/appkeys/request", json=["app"]).status_code == 400


def test_unknown_poll_tokens_count_toward_the_lockout(client):
    for _ in range(web.auth._KEY_FAILURE_LIMIT):
        assert client.get("/plugin/appkeys/request/guess").status_code == 404
    assert client.get("/plugin/appkeys/request/guess").status_code == 429


def test_the_auth_dialog_leads_to_the_setup_page_without_the_token(client):
    resp = client.get("/plugin/appkeys/auth/sometoken")
    assert resp.status_code == 302
    assert "sometoken" not in resp.headers["Location"]
    assert resp.headers["Location"].endswith("#octoprint-apps")


# --- management -----------------------------------------------------------------------------------


def test_manual_keys_are_shown_once(client, store):
    resp = client.post("/api/octoprint/appkeys", headers={"X-Api-Key": ADMIN_KEY}, json={"name": "OrcaSlicer"})
    assert resp.status_code == 201
    key = resp.get_json()["key"]
    listing = client.get("/api/octoprint/appkeys", headers={"X-Api-Key": ADMIN_KEY}).get_json()
    assert key not in json.dumps(listing)
    assert "hash" not in json.dumps(listing)
    key_id = listing["keys"][0]["id"]
    assert listing["keys"][0]["scopes"] == ["read", "files"]
    assert client.delete(f"/api/octoprint/appkeys/{key_id}", headers={"X-Api-Key": ADMIN_KEY}).status_code == 204
    assert client.delete(f"/api/octoprint/appkeys/{key_id}", headers={"X-Api-Key": ADMIN_KEY}).status_code == 404
    assert store.lookup(key) is None


def test_management_needs_the_admin_credential(client, store):
    key = _key(store, "read", "files", "control")
    assert client.get("/api/octoprint/appkeys", headers={"X-Api-Key": key}).status_code == 401
    assert client.post("/api/octoprint/appkeys", headers={"X-Api-Key": key}, json={"name": "x"}).status_code == 401


def test_the_listing_hides_user_tokens_from_header_clients(client):
    _open_window(client)
    _request_key(client)
    listing = client.application.test_client().get("/api/octoprint/appkeys", headers={"X-Api-Key": ADMIN_KEY})
    pending = listing.get_json()["pairing"]["pending"]
    assert pending and all("user_token" not in item for item in pending)


def test_no_key_reaches_the_log(client, store, caplog):
    caplog.set_level(logging.DEBUG)
    resp = client.post("/api/octoprint/appkeys", headers={"X-Api-Key": ADMIN_KEY}, json={"name": "a", "scopes": []})
    manual = resp.get_json()["key"]
    _open_window(client)
    token = _request_key(client).get_json()["app_token"]
    user_token = client.get("/api/octoprint/appkeys").get_json()["pairing"]["pending"][0]["user_token"]
    client.post(f"/plugin/appkeys/decision/{user_token}", json={"decision": True})
    paired = client.get(f"/plugin/appkeys/request/{token}").get_json()["api_key"]
    client.get("/api/printer", headers={"X-Api-Key": paired})
    for secret in (manual, paired, token, user_token):
        assert secret not in caplog.text


@pytest.mark.parametrize(
    "line",
    [
        'GET /plugin/appkeys/request/SECRETTOKEN HTTP/1.1" 202',
        "GET /plugin/appkeys/auth/SECRETTOKEN?x=1",
        "POST /plugin/appkeys/decision/SECRETTOKEN",
        "GET /webcam/?action=stream&token=SECRETTOKEN HTTP/1.1",
        "Authorization: Bearer SECRETTOKEN",
    ],
)
def test_the_new_tokens_are_redacted(line):
    assert "SECRETTOKEN" not in cli.redact.redact(line)


def test_a_proxys_basic_header_does_not_hide_the_session(client):
    """Behind Caddy's basic auth the browser sends Authorization: Basic beside its cookie."""
    _sign_in(client)
    basic = {"Authorization": "Basic dXNlcjpwYXNz"}
    assert client.post("/api/octoprint/pairing", headers=basic).status_code == 200
    _request_key(client)
    pending = client.get("/api/octoprint/appkeys", headers=basic).get_json()["pairing"]["pending"]
    assert pending and "user_token" in pending[0]
    resp = client.post(f"/plugin/appkeys/decision/{pending[0]['user_token']}", json={"decision": False}, headers=basic)
    assert resp.status_code == 204
    # A Bearer key is still not a person.
    bearer = {"Authorization": f"Bearer {ADMIN_KEY}"}
    assert client.post("/api/octoprint/pairing", headers=bearer).status_code == 403


def test_the_request_body_cap_holds_without_a_content_length(client):
    """A chunked body has no Content-Length; the 4 KB cap must still apply while reading."""
    _open_window(client)

    body = b'{"app": "' + b"x" * 65536 + b'"}'
    resp = client.post(
        "/plugin/appkeys/request",
        input_stream=io.BytesIO(body),
        headers={"Content-Type": "application/json", "Transfer-Encoding": "chunked"},
        # What gunicorn sets for a chunked body; without it Werkzeug reads nothing at all.
        environ_overrides={"wsgi.input_terminated": True},
    )
    assert resp.status_code == 413


def test_a_closed_window_refuses_before_reading_the_body(client):
    resp = client.post("/plugin/appkeys/request", data="not json", content_type="application/json")
    assert resp.status_code == 403


def test_a_poll_racing_an_approval_issues_no_second_key(clock):
    """poll() hands out a snapshot: an approval landing after it must not turn that poll into a
    delivery, or the next poll would deliver a second key."""
    pairing = web.appkeys.Pairing(clock=clock)
    pairing.open("192.0.2.1")
    req = pairing.request("Cura", None, "192.0.2.2", "ua")
    polled = pairing.poll(req.app_token)
    pairing.decide(req.user_token, True, ["read"], "192.0.2.1")
    assert polled.scopes is None  # still pending as far as that poll is concerned
    delivered = pairing.poll(req.app_token)
    assert delivered is not None and delivered.scopes == ("read",)
    assert pairing.poll(req.app_token) is None
