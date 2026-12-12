#!/usr/bin/env python3
"""Start a PyInstaller bundle's web server and check that it answers (OPS-23).

``ankerctl --help`` never imports the web package (it is imported only by ``webserver run``), so
a bundle missing Flask, a template or a hidden import used to pass the release smoke test. This
starts ``<bundle> webserver run`` on loopback with an empty, temporary configuration directory
and requires ``/api/health`` and ``/api/version`` to answer, then the main page to render.

    python scripts/smoke_bundle.py dist/ankerctl/ankerctl
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def isolated_env(home: Path, port: int) -> dict[str, str]:
    """The runner's environment, with every per-user config location in ``home``."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ANKERCTL_", "FLASK_"))}
    env.update(
        {
            "HOME": str(home),
            "USERPROFILE": str(home),
            "APPDATA": str(home / "AppData" / "Roaming"),
            "LOCALAPPDATA": str(home / "AppData" / "Local"),
            "XDG_CONFIG_HOME": str(home / ".config"),
            "XDG_DATA_HOME": str(home / ".local" / "share"),
            "FLASK_HOST": "127.0.0.1",
            "FLASK_PORT": str(port),
        }
    )
    return env


def fetch(url: str) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:  # noqa: S310 -- loopback URL built here
            return resp.status, resp.read()
    except urllib.error.HTTPError as err:
        return err.code, err.read()


def smoke(executable: str, timeout: float) -> list[str]:
    """Problems found, empty when the bundle's web server works."""
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory() as home:
        proc = subprocess.Popen(  # noqa: S603 -- the bundle under test, from the command line
            [executable, "webserver", "run"],
            env=isolated_env(Path(home), port),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        try:
            deadline = time.monotonic() + timeout
            while True:
                if proc.poll() is not None:
                    return [f"web server exited with {proc.returncode} before answering"]
                try:
                    status, _ = fetch(f"{base}/api/health")
                    break
                except OSError:
                    if time.monotonic() > deadline:
                        return [f"no answer on {base}/api/health within {timeout:.0f} s"]
                    time.sleep(0.5)
            problems = []
            if status != 200:
                problems.append(f"/api/health answered {status}")
            status, body = fetch(f"{base}/api/version")
            if status != 200:
                problems.append(f"/api/version answered {status}")
            else:
                print(f"/api/version: {json.loads(body)}")
            status, body = fetch(f"{base}/")
            if status != 200 or b"<html" not in body.lower():
                problems.append(f"/ answered {status} without a rendered page")
            return problems
        finally:
            proc.terminate()
            try:
                output, _ = proc.communicate(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                output, _ = proc.communicate()
            print("--- bundle output ---")
            print(output)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("executable", help="the bundle's ankerctl executable")
    parser.add_argument("--timeout", type=float, default=90.0, help="seconds to wait for the server")
    args = parser.parse_args(argv)
    problems = smoke(args.executable, args.timeout)
    for problem in problems:
        print(f"::error::{problem}")
    if not problems:
        print("bundle web server answered /api/health, /api/version and /")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
