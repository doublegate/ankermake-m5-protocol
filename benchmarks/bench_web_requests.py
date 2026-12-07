#!/usr/bin/env python3
"""Web request-path benchmark (T-05.2-01/02): time per request for the routes the UI polls,
with a real config directory and the API key set. No printer and no services: the routes are
ones that read the configuration without MQTT (history has its own benchmark, sprint 5.3).

    python benchmarks/bench_web_requests.py            # table
    python benchmarks/bench_web_requests.py --json

Also counts reads of default.json per request (the config cache's goal is zero on a steady
state). Compare runs on the same machine.
"""

import argparse
import json
import logging
import os
import statistics
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.getcwd())

import cli.config
from cli.model import Account, Config, Printer
from web import app
from web.lib.service import ServiceManager
from web.service.filament import FilamentStore

API_KEY = "bench-api-key-0123456789abcdef"

ROUTES = (
    ("GET", "/api/printers", True),
    ("GET", "/api/settings/camera", True),
    ("GET", "/api/settings/timelapse", True),
    ("GET", "/api/settings/filament-service", True),
    ("GET", "/api/filaments", True),
    ("GET", "/api/version", False),
    ("POST", "/api/files/local", False),  # unauthenticated upload: rejected
    ("GET", "/", True),
)


def _setup(root):
    manager = cli.config.AnkerConfigManager(SimpleNamespace(user_config_path=root), classes=(Config, Account, Printer))
    now = datetime.now()
    printer = Printer(
        id="bench",
        sn="AK7ZPU0C00000000",
        name="M5",
        model="V8111",
        create_time=now,
        update_time=now,
        wifi_mac="00:00:5e:00:53:01",
        ip_addr="192.0.2.20",
        mqtt_key=b"k" * 16,
        api_hosts="api.example",
        p2p_hosts="p2p.example",
        p2p_duid="EUPRAKM-000000-AAAAA",
        p2p_key="key",
    )
    account = Account(auth_token="t" * 40, region="us", user_id="u" * 40, email="user@example.com", country="US")
    manager.save("default", Config(account=account, printers=[printer]))
    app.config.update(
        config=manager,
        api_key=API_KEY,
        login=True,
        printer_index=0,
        printer_index_locked=False,
        unsupported_device=False,
        video_supported=True,
    )
    app.svc = ServiceManager()  # empty: routes that need MQTT answer 503
    app.filaments = FilamentStore(str(root / "filaments.db"))
    return manager


class _ReadCounter:
    def __init__(self, path):
        self.path = str(path)
        self.count = 0

    def __enter__(self):
        import builtins
        import io

        self._open = builtins.open
        self._io_open = io.open
        counter = self

        def counting_open(file, *args, **kwargs):
            if str(file) == counter.path:
                counter.count += 1
            return counter._open(file, *args, **kwargs)

        builtins.open = counting_open
        io.open = counting_open
        return self

    def __exit__(self, *exc):
        import builtins
        import io

        builtins.open = self._open
        io.open = self._io_open


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true")
    parser.add_argument("-n", type=int, default=300, help="requests per route and round")
    args = parser.parse_args()
    logging.disable(logging.WARNING)

    root = Path(tempfile.mkdtemp(prefix="bench-web-"))
    manager = _setup(root)
    client = app.test_client()
    headers = {"X-Api-Key": API_KEY}
    results = {}
    for method, path, auth in ROUTES:

        def call(method=method, path=path, auth=auth):
            resp = client.open(path, method=method, headers=headers if auth else {})
            resp.close()
            return resp.status_code

        status = call()
        for _ in range(20):
            call()
        samples = []
        for _ in range(5):
            t0 = time.perf_counter()
            for _ in range(args.n):
                call()
            samples.append((time.perf_counter() - t0) / args.n * 1e6)
        with _ReadCounter(manager.config_path("default")) as reads:
            for _ in range(10):
                call()
        results[f"{method} {path}"] = {
            "status": status,
            "us": round(statistics.median(samples), 1),
            "config_reads": reads.count / 10,
        }

    if args.json:
        print(json.dumps(results, indent=1))
    else:
        for name, r in results.items():
            print(f"{name:40} {r['status']:>4} {r['us']:>9} us  {r['config_reads']:>4} reads/request")


if __name__ == "__main__":
    main()
