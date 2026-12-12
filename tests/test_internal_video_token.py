"""The internal /video token is single-use and short-lived (sprint 2.9, T-02.9-02).

ffmpeg gets it on its command line (-headers), which any local user can read in
/proc/<pid>/cmdline. A per-process token that lasted as long as ankerctl let such a user open
/video at will; a token that is spent by ffmpeg's own (single) connection is worth nothing by
the time it can be read.
"""

import pytest

import web
from web import app

H = web.auth._INTERNAL_VIDEO_HEADER


def _token():
    return web.auth._internal_video_header().split(": ", 1)[1].strip()


def _check(token):
    with app.test_request_context(headers={H: token} if token else {}):
        return web.auth._is_internal_video_request()


@pytest.fixture(autouse=True)
def fresh_tokens():
    web.auth._INTERNAL_VIDEO_TOKENS.clear()
    yield
    web.auth._INTERNAL_VIDEO_TOKENS.clear()


def test_each_reader_gets_its_own_token():
    assert _token() != _token()


def test_a_token_opens_video_once():
    token = _token()
    assert _check(token) is True
    assert _check(token) is False


def test_an_expired_token_is_refused(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(web.runtime.time, "monotonic", lambda: now[0])
    token = _token()
    now[0] += web.auth._INTERNAL_VIDEO_TOKEN_TTL_S + 1
    assert _check(token) is False


def test_repeated_checks_within_one_request_agree():
    token = _token()
    with app.test_request_context(headers={H: token}):
        assert web.auth._is_internal_video_request() is True
        assert web.auth._is_internal_video_request() is True


def test_unknown_or_missing_tokens_are_refused():
    _token()
    assert _check("not-a-token") is False
    assert _check(None) is False


def test_unused_tokens_do_not_pile_up(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(web.runtime.time, "monotonic", lambda: now[0])
    for _ in range(50):
        _token()
    now[0] += web.auth._INTERNAL_VIDEO_TOKEN_TTL_S + 1
    _token()
    assert len(web.auth._INTERNAL_VIDEO_TOKENS) == 1
    for _ in range(web.auth._INTERNAL_VIDEO_TOKENS_MAX + 20):
        _token()
    assert len(web.auth._INTERNAL_VIDEO_TOKENS) <= web.auth._INTERNAL_VIDEO_TOKENS_MAX


def test_each_ffmpeg_snapshot_attempt_gets_its_own_token(tmp_path, monkeypatch):
    """_run_ffmpeg_snapshot() tries twice (with and without "-f h264"); a single-use token reused
    for the second attempt was already spent, so that attempt got a 401."""
    import subprocess

    import web.camera

    seen = []

    def fake_run(cmd, **kw):
        token = cmd[cmd.index("-headers") + 1].split(": ", 1)[1].strip()
        with app.test_request_context(headers={H: token}):
            seen.append(web.auth._is_internal_video_request())
        if len(seen) == 2:
            (tmp_path / "out.jpg").write_bytes(b"jpeg")
            return subprocess.CompletedProcess(cmd, 0, b"", b"")
        return subprocess.CompletedProcess(cmd, 1, b"", b"first attempt fails")

    monkeypatch.setattr(web.camera.subprocess, "run", fake_run)
    web.camera.capture_camera_snapshot_to_file(
        {"source": "printer", "effective_source": "printer", "printer_index": 0},
        "ffmpeg",
        str(tmp_path / "out.jpg"),
        host="127.0.0.1",
        port=4470,
        timeout=5,
        extra_headers=web.auth._internal_video_header,
    )
    assert seen == [True, True]


def test_the_token_header_is_redacted_from_logs():
    """A command line or error that echoes ffmpeg's -headers never shows the token (T-02.9-02)."""
    from cli.redact import redact

    header = web.auth._internal_video_header()
    token = header.split(": ", 1)[1].strip()
    text = f"ffmpeg -headers '{header.strip()}' -i http://127.0.0.1:4470/video failed"
    assert token not in redact(text)
    assert "X-Ankerctl-Internal-Video: REDACTED" in redact(text)
    # Header names are case-insensitive: lower only the name, so the token is unchanged.
    lowered = header.replace(H, H.lower())
    assert token in lowered and token not in redact(lowered)
