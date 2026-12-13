# ankerctl

**Control your AnkerMake M5 from open-source software.** A command-line tool and web
interface for monitoring, controlling, and printing to AnkerMake M5 / M5C printers —
no closed-source Anker software required.

![Screenshot of ankerctl](/documentation/web-interface.png "The ankerctl web interface")

```sh
git clone --recursive https://github.com/doublegate/ankermake-m5-protocol.git
cd ankermake-m5-protocol
pip install -r requirements.txt
./ankerctl.py webserver run          # then open http://localhost:4470
```

> [!NOTE]
> **This is a fork.** It is maintained by [@doublegate](https://github.com/doublegate) and
> tracks the excellent [`Django1982/ankermake-m5-protocol`](https://github.com/Django1982/ankermake-m5-protocol)
> line by Daniel Heinen, which is where nearly all of the functionality below comes from.
> See [Lineage and attribution](#lineage-and-attribution) for the full chain and credits.
>
> Report issues with **this fork** to its
> [issue tracker](https://github.com/doublegate/ankermake-m5-protocol/issues/new/choose).
> Issues that reproduce upstream are better filed with
> [Django1982](https://github.com/Django1982/ankermake-m5-protocol/issues) directly.

Requires **Python 3.13+** (tested on 3.13, 3.14 and 3.15). Docker installs are **Linux-only**. `ffmpeg` is needed for timelapse.

---

## This fork: status and roadmap

| | |
|---|---|
| **Latest release** | [v1.18.0](https://github.com/doublegate/ankermake-m5-protocol/releases/tag/v1.18.0): an **opt-in local MQTT broker** for running without Anker's cloud (`ANKERCTL_MQTT_BROKER=local`, a configured local CA with host-name verification, its own broker account, a hardened Mosquitto stack with per-printer ACLs, a printer probe tool), see [documentation/local-mqtt-broker.md](documentation/local-mqtt-broker.md); Setup's **Printer MQTT Broker** card and `mqtt_broker`/`online` in `/api/health/details`; a LAN search that reaches every local network (a printer on a Pi-hosted access point too) and a manual printer-IP field in Setup; the Printer cards in two columns; the Home tab's Live Console starts collapsed. **The cloud broker stays the default.** Verified on the reference Pi with an M5 (firmware V8111): the printer joins its access point through the Anker app, and live status, camera, the light, uploads, the LAN search, a printer power cycle (back in about 40 s) and a Pi reboot work on the local broker. A print on the local broker and a 24-hour soak follow on v1.19.0 final. Joining through the Anker app may rotate the printer's MQTT key: fetch the configuration again in Setup |
| **Previous release** | [v1.17.0](https://github.com/doublegate/ankermake-m5-protocol/releases/tag/v1.17.0): operations and deployment: gunicorn by default with a clean SIGTERM shutdown, a shipped systemd unit with memory/CPU limits and logrotate, self-rotating logs and optional disk quotas, `/api/health/details` and Prometheus `/metrics`, hash-verified installs (`pip install --require-hashes`), a container that starts as non-root, a least-privilege Home Assistant app, and a release pipeline that publishes only after the full gate on `main`; plus the 1.16 follow-ups (C901 ceiling 20, mypy on routes and the CLI, two crash fixes) |
| **In development** | **v1.19.0** on `dev/v1.19` ([v1.19.0-rc.1](https://github.com/doublegate/ankermake-m5-protocol/releases/tag/v1.19.0-rc.1), pre-release): an **OctoPrint-compatible API** with scoped application keys and one-click pairing ([`documentation/octoprint-api.md`](documentation/octoprint-api.md)). It contains **v1.18.0** (`dev/v1.18`, released first): the **opt-in local MQTT broker** for running without Anker's cloud, verified live on an M5 (firmware V8111), LAN search on every network interface and a manual printer-IP field in Setup. |
| **Branches** | `main`: the released 1.x line (Python 3.13+ since 1.14.0). Release candidates for the next release are built on a `dev/v1.x` branch that merges into `main` at release |
| **Upstream** | [Django1982/ankermake-m5-protocol](https://github.com/Django1982/ankermake-m5-protocol) is the active upstream this fork tracks and contributes to, and its GitHub fork parent since 2026-12-08 (before that, GitHub listed anselor's fork, where this repository started) |
| **Deployment** | [OctoPrint-RPi](https://github.com/doublegate/OctoPrint-RPi) runs this fork on a Raspberry Pi 3B (Caddy, Tailscale, hardened provisioning) and holds the [full roadmap](https://doublegate.github.io/OctoPrint-RPi/roadmap.html) |

Each release is paired with an OctoPrint-RPi deployment and follows that roadmap:

| Release | Theme |
|---|---|
| v1.12.0 | Security and correctness, with coordinated disclosure to upstream |
| v1.13.0 | Cloud safety net: export, restore and manual configuration |
| v1.14.0 | Modernization: Python 3.13+, `requirements.lock`, armv7 CI, current front-end libraries, a hardened container |
| v1.15.0 | Performance on a Pi 3B: PPPP hot path, history pages, one camera transcode, a Pi-friendly timelapse encoder |
| v1.16.0 | Code quality and structure: blueprints and a service layer, ES modules, blocking lint, coverage floor, type checking |
| v1.17.0 | Operations and deployment: gunicorn, systemd unit and limits, disk quotas, health and metrics endpoints, hash-verified installs, a non-root container |
| v1.18.0 | An opt-in local MQTT broker (cloud independence for MQTT), LAN search across networks, a manual printer IP |
| v1.19.0 | OctoPrint-compatible API with scoped application keys |
| v1.20.0 to v1.22.0 | OctoPrint 2.0 connector plugin, desktop apps, Wi-Fi signal and ranked features |
| v2.0.0 | Breaking changes, with a migration guide |
| v2.x to v3.0.0 | An API-first backend, a native Home Assistant integration, camera work, and a new web portal (provisional) |

Version numbers match upstream's on purpose: each release here contains everything in upstream's
release of the same number, and adds this fork's work on top (for example, v1.13.0 here also has
the cloud safety net).

What this fork changes relative to upstream is listed in the [CHANGELOG](CHANGELOG.md).
Fixes that apply upstream are offered there too, as pull requests to Django1982.

---

## Contents

- [This fork: status and roadmap](#this-fork-status-and-roadmap)
- [What you can do with it](#what-you-can-do-with-it)
- [Install](#install)
- [Connect your account](#connect-your-account)
- [Everyday use](#everyday-use)
- [Configuration](#configuration)
- [Integrations](#integrations)
- [Networking and firewalls](#networking-and-firewalls)
- [Development](#development)
- [Lineage and attribution](#lineage-and-attribution)
- [Legal](#legal)

---

## What you can do with it

Grouped by what you are actually trying to accomplish, rather than by subsystem.

| Area | Capabilities |
|---|---|
| **Printing** | Send jobs straight from PrusaSlicer, SuperSlicer, OrcaSlicer or Bambu Studio; upload G-code; start prints from printer or USB storage; reprint archived jobs |
| **Monitoring** | Live status, temperatures, progress and current layer; filament state; sticky alerts across printers; live console viewer on the Home page |
| **History** | Automatic SQLite-backed record of every print — filename, timestamps, duration, result, thumbnails — with selective delete and one-click reprint |
| **Camera** | Stream the built-in printer camera; optional external feeds (RTSP / HTTP / MJPEG); manual snapshots saved to a gallery |
| **Timelapse** | Automatic capture during prints with pause / resume / stop, per-printer camera source, partial save on failure, MP4 assembly at print end |
| **Multi-printer** | Per-printer status, controls, history, media and settings |
| **Filament** | Guided swap flow — home, raise Z, park, heat, unload, prompt, load, purge, cool — with per-profile temperature settings |
| **Diagnostics** | Raw G-code console; low-level MQTT / PPPP / HTTPS access; bed level heatmap via `M420 V`; debug tab with state inspector and event simulation |
| **Alerting** | Push notifications through [Apprise](https://github.com/caronc/apprise) on start, finish, failure, upload and progress, optionally with a camera image |
| **Home Assistant** | MQTT Discovery for state, temperatures, progress, light control and camera |
| **Cloud independence** | Back up and restore the keys the cloud issued, set up without the cloud, and (opt-in) run MQTT through your own broker instead of Anker's |
| **Security** | Optional API key gating write operations and sensitive endpoints |

---

## Install

Pick **one** method.

<details open>
<summary><b>From Git</b> — recommended</summary>

```sh
git clone --recursive https://github.com/doublegate/ankermake-m5-protocol.git
cd ankermake-m5-protocol
pip install -r requirements.txt
./ankerctl.py webserver run
```

The `--recursive` matters: `transwarp/` is a submodule. If you already cloned without it,
run `git submodule update --init`.

Full walkthrough: [documentation/install-from-git.md](documentation/install-from-git.md)
</details>

<details>
<summary><b>From Docker</b> — Linux only</summary>

```sh
# Build, matching the container user to your host user
docker build -t ankerctl:local --build-arg UID=$(id -u) --build-arg GID=$(id -g) .

cp .env.example .env        # then edit to taste
docker compose up
```

Host networking is required — PPPP is an asymmetric UDP protocol and will not survive
a bridge network. The container runs as the unprivileged `ankerctl` user with no capabilities;
upgrading from 1.16 or earlier with a bind mount owned by another user needs a one-time step
([volume ownership](documentation/install-from-docker.md#upgrading-from-116-or-earlier-volume-ownership)).

Full walkthrough: [documentation/install-from-docker.md](documentation/install-from-docker.md)
</details>

<details>
<summary><b>As a systemd service</b> — Linux, e.g. a Raspberry Pi</summary>

A unit with graceful shutdown, memory and CPU limits and sandboxing, an optional logrotate
configuration and the install steps are in [`packaging/linux/`](packaging/linux/README.md).
</details>

<details>
<summary><b>As a Home Assistant add-on</b></summary>

Add this repository as a Home Assistant add-on source and install from there. See
[`hassio-addon/`](hassio-addon/).
</details>

<details>
<summary><b>As a standalone bundle</b> — no Python needed</summary>

Each [release](https://github.com/doublegate/ankermake-m5-protocol/releases) has PyInstaller
bundles for Linux (amd64, arm64), Windows (amd64) and macOS (Intel, Apple silicon). Unpack one
and run `ankerctl webserver run` (`ankerctl.exe` on Windows). The bundles do not include
`ffmpeg`; install it separately for snapshots and timelapses. There is no 32-bit ARM bundle:
on 32-bit Raspberry Pi OS install from Git.
</details>

Once running, open **http://localhost:4470** in a browser on the same machine.

`webserver run` serves with gunicorn (one process, a bounded thread pool, a clean stop on
SIGTERM) where it is installed, and with Flask's development server on Windows or with
`--server werkzeug`; see [ADR 0001](docs/agents/adr/0001-production-web-server.md).

---

## Connect your account

`ankerctl` needs your AnkerMake account data before it can reach a printer. Three routes,
easiest first:

### 1. Straight from the web UI

Go to **Setup -> Account** and click **Import From eufyMake Studio**. This reads an open
eufyMake Studio session on the same machine. If that finds nothing, upload a login file
from the same page.

### 2. Sign in directly

Also on **Setup -> Account** — enter your email and password. Inputs are trimmed, country
codes normalised, and failures keep you on the page with a clear banner.

### 3. From the command line

```sh
./ankerctl.py config import                    # tries the default path for your OS
./ankerctl.py config import path/to/login.json # or point at it explicitly
```

Understands both legacy `login.json` / `user_info` files and the newer **eufyMake Studio
Windows WebView LevelDB cache** (`.ldb`). On Windows it prefers the newest usable slicer
session rather than a stale cache blob, and can recover some truncated auth tokens by
validating candidate prefixes against the API.

Check what landed with `./ankerctl.py config show`.

> [!CAUTION]
> Your cached login is **credential material**. The `user_id` field authenticates to the
> MQTT broker and effectively works as a password — which is why `config show` redacts it
> on screen. Never commit `login.json` or paste `config show` output into an issue.

### Back up the keys the cloud issued

Anker has stopped making 3D printers, and the cloud login is the only way ankerctl gets a
printer's MQTT and PPPP keys. Keep a backup:

```sh
./ankerctl.py config export --output ankerctl-backup.ankerctl --encrypt
```

The archive holds `default.json`, the print history and the filament profiles (copied with
SQLite's online backup API, so it is safe while the web server runs). It is created with mode
0600 and never overwrites an existing file. `--encrypt` asks for a passphrase (or reads
`ANKERCTL_BACKUP_PASSPHRASE`); without it the keys are stored in clear. Field-by-field
background: `docs/agents/cloud-issued-credentials.md`. It also holds `octoprint_upnp_uuid` (Home
Assistant's ID for ankerctl), and, **only when encrypted**, the OctoPrint application keys
(`octoprint_app_keys.json` and its secret): an unencrypted archive never carries or installs
them, so after restoring one, pair the apps again. `camera_token.key` and `flask_secret.key` are
never backed up (they are regenerated). Importing a backup trusts everything in it, including its
application keys: only import your own backups. The import lists the keys it installed (ID and
name); review them afterwards under Setup -> OctoPrint Apps and revoke any you don't recognise.

Restore it on a fresh install, or after a mistake, with no cloud call:

```sh
./ankerctl.py config import --input ankerctl-backup.ankerctl
```

It asks before replacing an existing configuration (`--yes` skips the question) and first
saves the current config and databases as an archive in the config directory's `backups/`
folder.

The same is in the web UI under **Setup -> Account -> Backup and Restore**. The web export is
always encrypted and needs an API key to be set first (`config set-password`).

### Set up without the cloud

If you hold the printer's keys (from a backup, or an earlier `config show`/export) but the
cloud login is not available, enter them directly. Nothing is sent anywhere:

```sh
./ankerctl.py config manual --sn <SERIAL> --p2p-duid <PREFIX-123456-CHECK> --ip <printer IP> --region eu
```

The MQTT key, PPPP key, account user ID and email are then prompted for with hidden input. The
user ID and email are optional: Anker's MQTT broker needs both, and live video needs the user
ID. The IP is optional too (`pppp lan-search` finds the printer). Each value is checked
against its format, and an existing configuration is replaced only after confirmation.
The same form is in the web UI under **Setup -> Account -> Offline / manual**.

When the printer's address changes, **Setup -> Refresh Printer IP -> Find Printer on LAN**
searches every local network the host is on (on Linux, each interface's broadcast address as
well as `255.255.255.255`, so a printer on a second network such as a Pi-hosted access point is
found too). If the search cannot reach the printer, type its IPv4 address in the same card and
click **Save IP**. Either way, **Reload Services** afterwards to reconnect.

### A local MQTT broker instead of Anker's (opt-in)

Live status and printer controls travel over MQTT, through Anker's cloud broker by default.
`ANKERCTL_MQTT_BROKER=local` points ankerctl at a Mosquitto you run instead, verified against
your own CA (host name included) and with its own broker account; the printer reaches it
through a DNS rewrite of Anker's MQTT names plus a redirect of TCP 8789 (it falls back to
Anker's broker by IP address). `docker-compose_offline.yaml` and `offline/` set up a hardened
broker (TLS only, no anonymous clients, an ACL that keeps each printer to its own topics);
[OctoPrint-RPi](https://doublegate.github.io/OctoPrint-RPi/operations/local-mqtt-broker.html)
provisions the whole stack on a Raspberry Pi, with an access point just for the printer. Setup's
**Printer MQTT Broker** card shows which broker is in use and whether ankerctl and the printer are
connected. Setting it back to `cloud` and restarting returns to Anker's broker.

Confirmed with an M5 on firmware V8111 (other firmware is untested). The printer still needs
internet to finish its Wi-Fi setup in the Anker app, and that setup can give it a new MQTT key:
fetch the configuration again afterwards and refresh the key backup. Details, day-to-day
behaviour and troubleshooting: [documentation/local-mqtt-broker.md](documentation/local-mqtt-broker.md).

---

## Everyday use

The web server must be running for the UI, slicer uploads, and every browser-based control.

```sh
./ankerctl.py webserver run
```

### Sending prints from a slicer

Configure your slicer's print host to point at `ankerctl`, then use **Send and Print** —
jobs are uploaded for immediate printing rather than stored for later. Per-slicer setup
lives on the **Instructions** page inside the web UI.

ankerctl answers the slicers as an OctoPrint server would (host type **OctoPrint**). Which
parts of OctoPrint's REST API it serves, how errors look and how each client is set up:
[`documentation/octoprint-api.md`](documentation/octoprint-api.md). Dashboards and apps such as
Home Assistant and Cura can also pause, resume and cancel prints, set temperatures, home, jog and
send G-code through it (with the same guards as the web UI). Give each slicer or app its
own **application key** (Setup -> OctoPrint Apps: scoped, revocable, or paired with one click from
Cura and Home Assistant) instead of the admin key. Every upload is also kept in the print archive
(within `PRINT_HISTORY_MAX_ARCHIVE_MB`), where OctoPrint clients list, select, print and delete it.

![Screenshot of PrusaSlicer](/static/img/setup/prusaslicer-2.png "PrusaSlicer host setup")

### From the command line

```sh
./ankerctl.py webserver run                       # start the web UI
./ankerctl.py pppp lan-search                     # find printers on the LAN (every local network)
./ankerctl.py mqtt monitor                        # watch MQTT events
./ankerctl.py mqtt gcode                          # interactive G-code prompt
./ankerctl.py mqtt rename-printer BoatyMcBoatFace # rename
./ankerctl.py pppp print-file boaty.gcode         # print a file
./ankerctl.py pppp capture-video -m 4mb out.h264  # grab camera video
./ankerctl.py -p 1 <command>                      # target a specific printer by index
```

Every command takes `-h`.

---

## Configuration

Configuration is environment-driven. Copy [`.env.example`](.env.example) to `.env` and Docker
Compose picks it up automatically. Every variable, with its default, is listed in
[`docs/agents/configuration.md`](docs/agents/configuration.md#environment-variables); that
reference, `.env.example` and the table below are generated from `cli/env_registry.py`.

The ones most people touch:

<!-- env-registry:begin (generated by scripts/gen_env_docs.py from cli/env_registry.py) -->

| Variable | Default | What it does |
|---|---|---|
| `FLASK_HOST` | `127.0.0.1` | Address the web server binds to; `0.0.0.0` makes it reachable from the LAN (the Docker image sets `0.0.0.0`). |
| `FLASK_PORT` | `4470` | Web server port. |
| `FLASK_SECRET_KEY` | *generated* | Session cookie secret. Unset: generated once and kept in `<config dir>/flask_secret.key`, so sessions survive restarts. Generate one with `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`. A placeholder here would be a published signing key, so the template leaves it unset. |
| `UPLOAD_MAX_MB` | `512` | Largest accepted upload, in MB (minimum 1). |
| `ANKERCTL_API_KEY` | *unset* | Enables API-key authentication for write operations and sensitive endpoints; takes precedence over the key stored in the config file. Unset: no authentication. At least 16 letters, digits, `-` or `_`; generate one with `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`. |
| `FLASK_PERMANENT_SESSION_LIFETIME` | 31536000 (365 days) | How long a browser stays signed in after `?apikey=`, in seconds (minimum 1). |
| `PRINTER_INDEX` | `0` | Which configured printer is active. When set, it also locks the web UI's printer selector (`POST /api/printers/active` answers 403). |
| `UPLOAD_RATE_MBPS` | `10` | Transfer rate to the printer in Mbit/s: one of 5, 10, 25, 50, 100. Overrides the per-printer setting. |
| `ANKERCTL_LOG_DIR` | /logs if that directory exists, else unset | Directory for the log files (`ankerctl.log`, `mqtt.log`, `web.log`, ...). Set but empty: no file logging. |
| `ANKERCTL_DEV_MODE` | `false` | `1`/`true`/`yes`/`on` enables the Debug tab and `/api/debug/*` (development only). |
| `PRINT_HISTORY_RETENTION_DAYS` | `90` | Days a history entry is kept. |
| `PRINT_HISTORY_MAX_ENTRIES` | `500` | Most history entries kept. |
| `PRINT_HISTORY_MAX_ARCHIVE_MB` | 0 (no quota) | Most MB of uploaded G-code kept for reprinting (`gcode_archive/`). Over it, the oldest prints lose their stored G-code (their history entries stay); a running print's file is never removed. Checked when a print starts and on every upload: an upload that does not fit even after pruning is refused (507) unless it is printed right away (then it is not archived). |
| `TIMELAPSE_ENABLED` | `false` | Automatic timelapse capture (needs `ffmpeg`). |
| `TIMELAPSE_MAX_STORAGE_MB` | 0 (no quota) | Most MB of finished timelapse media kept per printer (videos, their frames, saved snapshots). Over it the oldest go first; the newest video with its frames, the newest snapshot collection and a capture in progress are never removed. |

<!-- env-registry:end -->

Apprise (`APPRISE_*`), Home Assistant (`HA_MQTT_*`, `HA_BASE_URL`, `HA_TOKEN`), the remaining
timelapse settings and the filament-service tuning are in the full reference.

### Locking it down with an API key

Optional, and off by default for backward compatibility. When set, **write operations and
sensitive endpoints** require the key while the read-only UI stays viewable.

```sh
./ankerctl.py config set-password                # generate a random key
./ankerctl.py config set-password my-secret-key  # or choose one
./ankerctl.py config remove-password             # turn it back off
```

Or set `ANKERCTL_API_KEY` in `.env`. Slicers send it as the `X-Api-Key` header; in a
browser, append `?apikey=your-key` once and a session cookie is set for you. It lasts 365
days, renewed on each visit, and survives closing the browser. Changing the key logs out
every browser that used the old one.

> [!TIP]
> Set an API key before binding to `0.0.0.0`. Without one, anything on your network can
> drive your printer.

---

## Integrations

<details>
<summary><b>Home Assistant</b> via MQTT Discovery</summary>

Needs an MQTT broker (Mosquitto or similar) reachable by both `ankerctl` and Home Assistant.
Configure the `HA_MQTT_*` variables, or use **Setup -> Home Assistant** in the web UI.

Published: print progress, state, filename, speed and layer; nozzle and bed temperatures;
elapsed and remaining time; MQTT and PPPP connectivity as binary sensors; the printer light
as a two-way switch; and a camera entity.

Endpoints: `GET` / `POST /api/settings/mqtt`
</details>

<details>
<summary><b>Apprise</b> push notifications</summary>

Point `APPRISE_SERVER_URL` at an Apprise API server and set `APPRISE_ENABLED=true`. Each
event — started, finished, failed, uploaded, progress — toggles independently, and progress
notifications can carry a live camera snapshot (falling back to the G-code preview if
capture fails).
</details>

<details>
<summary><b>Timelapse</b></summary>

Set `TIMELAPSE_ENABLED=true` and install `ffmpeg`. Capture starts with the print and
assembles an MP4 at the end; a failed print still saves what it got. Camera source is
per-printer (`follow`, the printer camera, or an external feed), and light behaviour during
capture is configurable. Frames and manual snapshots share the **Snapshots** gallery but are
retained separately (each kind up to `TIMELAPSE_MAX_VIDEOS`), so snapshots never evict a
print's frames. `TIMELAPSE_MAX_STORAGE_MB` caps the space they take (oldest first),
`TIMELAPSE_KEEP_RAW_FRAMES=false` drops a print's frames once its video exists, and nothing is
written below the free-space floor (`ANKERCTL_MIN_FREE_MB`). `GET /api/snapshot` only returns a JPEG; it archives into the gallery only with
`?save=1` (the UI's Snapshot button), so Home Assistant polling it as a still image writes nothing.
</details>

<details>
<summary><b>Monitoring</b> — readiness and Prometheus metrics</summary>

`GET /api/health` is the public liveness probe. `GET /api/health/details` (JSON; 503 when not
configured or stopping) and `GET /metrics` (Prometheus text format) report service states, each
printer's MQTT link age, print progress and temperatures, free disk space, memory and uptime,
without `ANKERCTL_DEV_MODE`; the JSON also names the MQTT broker in use (`mqtt_broker`) and
whether each printer is talking to it (`online`). Both need the API key when one is set
(`X-Api-Key` header) and carry no serial numbers, printer addresses or file names. Details and a scrape job:
[`docs/agents/configuration.md`](docs/agents/configuration.md#monitoring-readiness-details-and-prometheus-metrics).
</details>

---

## Networking and firewalls

PPPP is asymmetric UDP. Each LAN session, IP probe and discovery broadcast uses its own
OS-assigned local UDP port and talks to the printer's UDP `32108`; a session accepts packets
only from the printer it opened. That lets one printer record a timelapse while another
receives an upload, and LAN search work while video streams. (Earlier versions bound every
socket to local `32108` with `SO_REUSEADDR`, so sockets stole each other's replies; upstream
Django1982 PR #110 replaced that design.)

A stateful firewall normally passes replies to directed requests. Replies to the discovery
**broadcast** are not tracked as replies, so allow incoming UDP from each printer, and TCP
`4470` for the web UI and slicer uploads, as root:

```text
ufw allow in proto udp from <printer-ip> to any
ufw allow in proto tcp to any port 4470
```

Repeat the UDP rule per printer, and give printers DHCP reservations so the addresses stay put.
Do not open all incoming UDP. Cloud (WAN) sessions use OS-assigned ports and send to remote UDP
`32100`; their replies are covered by stateful rules.

To pin the local ports instead, set `PPPP_LOCAL_PORT_RANGE` to `LOW-HIGH`
(for example `32109-32140`). Every LAN session, probe and discovery socket then binds the
first free port in that range, still one port per session, so a firewall can allow just the
range instead of all UDP from the printer:

```text
ufw allow in proto udp from <printer-ip> to any port 32109:32140
```

The range must lie within `1024-65535` and must not contain `32108`; anything else is rejected
with an error naming the variable. Size it for the sessions you run at once (each printer's
video or upload, plus probes and discovery): when every port is taken, a new session fails with
a "no free UDP port" error. Leave it unset to keep OS-assigned ports. Cloud (WAN) sessions are
not affected.

If discovery still hangs at *Connecting*, check that the printer shares a broadcast domain
with the host (no router or VLAN in between) and that the firewall allows UDP from that
printer.

Background: the earlier fixed-port design is kept for historical context in
[`documentation/issue77_code_fix.md`](documentation/issue77_code_fix.md).

---

## Development

```sh
make check        # compileall + pytest, the same gate CI runs
python -m pytest  # tests alone
make coverage     # statement coverage; fails below the floor CI enforces (needs `coverage`)
make lint         # ruff check (incl. complexity ceiling C901 <= 20) + ruff format --check (ruff pinned in requirements-dev.txt)
make typecheck    # mypy over the annotated interfaces (mypy pinned in requirements-dev.txt)
make env-docs     # regenerate the environment-variable docs from cli/env_registry.py
```

CI runs this across Python 3.13, 3.14 and 3.15 plus a Docker build and a container smoke test
(`scripts/container_smoke.sh`: non-root start, bind address, the Home Assistant app image) on
every push and PR, and
fails when statement coverage drops below the floor (`COVERAGE_FLOOR` in the `Makefile`, 83%)
or when `make lint` finds a ruff finding or an unformatted file, or `make typecheck` a type error.

The OctoPrint-compatible API is checked against responses recorded from a real OctoPrint 2.0.3
(`tests/test_octoprint_contract.py`, fixture `tests/data/octoprint_2_0_3_responses.json`); to
record them again, run `scripts/record_octoprint_responses.py` against a throwaway, loopback-only
OctoPrint (setup in its docstring; keep that environment outside the repository).

Some files are **generated, not hand-written** — `libflagship/pppp.py`, `libflagship/mqtt.py`,
`libflagship/amtypes.py` and the web UI's `static/js/core/mqtt-msg-type.js` (the MQTT command
types) are produced by [`transwarp`](https://github.com/chrivers/transwarp) from
`specification/*.stf`. Edit the spec or the template in `templates/`, then:

```sh
make install-tools   # first time: init the submodule and install transwarp
make diff            # preview what regeneration would change
make update          # regenerate
```

Editing those four files directly will be undone the next time anyone runs `make update`.

More: [`documentation/developer-docs/libflagship.md`](documentation/developer-docs/libflagship.md)
· [`AGENTS.md`](AGENTS.md) for repository conventions.

---

## Lineage and attribution

`ankerctl` is GPLv3 Free Software with a branching history. This fork stands on all of it,
and the work below is overwhelmingly other people's.

```text
Ankermgmt/ankermake-m5-protocol          original — Christian Iversen (@chrivers) et al.
├── anselor/ankermake-m5-protocol        "exiles" fork — Eric Lin (@anselor)
│   └── doublegate/...                   this fork started here (re-parented 2026-12-08)
└── Django1982/ankermake-m5-protocol     Daniel Heinen — upstream and GitHub fork parent
    └── doublegate/ankermake-m5-protocol  <- you are here
```

| Repository | Maintainer | Contribution |
|---|---|---|
| [Ankermgmt](https://github.com/Ankermgmt/ankermake-m5-protocol) | Christian Iversen ([@chrivers](https://github.com/chrivers)) and contributors | **The original.** Reverse-engineered the PPPP, MQTT and HTTP protocols and wrote `ankerctl` and `libflagship` — the foundation everything here rests on. |
| [Django1982](https://github.com/Django1982/ankermake-m5-protocol) | Daniel Heinen ([@Django1982](https://github.com/Django1982)) and contributors | **The baseline this fork tracks.** Timelapse, snapshot gallery, print history, external cameras, guided filament swap, Apprise and Home Assistant integration, API-key auth, the Home Assistant add-on, the test suite, and the CI that runs it. Nearly every feature documented above. |
| [anselor](https://github.com/anselor/ankermake-m5-protocol) | Eric Lin ([@anselor](https://github.com/anselor)) and contributors | The "exiles" continuation, and this fork's original parent until GitHub re-parented it to Django1982 on 2026-12-08 — carrying M5C support, web login, printer IP updating and Docker packaging through a quiet period upstream. |
| [doublegate](https://github.com/doublegate/ankermake-m5-protocol) | [@doublegate](https://github.com/doublegate) | **This fork.** Maintenance and the release train in [This fork: status and roadmap](#this-fork-status-and-roadmap): fixes contributed back upstream, Python 3.13 modernization, and the Raspberry Pi deployment in [OctoPrint-RPi](https://github.com/doublegate/OctoPrint-RPi). |

Individual contributors across the inherited history include Christian Iversen, Daniel
Heinen, Billy Bryant, Thomas Reitmayr, Eric Lin, secprepper, Spencer Owen, LazeMSS,
just-trey, Austin Dennis, Michael Toner, Tero Kivinen, Chase Peeler, Koen van Zuijlen,
Leif Lang, Sondre Grønås, snoj and others. The authoritative list is the commit history:

```sh
git shortlog -sne
```

### Tracking upstream

```sh
git remote add django https://github.com/Django1982/ankermake-m5-protocol.git
git fetch django
git log --oneline django/master..HEAD    # what this fork changed
```

---

## Legal

This project is **not** endorsed by, affiliated with, or supported by AnkerMake or eufyMake.
Everything here was gathered by reverse engineering from publicly available knowledge and
resources. The goal is to make the AnkerMake M5 usable with Free and Open Source Software.

Licensed under the [GNU GPLv3](LICENSE), copyright © 2023 Christian Iversen.

This fork is distributed under that same GPLv3. The original copyright notice is retained
in full; modifications made in this fork and in the upstream forks it builds on are the
copyright of their respective authors and are likewise released under the GPLv3. If you
redistribute this software, modified or not, you must pass on these same freedoms.

Some icons from [IconFinder](https://www.iconfinder.com/iconsets/3d-printing-line), licensed
under [Creative Commons](https://creativecommons.org/licenses/by/3.0/).
