"""The internal /video token is single-use and short-lived (sprint 2.9, T-02.9-02).

ffmpeg gets it on its command line (-headers), which any local user can read in
/proc/<pid>/cmdline. A per-process token that lasted as long as ankerctl let such a user open
/video at will; a token that is spent by ffmpeg's own (single) connection is worth nothing by
the time it can be read.
"""

import pytest

import web
from web import app

H = web._INTERNAL_VIDEO_HEADER


def _token():
    return web._internal_video_header().split(": ", 1)[1].strip()


def _check(token):
    with app.test_request_context(headers={H: token} if token else {}):
        return web._is_internal_video_request()


@pytest.fixture(autouse=True)
def fresh_tokens():
    web._INTERNAL_VIDEO_TOKENS.clear()
    yield
    web._INTERNAL_VIDEO_TOKENS.clear()


def test_each_reader_gets_its_own_token():
    assert _token() != _token()


def test_a_token_opens_video_once():
    token = _token()
    assert _check(token) is True
    assert _check(token) is False


def test_an_expired_token_is_refused(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(web.time, "monotonic", lambda: now[0])
    token = _token()
    now[0] += web._INTERNAL_VIDEO_TOKEN_TTL_S + 1
    assert _check(token) is False


def test_repeated_checks_within_one_request_agree():
    token = _token()
    with app.test_request_context(headers={H: token}):
        assert web._is_internal_video_request() is True
        assert web._is_internal_video_request() is True


def test_unknown_or_missing_tokens_are_refused():
    _token()
    assert _check("not-a-token") is False
    assert _check(None) is False


def test_unused_tokens_do_not_pile_up(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(web.time, "monotonic", lambda: now[0])
    for _ in range(50):
        _token()
    now[0] += web._INTERNAL_VIDEO_TOKEN_TTL_S + 1
    _token()
    assert len(web._INTERNAL_VIDEO_TOKENS) == 1
    for _ in range(web._INTERNAL_VIDEO_TOKENS_MAX + 20):
        _token()
    assert len(web._INTERNAL_VIDEO_TOKENS) <= web._INTERNAL_VIDEO_TOKENS_MAX
