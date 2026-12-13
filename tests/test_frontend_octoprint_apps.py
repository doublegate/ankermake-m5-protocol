"""Setup -> OctoPrint apps (T-09.2-05/06): the pane, its module and the CSP rules it keeps."""

import json
import re
from pathlib import Path

from _frontend_js import module_url, run_module, source

SETUP_HTML = Path(__file__).resolve().parent.parent / "static" / "tabs" / "setup.html"


def _pane():
    html = SETUP_HTML.read_text(encoding="utf-8")
    start = html.index('id="setup-octoprint-pane"')
    return html[start : html.index('id="setup-mqtt-pane"')]


def test_the_pane_has_the_controls_the_module_binds():
    pane = _pane()
    for element_id in (
        "octoprint-pairing-open",
        "octoprint-pairing-close",
        "octoprint-pairing-status",
        "octoprint-pairing-pending",
        "octoprint-key-form",
        "octoprint-key-value",
        "octoprint-key-copy",
        "octoprint-keys-body",
        "octoprint-keys-empty",
    ):
        assert f'id="{element_id}"' in pane, element_id
        assert element_id in source("tabs/octoprint-apps.js"), element_id


def test_no_inline_handlers_and_no_html_from_the_network():
    """The CSP blocks inline handlers; app names and User-Agents come from the network."""
    assert not re.search(r"\son[a-z]+=", _pane())
    js = source("tabs/octoprint-apps.js")
    assert "innerHTML" not in js and "insertAdjacentHTML" not in js


def test_main_starts_the_module():
    assert 'from "./tabs/octoprint-apps.js"' in source("main.js")
    assert "initOctoprintApps();" in source("main.js")


def _status(pairing):
    script = f"""
import {{ pairingStatusText }} from {json.dumps(module_url("tabs/octoprint-apps.js"))};
console.log(JSON.stringify(pairingStatusText({json.dumps(pairing)})));
"""
    return json.loads(run_module(script))


def test_status_text():
    assert _status({"open": False, "expires_in": 0, "pending": []}) == "Pairing is closed."
    assert _status({"open": True, "expires_in": 125, "pending": []}).startswith("Pairing is open (2:05 left). Start")
    assert "Approve or deny" in _status({"open": True, "expires_in": 59, "pending": [{"app": "x"}]})


def _scopes(saved, token, defaults):
    script = f"""
import {{ scopesFor }} from {json.dumps(module_url("tabs/octoprint-apps.js"))};
const saved = new Map(Object.entries({json.dumps(saved)}));
console.log(JSON.stringify(scopesFor(saved, {json.dumps(token)}, {json.dumps(defaults)})));
"""
    return json.loads(run_module(script))


def test_the_approvers_choice_survives_a_refresh():
    """The pending cards are rebuilt every 2 s; a changed scope selection must not reset."""
    assert _scopes({}, "t1", ["read", "files"]) == ["read", "files"]
    assert _scopes({"t1": ["read", "control"]}, "t1", ["read", "files"]) == ["read", "control"]
    assert _scopes({"t1": []}, "t1", ["read", "files"]) == ["read"]
    assert _scopes({"t2": ["control"]}, "t1", ["read", "files"]) == ["read", "files"]
