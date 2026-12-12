"""The production web server and signal handling (T-07.1-01, T-07.1-02; web/server.py).

The unit tests pin the server selection and gunicorn's settings. The process tests start real
servers and send real signals: SIGTERM must stop the services and exit 0 (it used to kill the
development server outright), and gunicorn must carry flask-sock websockets and still exit
promptly while one is open.
"""

import contextlib
import hashlib
import os
import signal
import socket
import subprocess
import sys
import textwrap
import threading
import time
import urllib.request
from pathlib import Path

import pytest

import web
from web import server as web_server

ROOT = Path(__file__).resolve().parents[1]
POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
NEEDS_GUNICORN = pytest.mark.skipif(not web_server.gunicorn_available(), reason="gunicorn is not installed")


# --- selection and settings ------------------------------------------------------------------


def test_auto_prefers_gunicorn_where_available(monkeypatch):
    monkeypatch.setattr(web_server, "gunicorn_available", lambda: True)
    assert web_server.resolve_server("auto") == "gunicorn"
    assert web_server.resolve_server("AUTO") == "gunicorn"
    monkeypatch.setattr(web_server, "gunicorn_available", lambda: False)
    assert web_server.resolve_server("auto") == "werkzeug"
    assert web_server.resolve_server("werkzeug") == "werkzeug"


def test_explicit_gunicorn_that_cannot_run_is_an_error(monkeypatch):
    monkeypatch.setattr(web_server, "gunicorn_available", lambda: False)
    with pytest.raises(ValueError, match="not available"):
        web_server.resolve_server("gunicorn")
    with pytest.raises(ValueError, match="unknown web server"):
        web_server.resolve_server("waitress")


def test_gunicorn_is_never_chosen_on_windows(monkeypatch):
    monkeypatch.setattr(web_server.sys, "platform", "win32")
    assert web_server.gunicorn_available() is False


def test_bind_address_brackets_ipv6():
    assert web_server.bind_address("127.0.0.1", 4470) == "127.0.0.1:4470"
    assert web_server.bind_address("::", 4470) == "[::]:4470"
    assert web_server.bind_address("[::1]", 4470) == "[::1]:4470"


def test_gunicorn_options():
    options = web_server.gunicorn_options("127.0.0.1", 4470, 40)
    assert options["bind"] == ["127.0.0.1:4470"]
    assert options["workers"] == 1  # the services exist once per process
    assert options["threads"] == 40
    assert options["preload_app"] is False  # service threads start in the worker
    # Forwarded headers stay ANKERCTL_TRUST_PROXY's decision (ProxyFix), not gunicorn's.
    assert options["forwarded_allow_ips"] == ""
    assert options["secure_scheme_headers"] == {}
    assert options["accesslog"] is None
    assert options["control_socket_disable"] is True
    from web.lib.service import SHUTDOWN_TIMEOUT_SECONDS

    assert options["graceful_timeout"] > SHUTDOWN_TIMEOUT_SECONDS


def test_cli_choices_match_the_server_module():
    import ankerctl

    assert tuple(ankerctl.WEB_SERVER_CHOICES) == web_server.SERVER_CHOICES


@POSIX_ONLY
def test_sigterm_becomes_keyboard_interrupt_and_is_restored():
    before = signal.getsignal(signal.SIGTERM)
    with pytest.raises(KeyboardInterrupt), web_server.sigterm_as_keyboard_interrupt():
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(1)
    assert signal.getsignal(signal.SIGTERM) is before


def test_sigterm_handler_is_skipped_off_the_main_thread():
    before = signal.getsignal(signal.SIGTERM)
    seen = []

    def run():
        with web_server.sigterm_as_keyboard_interrupt():
            seen.append(signal.getsignal(signal.SIGTERM))

    thread = threading.Thread(target=run)
    thread.start()
    thread.join()
    assert seen == [before]


def test_webserver_hands_gunicorn_an_unprepared_app(monkeypatch):
    calls = []
    prepared = []
    monkeypatch.setattr(web, "_prepare", lambda *args, **kwargs: prepared.append((args, kwargs)))

    def fake_run_gunicorn(flask_app, prepare, shutdown, host, port, threads):
        calls.append((flask_app, shutdown, host, port, threads, list(prepared)))
        prepare()  # what the worker does after the fork

    monkeypatch.setattr(web_server, "run_gunicorn", fake_run_gunicorn)
    web.webserver("cfg", 0, "127.0.0.1", 4470, False, server="gunicorn", threads=None, pppp_dump=None)

    assert calls == [(web.app, web.shutdown, "127.0.0.1", 4470, web_server.DEFAULT_THREADS, [])]
    assert prepared == [(("cfg", 0, "127.0.0.1", 4470, False), {"pppp_dump": None})]


def test_development_server_shuts_down_even_when_it_fails(monkeypatch):
    shutdowns = []
    monkeypatch.setattr(web, "_prepare", lambda *args, **kwargs: None)
    monkeypatch.setattr(web, "shutdown", lambda timeout=None: shutdowns.append(timeout))

    def broken_run(host, port):
        raise OSError("address in use")

    monkeypatch.setattr(web.app, "run", broken_run)
    with pytest.raises(OSError):
        web.webserver("cfg", 0, "127.0.0.1", 4470, server="werkzeug")
    assert shutdowns == [None]


def test_shutdown_stops_the_services_and_closes_the_filament_store(monkeypatch):
    events = []

    class FakeManager:
        def atexit(self, timeout=None):
            events.append(("services", timeout))

    class FakeStore:
        def close(self):
            events.append(("filaments", None))

    monkeypatch.setattr(web.app, "svc", FakeManager())
    monkeypatch.setattr(web.app, "filaments", FakeStore(), raising=False)
    web.shutdown()
    web.shutdown(timeout=2)
    assert events == [("services", None), ("filaments", None), ("services", 2), ("filaments", None)]


# --- real processes ----------------------------------------------------------------------------


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _wait_http(url: str, proc: subprocess.Popen, limit: float = 30) -> None:
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise AssertionError(f"server exited early: {proc.communicate()[0]}")
        try:
            with urllib.request.urlopen(url, timeout=2) as response:  # noqa: S310 -- local test server
                if response.status == 200:
                    return
        except OSError:
            time.sleep(0.2)
    proc.kill()
    raise AssertionError(f"server did not answer {url}: {proc.communicate()[0]}")


def _env(tmp_path: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ANKERCTL_", "FLASK_", "PRINTER_"))}
    env.update(HOME=str(tmp_path), XDG_CONFIG_HOME=str(tmp_path / "config"), PYTHONUNBUFFERED="1")
    return env


def _stop(proc: subprocess.Popen, sig: int, limit: float = 20) -> tuple[int, str, float]:
    started = time.monotonic()
    proc.send_signal(sig)
    try:
        output, _ = proc.communicate(timeout=limit)
    except subprocess.TimeoutExpired:
        proc.kill()
        output, _ = proc.communicate()
        raise AssertionError(f"no exit {limit} s after signal {sig}: {output}") from None
    return proc.returncode, output, time.monotonic() - started


def _ankerctl(tmp_path: Path, port: int, server: str) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, str(ROOT / "ankerctl.py"), "webserver", "run", "--port", str(port), "--server", server],
        cwd=ROOT,
        env=_env(tmp_path),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


SERVERS = ["werkzeug", pytest.param("gunicorn", marks=NEEDS_GUNICORN)]


@POSIX_ONLY
@pytest.mark.parametrize("server", SERVERS)
@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT], ids=["SIGTERM", "SIGINT"])
def test_ankerctl_stops_cleanly_on_signal(tmp_path, server, sig):
    port = _free_port()
    proc = _ankerctl(tmp_path, port, server)
    _wait_http(f"http://127.0.0.1:{port}/api/health", proc)

    code, output, took = _stop(proc, sig)

    assert code == 0, output
    assert "ServiceManager: Shutdown complete" in output
    assert took < 10, output


_ECHO_SERVER = textwrap.dedent(
    """
    import sys
    sys.path.insert(0, sys.argv[1])
    import hashlib
    from flask import Flask, request
    from flask_sock import Sock
    from web import server

    app = Flask(__name__)
    sock = Sock(app)

    @app.get("/health")
    def health():
        return "ok"

    @app.post("/upload")
    def upload():
        return hashlib.sha256(request.files["file"].read()).hexdigest()

    @sock.route("/echo")
    def echo(ws):
        while True:
            ws.send(ws.receive())

    def prepare():
        print("PREPARED", flush=True)

    def shutdown():
        print("SHUTDOWN", flush=True)

    server.run_gunicorn(app, prepare, shutdown, "127.0.0.1", int(sys.argv[2]), threads=8)
    """
)


@POSIX_ONLY
@NEEDS_GUNICORN
def test_gunicorn_carries_websockets_and_exits_with_one_open(tmp_path):
    from simple_websocket import Client, ConnectionClosed

    script = tmp_path / "echo_server.py"
    script.write_text(_ECHO_SERVER)
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, str(script), str(ROOT), str(port)],
        env=_env(tmp_path),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    _wait_http(f"http://127.0.0.1:{port}/health", proc)

    # A multipart upload arrives intact through the buffered input (buffered_input()).
    payload = os.urandom(3 * 1024 * 1024 + 123)
    body = (
        b'--B\r\nContent-Disposition: form-data; name="file"; filename="a.gcode"\r\n\r\n' + payload + b"\r\n--B--\r\n"
    )
    upload = urllib.request.Request(
        f"http://127.0.0.1:{port}/upload",
        data=body,
        headers={"Content-Type": "multipart/form-data; boundary=B"},
    )
    with urllib.request.urlopen(upload, timeout=30) as response:  # noqa: S310 -- local test server
        assert response.read().decode() == hashlib.sha256(payload).hexdigest()

    client = Client.connect(f"ws://127.0.0.1:{port}/echo")
    try:
        client.send("ping")
        assert client.receive(timeout=5) == "ping"
        # The open websocket must not hold the worker until gunicorn's graceful timeout.
        code, output, took = _stop(proc, signal.SIGTERM)
    finally:
        with contextlib.suppress(ConnectionClosed):
            client.close()

    assert code == 0, output
    assert output.count("PREPARED") == 1
    assert output.count("SHUTDOWN") == 1
    assert took < web_server.GRACEFUL_TIMEOUT_SECONDS - 5, output


# --- request bodies under gunicorn ------------------------------------------------------------


class _TrickleBody:
    """A WSGI input that hands out at most ``step`` bytes per read, like a socket reader."""

    def __init__(self, data: bytes, step: int = 7):
        self.data = data
        self.step = step
        self.reads = []

    def read(self, size=-1):
        if size is None or size < 0:
            size = len(self.data)
        self.reads.append(size)
        chunk, self.data = self.data[: min(size, self.step)], self.data[min(size, self.step) :]
        return chunk


def _through_wrapper(body):
    seen = {}

    def inner(environ, start_response):
        seen["input"] = environ["wsgi.input"]
        return []

    web_server.buffered_input(inner)({"wsgi.input": body}, None)
    return seen["input"]


def test_buffered_input_keeps_the_stream_contract():
    payload = b"line one\nline two\n" + bytes(range(256)) * 40 + b"\ntail"
    stream = _through_wrapper(_TrickleBody(payload))
    assert stream.readline() == b"line one\n"
    assert stream.read(4) == b"line"
    assert stream.readline() == b" two\n"
    assert stream.read() == payload[len(b"line one\nline two\n") :]
    assert stream.read() == b""
    assert stream.read(10) == b""


def test_buffered_input_reads_the_body_in_large_steps():
    body = _TrickleBody(b"x" * 300_000, step=1 << 30)
    stream = _through_wrapper(body)
    while stream.read(1 << 16):
        pass
    # Werkzeug's 64 KiB reads become reads of the 1 MiB buffer's size from the server's stream.
    assert body.reads[0] == web_server.INPUT_BUFFER_BYTES


def test_buffered_input_leaves_requests_without_input_alone():
    seen = {}

    def inner(environ, start_response):
        seen.update(environ)
        return []

    web_server.buffered_input(inner)({}, None)
    assert "wsgi.input" not in seen


@NEEDS_GUNICORN
def test_gunicorn_logs_through_ankerctl_and_never_at_critical(caplog):
    """cli/logfmt.py ends the process on CRITICAL in the main thread: in gunicorn's master a worker
    timeout would end the server instead of replacing the worker."""
    import logging

    from gunicorn.config import Config

    logger = web_server.logger_class()(Config())
    assert logger.error_log.propagate is True
    assert logger.error_log.handlers == []
    with caplog.at_level(logging.INFO, logger="gunicorn.error"):
        logger.critical("WORKER TIMEOUT (pid:%s)", 123)
        logger.info("Booting worker with pid: %s", 124)
    levels = {record.getMessage(): record.levelno for record in caplog.records}
    assert levels == {"WORKER TIMEOUT (pid:123)": logging.ERROR, "Booting worker with pid: 124": logging.INFO}
