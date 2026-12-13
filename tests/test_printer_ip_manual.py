"""POST /api/printers/ip: set the active printer's IPv4 address by hand.

When the LAN search cannot reach the printer (for example a printer on a separate access point),
Setup lets the operator type the address.  It goes through the same ``persist_printer_ip`` path as
the search, is IPv4 only (the PPPP sockets are AF_INET), and is protected like every other Setup
POST route: authentication and the same-origin check for cookie sessions.
"""

import pytest
from test_security_validation import (
    API_KEY,
    _auth_headers,
    _install_security_state,
    _restore_security_state,
)

from web import app

ROUTE = "/api/printers/ip"


@pytest.fixture
def state(tmp_path):
    saved = _install_security_state(tmp_path)
    try:
        yield app.config["config"].cfg
    finally:
        _restore_security_state(*saved)


def _post(payload, headers=None, client=None):
    client = client or app.test_client()
    return client.post(ROUTE, json=payload, headers=headers if headers is not None else _auth_headers())


def test_sets_the_active_printer_ip(state):
    response = _post({"ip_addr": " 10.207.0.11 "})

    assert response.status_code == 200
    assert response.get_json() == {
        "status": "ok",
        "active_printer": {
            "name": "Printer",
            "duid": "duid-SN1",
            "ip_addr": "10.207.0.11",
            "updated": True,
        },
    }
    assert state.printers[0].ip_addr == "10.207.0.11"


def test_updates_the_active_printer_not_the_first(state):
    from test_security_validation import _printer

    state.printers.append(_printer(sn="SN2", name="Second"))
    app.config["printer_index"] = 1

    response = _post({"ip_addr": "198.51.100.7"})

    assert response.status_code == 200
    assert response.get_json()["active_printer"]["duid"] == "duid-SN2"
    assert state.printers[1].ip_addr == "198.51.100.7"
    assert state.printers[0].ip_addr == "192.168.1.10"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"ip_addr": ""},
        {"ip_addr": "   "},
        {"ip_addr": None},
        {"ip_addr": 167772171},
        {"ip_addr": ["10.207.0.11"]},
        {"ip_addr": "printer.lan"},
        {"ip_addr": "localhost"},
        {"ip_addr": "2001:db8::1"},
        {"ip_addr": "::ffff:10.207.0.11"},
        {"ip_addr": "10.207.0"},
        {"ip_addr": "10.207.0.11.5"},
        {"ip_addr": "10.207.0.256"},
        {"ip_addr": "010.207.0.11"},
        {"ip_addr": "10.207.0.11/24"},
        {"ip_addr": "10.207.0.11:32108"},
        {"ip_addr": "10.207.0.11 10.207.0.12"},
        {"ip_addr": "0.0.0.0"},
        {"ip_addr": "255.255.255.255"},
        {"ip_addr": "224.0.0.1"},
        {"ip_addr": "127.0.0.1"},
        {"ip_addr": "<script>alert(1)</script>"},
        {"ip_addr": "1" * 5000},
        ["10.207.0.11"],
        "10.207.0.11",
    ],
)
def test_rejects_anything_but_a_unicast_ipv4_address(state, payload):
    response = _post(payload)

    assert response.status_code == 400
    assert "error" in response.get_json()
    assert state.printers[0].ip_addr == "192.168.1.10"


def test_error_message_does_not_echo_the_input(state):
    response = _post({"ip_addr": "<img src=x onerror=alert(1)>"})

    assert response.status_code == 400
    assert "<img" not in response.get_data(as_text=True)


def test_requires_authentication(state):
    response = _post({"ip_addr": "10.207.0.11"}, headers={})

    assert response.status_code == 401
    assert state.printers[0].ip_addr == "192.168.1.10"


def test_cookie_session_from_a_sibling_origin_is_refused(state):
    client = app.test_client()
    client.get(f"/?apikey={API_KEY}")  # signs the browser session in

    refused = _post(
        {"ip_addr": "10.207.0.11"},
        headers={"Origin": "https://other-host.example-tailnet.ts.net"},
        client=client,
    )
    assert refused.status_code == 403
    assert state.printers[0].ip_addr == "192.168.1.10"

    allowed = _post({"ip_addr": "10.207.0.11"}, headers={"Origin": "http://localhost"}, client=client)
    assert allowed.status_code == 200
    assert state.printers[0].ip_addr == "10.207.0.11"


def test_cross_origin_post_refused_even_without_an_api_key(state):
    app.config["api_key"] = None

    response = _post({"ip_addr": "10.207.0.11"}, headers={"Origin": "https://evil.example"})

    assert response.status_code == 403
    assert state.printers[0].ip_addr == "192.168.1.10"


def test_no_printers_configured(state):
    state.printers.clear()

    response = _post({"ip_addr": "10.207.0.11"})

    assert response.status_code == 400
    assert response.get_json()["error"] == "No printers configured"


def test_reports_a_failed_save(state, monkeypatch):
    monkeypatch.setattr("cli.pppp.persist_printer_ip", lambda *args, **kwargs: False)

    response = _post({"ip_addr": "10.207.0.11"})

    assert response.status_code == 500
    assert "error" in response.get_json()


def test_setup_page_has_the_form_without_inline_script(state):
    page = app.test_client().get("/", headers=_auth_headers())

    assert page.status_code == 200
    html = page.get_data(as_text=True)
    start = html.index('id="printer-ip-form"')
    form = html[start : html.index("</form>", start)]
    assert 'id="printer-ip-input"' in form
    assert "on" + "submit" not in form.lower() and "on" + "click" not in form.lower()


def test_setup_script_posts_the_form_as_json():
    from _frontend_js import source

    script = source("tabs/setup.js")
    assert '$("#printer-ip-form").on("submit"' in script
    assert 'apiFetch("/api/printers/ip", { method: "POST", json: { ip_addr: ipAddr } })' in script


def test_active_index_out_of_range(state):
    app.config["printer_index"] = 5

    response = _post({"ip_addr": "10.207.0.11"})

    assert response.status_code == 400
    assert response.get_json()["error"] == "No active printer"
    assert state.printers[0].ip_addr == "192.168.1.10"
