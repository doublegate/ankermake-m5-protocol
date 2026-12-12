"""The HTTP server behind `ankerctl webserver run` (T-07.1-01, T-07.1-02).

Two servers can run the Flask app (docs/agents/adr/0001-production-web-server.md):

- **gunicorn** (production; the default where it is installed, Linux and macOS): one process
  with one ``gthread`` worker. One worker because every service (PPPP's single printer session,
  MQTT, the stores) lives in that process; threads because each websocket and camera stream
  holds a thread for as long as it is open. The thread pool bounds concurrency, which Flask's
  development server does not. The app is prepared in the worker, after the fork, so the service
  threads start there.
- **werkzeug** (Flask's development server): Windows, bundles without gunicorn, and
  ``--server werkzeug`` for development.

Both shut down the same way on SIGTERM (``systemctl stop``) and SIGINT (Ctrl-C, Docker's
STOPSIGNAL): the services stop first, PPPP last, within ``SHUTDOWN_TIMEOUT_SECONDS`` (OPS-03),
then the server exits.
"""

from __future__ import annotations

import contextlib
import io
import logging
import signal
import socket
import sys
import threading
from collections.abc import Callable, Iterator
from typing import Any

log = logging.getLogger("web")

SERVER_CHOICES = ("auto", "gunicorn", "werkzeug")
# Each open browser tab holds five websockets (/ws/mqtt, /ws/video, /ws/pppp-state, /ws/upload,
# /ws/ctrl), and every camera stream one thread more: 32 covers a few tabs, a Home Assistant
# camera and ordinary requests. ANKERCTL_WEB_THREADS changes it.
DEFAULT_THREADS = 32
MIN_THREADS = 8
# gunicorn's arbiter waits this long for its worker after SIGTERM/SIGINT before SIGKILL. It is
# above the services' own shutdown bound (web.lib.service.SHUTDOWN_TIMEOUT_SECONDS) and below
# the systemd unit's TimeoutStopSec (packaging/linux/ankerctl.service).
GRACEFUL_TIMEOUT_SECONDS = 15


def gunicorn_available() -> bool:
    """True where the gunicorn server can run: installed, and not on Windows."""
    if sys.platform == "win32":
        return False
    try:
        import gunicorn.app.base
        import gunicorn.workers.gthread  # noqa: F401
    except ImportError:
        return False
    return True


def resolve_server(requested: str) -> str:
    """The server to run for ``--server`` / ANKERCTL_WEB_SERVER.

    ``auto`` picks gunicorn where it is available and the development server otherwise; an
    explicit ``gunicorn`` that cannot run is an error rather than a silent fallback.
    """
    requested = (requested or "auto").strip().lower()
    if requested not in SERVER_CHOICES:
        raise ValueError(f"unknown web server {requested!r}; choose one of {', '.join(SERVER_CHOICES)}")
    if requested == "auto":
        return "gunicorn" if gunicorn_available() else "werkzeug"
    if requested == "gunicorn" and not gunicorn_available():
        raise ValueError(
            "the gunicorn web server is not available here (not installed, or Windows); "
            "install requirements.txt or use --server werkzeug"
        )
    return requested


def bind_address(host: str, port: int) -> str:
    """gunicorn's bind string: IPv6 literals need brackets."""
    if ":" in host and not host.startswith("["):
        return f"[{host}]:{port}"
    return f"{host}:{port}"


@contextlib.contextmanager
def sigterm_as_keyboard_interrupt() -> Iterator[None]:
    """For the development server: SIGTERM ends ``serve_forever()`` the way Ctrl-C does.

    Without it SIGTERM's default action killed the process on the spot, and the services'
    shutdown (registered with ``atexit``) never ran. Signal handlers can only be installed from
    the main thread; elsewhere (tests, embedding) this does nothing.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def _raise_interrupt(signum: int, frame: Any) -> None:
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, _raise_interrupt)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


# Read size for request bodies under gunicorn: its body reader copies its read-ahead buffer on
# every read, so the 64 KiB reads of Werkzeug's form parser cost about sixteen copies each.
INPUT_BUFFER_BYTES = 1024 * 1024


class _BodyRaw(io.RawIOBase):
    """A WSGI input stream as a raw stream, for io.BufferedReader."""

    def __init__(self, body: Any) -> None:
        super().__init__()
        self._body = body

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        data = self._body.read(len(buffer))
        n = len(data)
        buffer[:n] = data
        return n


def buffered_input(wsgi_app: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap ``wsgi.input`` in a 1 MiB buffered reader. In one A/B run on the workstation gunicorn's
    own reader received a 50 MiB multipart upload at 23 MiB/s, the wrapped one at 58 MiB/s and
    Flask's development server at 135 MiB/s (ADR 0001; benchmarks/bench_web_server.py)."""

    def app(environ: dict[str, Any], start_response: Callable[..., Any]) -> Any:
        body = environ.get("wsgi.input")
        if body is not None:
            environ["wsgi.input"] = io.BufferedReader(_BodyRaw(body), buffer_size=INPUT_BUFFER_BYTES)
        return wsgi_app(environ, start_response)

    return app


def gunicorn_options(host: str, port: int, threads: int) -> dict[str, Any]:
    """gunicorn settings for ankerctl (the worker and logger classes are added by run_gunicorn)."""
    return {
        "bind": [bind_address(host, port)],
        # One worker: the services and their printer sessions exist once per process.
        "workers": 1,
        "threads": threads,
        "graceful_timeout": GRACEFUL_TIMEOUT_SECONDS,
        # The worker answers the arbiter's heartbeat from its event loop, not from request threads,
        # so a long upload or stream does not count against this.
        "timeout": 60,
        "keepalive": 5,
        # The app is loaded in the worker (after the fork), so the service threads run there.
        "preload_app": False,
        # Forwarded headers are ANKERCTL_TRUST_PROXY's decision alone (ProxyFix in web/__init__.py):
        # gunicorn's own trust of X-Forwarded-Proto from 127.0.0.1 would bypass it.
        "forwarded_allow_ips": "",
        "secure_scheme_headers": {},
        # No access log: Caddy (or any proxy in front) keeps one, and a URL can carry ?apikey=.
        "accesslog": None,
        # No control socket ($XDG_RUNTIME_DIR or ~/.gunicorn/gunicorn.ctl): nothing uses it.
        "control_socket_disable": True,
        "proc_name": "ankerctl",
    }


def logger_class() -> type:
    """gunicorn's logger, routed through ankerctl's logging: its handlers, level and redaction.

    gunicorn's CRITICAL messages (a worker timeout) are logged as ERROR: ankerctl's console
    handler ends the process on CRITICAL in the main thread (cli/logfmt.py), which in gunicorn's
    master would end the server instead of replacing the worker.
    """
    from gunicorn.glogging import Logger

    class AnkerctlLogger(Logger):
        def setup(self, cfg: Any) -> None:
            self.error_log.handlers.clear()
            self.error_log.propagate = True
            self.error_log.setLevel(logging.NOTSET)
            self.access_log.handlers.clear()
            self.access_log.propagate = False

        def critical(self, msg: Any, *args: Any, **kwargs: Any) -> None:
            self.error_log.error(msg, *args, **kwargs)

    return AnkerctlLogger


def run_gunicorn(
    flask_app: Any,
    prepare: Callable[[], None],
    shutdown: Callable[[], None],
    host: str,
    port: int,
    threads: int = DEFAULT_THREADS,
) -> None:
    """Serve ``flask_app`` with gunicorn until SIGTERM/SIGINT; ``prepare()`` runs in the worker.

    On SIGTERM (graceful) or SIGINT/SIGQUIT (quick) the worker first calls ``shutdown()`` (the
    services), then closes the sockets of requests still running: websockets and camera streams
    otherwise stay open until gunicorn's graceful timeout and hold the worker's exit.
    """
    from gunicorn.app.base import BaseApplication
    from gunicorn.workers.gthread import ThreadWorker

    class AnkerctlWorker(ThreadWorker):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self._active: set[Any] = set()
            self._active_lock = threading.Lock()
            self._stopping = False

        def handle(self, conn: Any) -> Any:
            with self._active_lock:
                self._active.add(conn)
            try:
                return super().handle(conn)
            finally:
                with self._active_lock:
                    self._active.discard(conn)

        def _stop_app(self) -> None:
            if self._stopping:
                return
            self._stopping = True
            try:
                shutdown()
            except Exception:
                log.exception("Shutdown failed")
            with self._active_lock:
                conns = list(self._active)
            for conn in conns:
                with contextlib.suppress(OSError, AttributeError):
                    conn.sock.shutdown(socket.SHUT_RDWR)

        def handle_exit(self, sig: int, frame: Any) -> None:  # SIGTERM: graceful
            self._stop_app()
            super().handle_exit(sig, frame)

        def handle_quit(self, sig: int, frame: Any) -> None:  # SIGINT, SIGQUIT: quick
            self._stop_app()
            super().handle_quit(sig, frame)

    options = gunicorn_options(host, port, threads)
    options["worker_class"] = AnkerctlWorker
    options["logger_class"] = logger_class()

    class AnkerctlApplication(BaseApplication):
        def load_config(self) -> None:
            for key, value in options.items():
                self.cfg.set(key, value)

        def load(self) -> Any:
            prepare()
            return buffered_input(flask_app)

    AnkerctlApplication().run()
