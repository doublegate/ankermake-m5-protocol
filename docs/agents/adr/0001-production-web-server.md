# ADR 0001: gunicorn with one threaded worker as the production web server

- **Status:** accepted (v1.17.0, T-07.1-02; audit OPS-05, SEC-06)
- **Date:** 2026-12-12

## Context

`ankerctl webserver run` served the Flask app with Flask's development server (`app.run()`,
Werkzeug). Werkzeug says it is not for production: one thread per connection with no upper
bound, no protection against slow clients, and on `SIGTERM` the process died without running the
services' shutdown (OPS-03). The reference deployment is a Raspberry Pi 3B (1 GB, four Cortex-A53
cores, 32-bit Raspberry Pi OS trixie, Python 3.13) behind Caddy.

The server has to:

1. carry **flask-sock websockets** (`/ws/mqtt`, `/ws/video`, `/ws/pppp-state`, `/ws/upload`,
   `/ws/ctrl`; five per browser tab) and long camera streams (`/video`, `/api/camera/stream`);
2. run **one process**: the services (the printer's single PPPP session, MQTT, the SQLite
   stores) exist once, and the app keeps its state in memory;
3. install on **armv7 from prebuilt wheels** (piwheels, then PyPI; the armv7 CI job allows
   nothing else);
4. leave `webserver run`, its options and the development server as they are.

Candidates:

| Server | Websockets with flask-sock | armv7 cp313 | Verdict |
|---|---|---|---|
| gunicorn, `gthread` worker | yes (`gunicorn.socket`; simple-websocket supports it) | pure Python wheel (`py3-none-any`), no dependencies | **chosen** |
| waitress | no (no socket hand-over for upgrades) | pure Python | rejected: the UI depends on websockets |
| gevent (`pywsgi`) | yes, with monkey-patching | piwheels only, no PyPI armv7 wheel | rejected: patching threads, sockets and `subprocess` across PPPP, paho-mqtt and ffmpeg handling is a large, untested change |
| hypercorn / uvicorn through an ASGI adapter | no: flask-sock needs the raw socket, an ASGI-wrapped WSGI app has none | uvicorn's speedups are optional | rejected |
| Werkzeug development server | yes | pure Python | kept for development and Windows |

## Decision

`webserver run` gains `--server auto|gunicorn|werkzeug` (`ANKERCTL_WEB_SERVER`, default `auto`:
gunicorn where it is installed, except on Windows) and `--threads` (`ANKERCTL_WEB_THREADS`, default
32). gunicorn 27.0.1 is in `requirements.txt` with `sys_platform != "win32"`. `web/server.py`
runs it with:

- **one worker** with a pool of 32 threads (`gthread`): websockets and streams each hold one
  thread, so the pool bounds concurrency; a connection that has not sent its request yet waits
  in the event loop without a thread;
- **the app prepared in the worker** (`preload_app=False`): `web._prepare()` registers the
  services after the fork, so their threads run in the worker. The master imports the app
  before forking, so the worker shares those pages;
- **forwarded headers left to ProxyFix**: `forwarded_allow_ips=""`, no `secure_scheme_headers`,
  so `ANKERCTL_TRUST_PROXY` alone decides whether `X-Forwarded-*` is trusted, as before;
- no access log (Caddy keeps one; a URL can carry `?apikey=`), no control socket, gunicorn's
  messages through ankerctl's logging (its handlers, `-q`, redaction);
- **graceful shutdown**: on SIGTERM (graceful) and SIGINT/SIGQUIT (quick) the worker first runs
  `web.shutdown()` (every service, PPPP last, bounded by 10 s; then the filament store), then
  shuts down the sockets of requests still running, so open websockets do not hold the worker
  until gunicorn's 15 s graceful timeout;
- **buffered request bodies**: `wsgi.input` wrapped in a 1 MiB `io.BufferedReader`. gunicorn's
  body reader copies its read-ahead buffer on every read, and Werkzeug's form parser reads 64 KiB
  at a time.

The development server gets the same shutdown: SIGTERM raises `KeyboardInterrupt` in the main
thread like Ctrl-C, `app.run()` returns and `web.shutdown()` runs.

## Evidence

Workstation (Intel i9-10850K, Python 3.13, loopback), `benchmarks/bench_web_server.py`, two runs
(the machine was shared, so the spread is wide). Startup and memory: `ankerctl webserver run`
with an empty configuration (no printer, so no services). Websocket and upload: a minimal Flask +
flask-sock app on the same server code.

| | gunicorn | Werkzeug |
|---|---|---|
| startup to the first `/api/health` answer | 1.0–1.2 s | 1.1–1.2 s |
| RSS of the process tree | 101.6 MiB (2 processes) | 52.5–52.7 MiB |
| PSS of the process tree (shared pages counted once, as the memory cgroup does) | 53.9–54.0 MiB | 40.6–40.7 MiB |
| SIGTERM to exit | 1.2–1.8 s, services stopped | 0.3–0.5 s, services stopped |
| websocket echo, median / p95 | 132–138 µs / 1.8 ms | 126–132 µs / 1.8–1.9 ms |
| 50 MiB multipart upload | 70–127 MiB/s | 140–209 MiB/s |

Before the body buffering, an A/B run on the same machine received the 50 MiB multipart upload at
23 MiB/s through gunicorn (buffered: 58 MiB/s; Werkzeug: 135 MiB/s in that run). Before the
SIGTERM handling, the development server died with signal 15 and no shutdown; with a websocket
open, gunicorn took the full 15 s graceful timeout until the worker closed open sockets itself
(`tests/test_web_server.py` pins both).

Costs accepted: about 13 MiB more PSS (gunicorn's master), and request bodies received at roughly
half Werkzeug's rate. On the Pi the upload is limited by the network (100 Mbit Ethernet, Wi-Fi or
the VPN) and by the transfer to the printer (`UPLOAD_RATE_MBPS`), not by the receive rate.

On the reference Pi 3B (32-bit trixie, Python 3.13; 2026-12-12), the same benchmark (after #105,
which counts the master and worker on kernels without `/proc/<pid>/task/<tid>/children`):

| | gunicorn | Werkzeug |
|---|---|---|
| startup to the first `/api/health` answer | 3.04 s | 3.40 s |
| RSS of the process tree | 71.0 MiB (2 processes) | 37.8 MiB |
| PSS of the process tree | 37.3 MiB | 27.4 MiB |
| SIGTERM to exit | 1.17 s | 0.47 s |
| websocket echo, median / p95 | 994 µs / 1.36 ms | 960 µs / 1.08 ms |
| 50 MiB multipart upload | 43 MiB/s | 69 MiB/s |

The service itself (v1.17.0, printer on, not printing): idle worker at 2.6 % of a core with about
45 MiB RSS beside a 38 MiB master; one HD camera viewer for 90 s at 39 % of a core (v1.14 under
Werkzeug: about 47 %), first frame after 1.0 s; a 50 MiB upload through Caddy over Tailscale HTTPS
answered 200 after 156 s with the worker's RSS peaking at 96 MiB, set by the network and
`UPLOAD_RATE_MBPS`, not by the 43 MiB/s receive rate. The master costs about 10 MiB of PSS on
the Pi, as on the workstation.

## Consequences

- Linux and macOS run gunicorn by default after `pip install -r requirements.txt`; Windows, and
  bundles built without gunicorn, run the development server (`auto` logs which one it picked).
  `--server werkzeug` keeps the old behaviour anywhere.
- gunicorn runs two processes. `systemctl stop` should signal the master only (`KillMode=mixed`
  in `packaging/linux/ankerctl.service`); SIGTERM to both also works (the worker shuts down once).
- `SIGHUP` reloads by starting a new worker beside the old one; with a printer session per
  process that is not useful. Restart the service instead.
- More than about six browser tabs at once (or many camera streams) can fill the 32 threads;
  raise `ANKERCTL_WEB_THREADS`.
- No access log under gunicorn; the reverse proxy's log is the record.
