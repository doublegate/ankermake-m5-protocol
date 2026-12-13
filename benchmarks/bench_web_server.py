#!/usr/bin/env python3
"""Web server comparison (T-07.1-02): gunicorn (one gthread worker) against Flask's development
server, for docs/agents/adr/0001-production-web-server.md.

Two parts, each run once per server:

- ``ankerctl webserver run`` with an empty configuration (no printer, so no services): seconds
  from launch to the first ``/api/health`` answer, and the memory of the whole process tree
  (RSS and PSS; gunicorn is a master plus a worker) after a few requests;
- a minimal Flask + flask-sock app on the same server code (web/server.py): a websocket echo
  round trip (median and p95 over 1,000 messages) and a 50 MiB upload streamed to a route that
  parses it as multipart form data and discards it (MiB/s, median of three).

No printer and no network beyond loopback. Run from the repository root:

    python benchmarks/bench_web_server.py            # table
    python benchmarks/bench_web_server.py --json     # machine-readable

Compare runs on the same machine; the Pi 3B's numbers are its own.
"""

import argparse
import contextlib
import http.client
import json
import os
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import textwrap
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UPLOAD_BYTES = 50 * 1024 * 1024
ECHO_MESSAGES = 1000

_MICRO_APP = textwrap.dedent(
    """
    import sys
    sys.path.insert(0, sys.argv[1])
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
        # Parsed like ankerctl's upload route: multipart, through Werkzeug's form parser.
        upload = request.files["file"]
        total = 0
        while chunk := upload.stream.read(1 << 16):
            total += len(chunk)
        return str(total)

    @sock.route("/echo")
    def echo(ws):
        while True:
            ws.send(ws.receive())

    port = int(sys.argv[2])
    if sys.argv[3] == "gunicorn":
        server.run_gunicorn(app, lambda: None, lambda: None, "127.0.0.1", port, threads=32)
    else:
        with server.sigterm_as_keyboard_interrupt():
            app.run(host="127.0.0.1", port=port)
    """
)


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _wait(url, proc, limit=60.0):
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError("server exited early")
        try:
            with urllib.request.urlopen(url, timeout=2) as response:  # noqa: S310 -- loopback
                if response.status == 200:
                    return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(f"no answer from {url}")


def _ppid_from_stat(stat: bytes) -> int:
    """The parent PID from a raw ``/proc/<n>/stat`` line.

    The command name in parentheses may hold spaces, ``)`` or bytes that are not UTF-8, so the
    line is split after its last ``)`` as bytes; the fields after it start with the state.
    """
    return int(stat.rsplit(b")", 1)[1].split()[1])


def _children_from_stat(pid):
    """Child PIDs found by scanning every ``/proc/<n>/stat`` for the parent PID."""
    kids = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_bytes()
        except OSError:
            continue
        if _ppid_from_stat(stat) == pid:
            kids.append(int(entry.name))
    return kids


def _children(pid):
    # /proc/<pid>/task/<pid>/children needs CONFIG_PROC_CHILDREN, which the Raspberry Pi OS
    # kernel lacks; without the fallback only gunicorn's master was measured there.
    children = Path(f"/proc/{pid}/task/{pid}/children")
    if children.exists():
        return [int(child) for child in children.read_text().split()]
    return _children_from_stat(pid)


def _tree(pid):
    pids = [pid]
    for child in _children(pid):
        pids.extend(_tree(child))
    return pids


def _memory_mib(pid):
    """RSS and PSS of the process and its children, in MiB (Linux only)."""
    rss = pss = 0
    for p in _tree(pid):
        with contextlib.suppress(OSError):
            for line in Path(f"/proc/{p}/smaps_rollup").read_text().splitlines():
                if line.startswith("Rss:"):
                    rss += int(line.split()[1])
                elif line.startswith("Pss:"):
                    pss += int(line.split()[1])
    return rss / 1024, pss / 1024, len(_tree(pid))


def _stop(proc):
    proc.send_signal(signal.SIGTERM)
    started = time.monotonic()
    proc.wait(timeout=30)
    return time.monotonic() - started


def bench_ankerctl(server):
    with tempfile.TemporaryDirectory() as home:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("ANKERCTL_", "FLASK_"))}
        env.update(HOME=home, XDG_CONFIG_HOME=str(Path(home) / "config"))
        port = _free_port()
        started = time.monotonic()
        proc = subprocess.Popen(  # noqa: S603 -- fixed argv
            [
                sys.executable,
                str(ROOT / "ankerctl.py"),
                "-q",
                "webserver",
                "run",
                "--port",
                str(port),
                "--server",
                server,
            ],
            cwd=ROOT,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            _wait(f"http://127.0.0.1:{port}/api/health", proc)
            startup = time.monotonic() - started
            for _ in range(20):
                urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=5).read()
            time.sleep(0.5)
            rss, pss, processes = _memory_mib(proc.pid)
        finally:
            stop = _stop(proc)
    return {"startup_s": startup, "rss_mib": rss, "pss_mib": pss, "processes": processes, "stop_s": stop}


def bench_micro(server):
    from simple_websocket import Client

    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "micro_app.py"
        script.write_text(_MICRO_APP)
        port = _free_port()
        proc = subprocess.Popen(  # noqa: S603 -- fixed argv
            [sys.executable, str(script), str(ROOT), str(port), server],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            _wait(f"http://127.0.0.1:{port}/health", proc)
            client = Client.connect(f"ws://127.0.0.1:{port}/echo")
            rtts = []
            for i in range(ECHO_MESSAGES):
                t0 = time.perf_counter()
                client.send(f"m{i}")
                client.receive(timeout=5)
                rtts.append((time.perf_counter() - t0) * 1e6)
            client.close()
            rtts.sort()

            body = (
                b'--BOUNDARY\r\nContent-Disposition: form-data; name="file"; filename="bench.gcode"\r\n'
                b"Content-Type: application/octet-stream\r\n\r\n"
                + os.urandom(1 << 20) * (UPLOAD_BYTES >> 20)
                + b"\r\n--BOUNDARY--\r\n"
            )
            rates = []
            for _ in range(3):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
                t0 = time.perf_counter()
                conn.request(
                    "POST", "/upload", body=body, headers={"Content-Type": "multipart/form-data; boundary=BOUNDARY"}
                )
                answer = conn.getresponse().read()
                rates.append(UPLOAD_BYTES / (1 << 20) / (time.perf_counter() - t0))
                conn.close()
                if int(answer) != UPLOAD_BYTES:
                    raise RuntimeError(f"upload arrived with {int(answer)} bytes")
        finally:
            _stop(proc)
    return {
        "ws_rtt_median_us": statistics.median(rtts),
        "ws_rtt_p95_us": rtts[int(len(rtts) * 0.95)],
        "upload_mib_s": statistics.median(rates),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--json", action="store_true", help="print JSON instead of a table")
    args = parser.parse_args()

    results = {}
    for server in ("gunicorn", "werkzeug"):
        results[server] = {**bench_ankerctl(server), **bench_micro(server)}

    if args.json:
        print(json.dumps(results, indent=2))
        return
    rows = [
        ("startup to first answer (s)", "startup_s", "{:.2f}"),
        ("RSS, process tree (MiB)", "rss_mib", "{:.1f}"),
        ("PSS, process tree (MiB)", "pss_mib", "{:.1f}"),
        ("processes", "processes", "{:d}"),
        ("SIGTERM to exit (s)", "stop_s", "{:.2f}"),
        ("websocket echo, median (us)", "ws_rtt_median_us", "{:.0f}"),
        ("websocket echo, p95 (us)", "ws_rtt_p95_us", "{:.0f}"),
        ("50 MiB multipart upload (MiB/s)", "upload_mib_s", "{:.0f}"),
    ]
    print(f"{'':32} {'gunicorn':>10} {'werkzeug':>10}")
    for label, key, fmt in rows:
        print(f"{label:32} {fmt.format(results['gunicorn'][key]):>10} {fmt.format(results['werkzeug'][key]):>10}")


if __name__ == "__main__":
    main()
