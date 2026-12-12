"""Static assets need no API key, even when one is configured (pinned for T-07.6-02).

Every other request path through auth._check_api_key is covered by the security tests; this is
the one early exit they did not reach.
"""

from test_security_validation import _install_security_state, _restore_security_state

from web import app


def test_static_assets_are_served_without_the_api_key(tmp_path):
    state = _install_security_state(tmp_path)
    try:
        client = app.test_client()
        asset = client.get("/static/ankersrv.css")
        page = client.get("/api/history")
    finally:
        _restore_security_state(*state)
    assert asset.status_code == 200
    asset.close()
    assert page.status_code == 401
