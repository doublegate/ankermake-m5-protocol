"""A switched-off printer (1.13.1): no reconnect loop, no slow timeouts, no repeated dead fetches.

Seen on the reference Pi with the printer off and a browser tab open: the MQTT watchdog
reconnected every 90 s forever (each restart made the page's /ws/mqtt reconnect, and every
reconnect cancelled the back-off), a Z-offset refresh waited for its full timeout, and every
history page fetched eleven expired cloud preview images again and answered 502.
"""

import logging
from types import SimpleNamespace

import pytest
from test_web_helpers_and_api import FakeServices

import web
from web import app


def _mqtt(count, calls):
    return SimpleNamespace(
        _silent_reconnect_count=count,
        reset_reconnect_backoff=lambda: calls.append("reset"),
    )


# --- the viewer reset of the back-off ---------------------------------------------------------


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(web.runtime.time, "monotonic", lambda: now[0])
    web.routes.printer._VIEWER_BACKOFF_RESETS.clear()
    yield now
    web.routes.printer._VIEWER_BACKOFF_RESETS.clear()


def test_a_new_viewer_cancels_the_back_off_once(clock):
    calls = []
    svc = _mqtt(3, calls)
    assert web.routes.printer._reset_backoff_for_new_viewer(svc) is True
    assert calls == ["reset"]


def test_the_pages_own_reconnects_do_not_defeat_the_back_off(clock):
    """Each watchdog restart closes /ws/mqtt and the page reconnects at once: those reconnects
    must not reset the back-off again, or a silent printer is retried every 90 s forever."""
    calls = []
    svc = _mqtt(3, calls)
    web.routes.printer._reset_backoff_for_new_viewer(svc)
    for _ in range(5):
        clock[0] += 91
        svc._silent_reconnect_count = 3
        assert web.routes.printer._reset_backoff_for_new_viewer(svc) is False
    assert calls == ["reset"]
    clock[0] += web.routes.printer._VIEWER_BACKOFF_RESET_INTERVAL_S
    assert web.routes.printer._reset_backoff_for_new_viewer(svc) is True
    assert calls == ["reset", "reset"]


def test_no_reset_before_the_back_off_begins(clock):
    calls = []
    assert web.routes.printer._reset_backoff_for_new_viewer(_mqtt(2, calls)) is False
    assert calls == []


def test_the_reconnect_button_still_resets_every_time():
    client = app.test_client()
    calls = []
    old = (app.svc, app.config.get("login"), app.config.get("api_key"), app.config.get("printer_index"))
    app.config.update(login=True, api_key=None, printer_index=0)
    app.svc = FakeServices()
    app.svc.svcs["mqttqueue"] = _mqtt(5, calls)
    try:
        for _ in range(3):
            assert client.post("/api/mqtt/reconnect").status_code == 200
        assert calls == ["reset"] * 3
    finally:
        app.svc = old[0]
        app.config.update(login=old[1], api_key=old[2], printer_index=old[3])


# --- the watchdog's log level -----------------------------------------------------------------


@pytest.mark.parametrize(
    "count, level",
    [(1, logging.WARNING), (3, logging.WARNING), (4, logging.WARNING), (5, logging.INFO), (12, logging.INFO)],
)
def test_a_long_silence_is_logged_once_loudly_then_quietly(count, level):
    import web.service.mqtt as mqtt_service

    assert mqtt_service._silent_log_level(count) == level


# --- Z-offset refresh while the printer is silent ---------------------------------------------


def _z_offset_refresh(fake_mqtt):
    client = app.test_client()
    old = (app.svc, app.config.get("login"), app.config.get("api_key"), app.config.get("printer_index"))
    app.config.update(login=True, api_key=None, printer_index=0)
    app.svc = FakeServices(mqtt=fake_mqtt)
    try:
        return client.post("/api/printer/z-offset/refresh")
    finally:
        app.svc = old[0]
        app.config.update(login=old[1], api_key=old[2], printer_index=old[3])


def test_z_offset_refresh_answers_at_once_when_the_printer_is_silent():
    asked = []
    fake = SimpleNamespace(_silent_reconnect_count=2, refresh_z_offset=lambda timeout=None: asked.append(timeout))
    resp = _z_offset_refresh(fake)
    assert resp.status_code == 503
    assert "not responding" in resp.get_json()["error"]
    assert asked == []  # no MQTT round trip, no wait


def test_z_offset_refresh_still_asks_a_talking_printer():
    fake = SimpleNamespace(
        _silent_reconnect_count=0,
        refresh_z_offset=lambda timeout=None: {"mm": 0.1, "steps": 10, "seq": 1},
    )
    assert _z_offset_refresh(fake).status_code == 200


# --- expired cloud preview images -------------------------------------------------------------


@pytest.fixture
def dead_previews():
    web.previews._GONE_PREVIEW_URLS.clear()
    yield web.previews._GONE_PREVIEW_URLS
    web.previews._GONE_PREVIEW_URLS.clear()


@pytest.mark.parametrize("code", [403, 404, 410])
def test_an_expired_preview_is_a_remembered_404_not_a_502(monkeypatch, dead_previews, code):
    fetches = []

    def gone(url):
        fetches.append(url)
        raise web.previews.PreviewGone(f"Preview image request failed with HTTP {code}")

    monkeypatch.setattr(web.previews, "_fetch_remote_image", gone)
    url = "https://make-app.example.invalid/preview/1.png"
    with app.test_request_context():
        first = app.make_response(web.previews._proxy_preview_image_response(url))
        second = app.make_response(web.previews._proxy_preview_image_response(url))
    assert first.status_code == second.status_code == 404
    # Remembered on the server only: the local thumbnail URL does not change when a stored
    # file later gets a fresh preview link, so the browser must ask again.
    assert "no-cache" in first.headers.get("Cache-Control", "")
    assert len(fetches) == 1  # the second request never goes out


def test_a_transient_failure_is_still_a_502_and_is_retried(monkeypatch, dead_previews):
    fetches = []

    def flaky(url):
        fetches.append(url)
        raise RuntimeError("Preview image request failed: timed out")

    monkeypatch.setattr(web.previews, "_fetch_remote_image", flaky)
    with app.test_request_context():
        for _ in range(2):
            assert (
                app.make_response(web.previews._proxy_preview_image_response("https://h.example.invalid/p")).status_code
                == 502
            )
    assert len(fetches) == 2


def test_the_gone_list_is_bounded(dead_previews):
    for i in range(web.previews._GONE_PREVIEW_MAX + 50):
        web.previews._remember_gone_preview(f"https://h.example.invalid/{i}")
    assert len(web.previews._GONE_PREVIEW_URLS) == web.previews._GONE_PREVIEW_MAX


def test_http_403_404_410_raise_preview_gone(monkeypatch):
    """_fetch_remote_image itself classifies the permanent answers."""
    from urllib.error import HTTPError

    class Opener:
        def __init__(self, code):
            self.code = code

        def open(self, req, timeout=None):
            raise HTTPError(req.full_url, self.code, "x", {}, None)

    for code, cls in [
        (403, web.previews.PreviewGone),
        (404, web.previews.PreviewGone),
        (410, web.previews.PreviewGone),
        (500, RuntimeError),
    ]:
        monkeypatch.setattr("urllib.request.build_opener", lambda *a, _c=code: Opener(_c))
        monkeypatch.setattr("web.lib.outbound.check_untrusted_url", lambda url, **k: url)
        with pytest.raises(cls) as info:
            web.previews._fetch_remote_image("https://h.example.invalid/p.png")
        assert (type(info.value) is web.previews.PreviewGone) == (code in (403, 404, 410))


# --- config saves leave no temporary file behind ----------------------------------------------


@pytest.mark.parametrize("failing", ["write", "fsync"])
def test_a_failed_config_save_removes_its_temporary_file(tmp_path, monkeypatch, failing):
    """A full disk while saving must not leave a .tmp copy of the configuration behind."""
    import cli.config

    manager = cli.config.BaseConfigManager(SimpleNamespace(user_config_path=tmp_path))
    if failing == "fsync":
        monkeypatch.setattr(cli.config.os, "fsync", lambda fd: (_ for _ in ()).throw(OSError(28, "No space left")))
    else:
        import tempfile

        real = tempfile.NamedTemporaryFile

        def failing_tmp(*a, **k):
            fh = real(*a, **k)
            fh.write = lambda data: (_ for _ in ()).throw(OSError(28, "No space left"))
            return fh

        monkeypatch.setattr(cli.config.tempfile, "NamedTemporaryFile", failing_tmp)
    with pytest.raises(OSError):
        manager.save("default", {"a": 1})
    assert [p.name for p in tmp_path.iterdir()] == []
