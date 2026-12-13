<!-- Managed by Master-Claude. Universal rules come from the imported/inlined core.
     Edit only inside the MC-PROJECT block; mc-sync overwrites everything else. -->
<!-- mc-core: 0.2.0 | mode=import | lang=python -->
# AGENTS.md — ankermake-m5-protocol

@~/.claude/master-core/AGENTS.base.md
@~/.claude/master-core/lang/python.md
@~/.claude/master-core/modules/10-commits-and-versioning.md
@~/.claude/master-core/modules/20-testing-and-accuracy.md
@~/.claude/master-core/modules/30-quality-gates.md
@~/.claude/master-core/modules/40-docs-and-adrs.md
@~/.claude/master-core/modules/50-architecture-patterns.md
@~/.claude/master-core/modules/60-security.md
@~/.claude/master-core/modules/70-release-ceremony.md
@~/.claude/master-core/modules/80-phase-sprint-workflow.md
@~/.claude/master-core/modules/90-multi-language-integration.md
@~/.claude/master-core/modules/91-agent-system-architecture.md
@~/.claude/master-core/modules/95-named-pattern-library.md

<<< MC-PROJECT-START >>>

## Project: ankermake-m5-protocol (`ankerctl`)

`ankerctl` is a CLI and Flask web UI for monitoring, controlling and printing to AnkerMake
M5 / M5C printers without Anker's closed-source software. It ships `libflagship`, the
protocol library (PPPP, MQTT, HTTP) it is built on, in the same repository.

**License:** GPL-3.0 · **Python:** >= 3.13 · **Entry point:** `ankerctl.py`

> This file is the single source of agent guidance for this repository. `CLAUDE.md` and
> `GEMINI.md` are symlinks to it. It combines the upstream `CLAUDE.md` and `GEMINI.md`
> with this fork's own findings; universal engineering rules come from the shared
> Master-Claude core imported above and are deliberately not repeated here.

### Quick reference

| | |
|---|---|
| **Install** | `pip install -r requirements.txt` (clone with `--recursive`; `transwarp/` is a submodule) |
| **Run** | `./ankerctl.py webserver run` -> http://localhost:4470 · `./ankerctl.py --help` |
| **Test** | `make check` (compileall + pytest) — the gate CI runs. `python -m pytest -q` for tests alone; `make coverage` for the CI coverage floor |
| **Regenerate** | `make diff` to preview, `make update` to write (see Build System below); `make env-docs` after changing `cli/env_registry.py` |
| **Lint** | `make lint` (`ruff check .` + `ruff format --check .`, ruff pinned in `requirements-dev.txt`) — blocking in CI, including a complexity ceiling (`C901`, max 20, no exemptions). Deliberate exceptions take `# noqa: CODE -- reason` |
| **Types** | `make typecheck` (mypy, pinned in `requirements-dev.txt`, scope in `[tool.mypy]`) — blocking in CI; public functions in `cli/`, `libflagship/` (hand-written) and `web/`, the Flask views and `ankerctl.py`'s CLI commands are annotated; `Config.account` is `Account \| None` |

### Fork lineage

This repository is `doublegate/ankermake-m5-protocol`. On 2026-09-12 it **adopted the
`Django1982/ankermake-m5-protocol` tree as its baseline**, replacing its previous descent
from `anselor/ankermake-m5-protocol` (the "exiles" line). Both are forks of the original
`Ankermgmt/ankermake-m5-protocol` by Christian Iversen. On 2026-12-08 GitHub re-parented this
repository to `Django1982/ankermake-m5-protocol`, so it is listed as Django1982's fork. GPL-3.0 throughout — upstream
copyright notices must be preserved. Full credits: README "Lineage and attribution".

Remotes: `origin` = doublegate · `django` = Django1982 (tracked upstream) · `upstream` =
anselor (historical). This fork's own divergence: `git log --oneline django/master..HEAD`.

## Architecture

The project follows a three-tier architecture:

1. **Protocol Layer** (`libflagship/`) - Binary protocol implementations
2. **API Layer** (`cli/` + `web/`) - User-facing interfaces
3. **UI Layer** (`static/`) - Web-based control panel

### Key Protocols

- **MQTT**: Encrypted (AES-256-CBC) topic-based messaging through Anker's cloud broker, or (opt-in, `ANKERCTL_MQTT_BROKER=local`) a local Mosquitto
- **PPPP**: Asymmetric UDP-based peer-to-peer protocol for LAN communication and file transfer
- **HTTP**: RESTful API for authentication and device management

## Directory Structure

| Path | Contents |
|---|---|
| `ankerctl.py` | CLI entry point; Click groups `mqtt`, `pppp`, `http`, `config`, `webserver` |
| `libflagship/` | Protocol layer — `pppp.py`/`ppppapi.py`, `lanbroadcast.py` (LAN-search broadcast targets), `mqtt.py`/`mqttapi.py`, `httpapi.py`, `seccode.py` + `megajank.py` (crypto), `logincache.py`, `cyclic.py` |
| `cli/` | CLI-side helpers — config, model, logfmt, country codes, version check; `broker.py` which MQTT broker to use (cloud or the opt-in local one) and its settings; `env_registry.py` the one list of environment variables |
| `web/` | Flask app. `__init__.py` creates and configures the app, registers the blueprints and holds `webserver()`; `routes/` the blueprints, one module per area (`config` page/setup/backup/reload, `printer`, `files`, `octoprint` the OctoPrint-compatible API (payloads in `octoprint.py`, see `documentation/octoprint-api.md`), `appkeys` its application keys and pairing (store and pairing state in `appkeys.py`), `camera`, `history`, `timelapse`, `filaments`, `settings`, `ws` WebSockets, `debug`, `health` readiness details and `/metrics`); `auth.py` the API key, sessions, lockout, internal video and camera tokens and the app-wide request checks (blueprint `auth`, hooks only); `runtime.py` the shared runtime state (bound app, per-printer service names and accessors, printer selection, ffmpeg lookup); `lifecycle.py` service registration and database reopening; `printer_ops.py` the one-shot MQTT printer queries and Z-offset helpers (the service layer handlers call, ARCH-02); `filament_swap.py` the filament service and guided swap; `previews.py` the preview image proxy; `snapshot.py` camera snapshots through the local `/video` route (route, Apprise, timelapse); `logbuffers.py` the console log and alert buffers; `health.py` the readiness report and Prometheus metrics; `server.py` the HTTP server (gunicorn or Flask's development server) and SIGTERM/SIGINT shutdown; `web/lib/service.py` the service framework; `web/lib/sqlite_store.py` the SQLite store base class; `web/lib/storage.py` the free-space floor and byte quotas (archive, timelapse) |
| `web/service/` | Long-lived workers — `mqtt`, `pppp`, `video`, `filetransfer`, `filament`, `history`, `homeassistant`, `timelapse` |
| `static/` | Web UI assets **and** the Jinja templates (see the `template_folder` gotcha below) |
| `static/js/` | Web UI JavaScript: ES modules, no build step — `main.js` (entry, loaded with `<script type="module">`), `core/` (shared helpers, `apiFetch()` in `http.js`, `AutoWebSocket`, printer selection), `tabs/` (one module per tab) |
| `templates/` | transwarp codegen templates — nothing to do with Flask |
| `specification/` | `.stf` protocol specs, the codegen input |
| `tests/` | pytest suite, ~110 modules (see `docs/agents/development.md` for coverage) |
| `hassio-addon/` | Home Assistant add-on packaging |
| `offline/` | Local MQTT broker (Mosquitto): hardened config, ACL, certificate and account scripts (documentation/local-mqtt-broker.md) |
| `examples/` | Standalone protocol scripts |
| `packaging/` | PyInstaller spec and assets; `linux/` the systemd unit and logrotate configuration |
| `benchmarks/` | Benchmark scripts (PPPP hot path, history, uploads, web requests, web server) |
| `documentation/` | Install guides and developer docs |

## Reference docs (read when the task touches the topic; not imported)

- `docs/agents/development.md` — Makefile/codegen commands, run and install commands, full CLI reference, smoke tests, coding style (Python/JS), testing guidelines and example scripts.
- `docs/agents/configuration.md` — config storage paths, sensitive data, every environment variable (generated from `cli/env_registry.py`, the one list of them; a variable the code reads but the registry lacks fails `tests/test_env_registry.py`), Docker build/networking/volumes/health check.
- `docs/agents/web-api-and-services.md` — Web API auth rules and protected GET paths, multi-printer routing, per-printer service instances, MqttQueue/PPPP/Video/FileTransfer/History/Timelapse/HA/Filament service notes, Service and ServiceManager framework.
- `docs/agents/patterns-and-tasks.md` — Click/env/MQTT/GCode-dump/PPPP/WebSocket/logging idioms, MQTT message flow, protocol quick reference (topics, command and notification types), how to add CLI commands, MQTT types, web routes, services, debug endpoints, protocol definitions.
- `docs/agents/cloud-issued-credentials.md` — every `default.json` field, which cloud call issues it, and which LAN features need it (MQTT key, PPPP DUID/key, IP, SN) versus cloud-only fields.
- `docs/agents/features.md` — Apprise, print history, timelapse, Home Assistant, filament profiles (All-Metal Hotend bounds, swap wizard), printer selector, debug tab, bed level map.
- `docs/agents/adr/` — architecture decision records (0001: gunicorn as the production web server).
- `docs/history/AGENTS-archive.md` — per-endpoint Web API tables archived 2026-10-07 (stale; `tests/data/route_inventory.json` is the live list).
- `docs/history/removed-working-docs.md` — the planning, progress and review documents removed in v1.16.0 and where their last version is.

### Docker networking

**CRITICAL:** Docker deployment requires `network_mode: host` due to PPPP's asymmetric UDP protocol. This currently limits Docker support to Linux hosts only.

## Commit and PR Guidelines

- **Commit style is a deliberate split, not a contradiction.** The shared core mandates
  Conventional Commits (`type(scope): subject`) and this fork's own commits follow it.
  Upstream's history uses short sentence-case subjects naming the affected area ("Fix PPPP
  file upload reply handling"), sometimes with an issue ID. Do not rewrite upstream commits
  to match, and do not infer from `git log` that Conventional Commits are unwanted here —
  the log is mostly someone else's work.
- Keep each commit to one focused logical change, and name the affected area.
- PRs carry a brief summary, testing notes, and screenshots for UI changes.
- Prefer editing existing files over creating new ones, and match the surrounding module's
  layout and naming rather than importing a new idiom.

## Security Notes

- Configuration files contain sensitive authentication tokens
- Use `--insecure/-k` flag only for debugging, never in production
- The MQTT `RECOVER_FACTORY` command requires `--force` flag as a safety measure
- Log viewer (`/api/debug/logs/<filename>`) has path-traversal protection (rejects `/`, `\`, `..`)
- **Auth model has no setup-time exemption**: once an API key is configured (env var or config
  file), it is required on every write, including first-run setup endpoints. Only the complete
  absence of a configured key disables auth entirely — see Authentication Rules under Web API Reference.
- **Nozzle temperature is bounded server-side** on every path that sets a target from a stored
  profile or the Filament Service (260°C stock / 300°C with All-Metal Hotend enabled, bed 100°C) —
  see the All-Metal Hotend note under Filament Profiles. Raw GCode sent through
  `POST /api/printer/gcode` is **not** intercepted for `M104`/`M140` values; that endpoint is
  explicitly the "expert" escape hatch and bypasses the profile-level temperature clamp.
- Z-offset writes (`POST /api/printer/z-offset`, `.../nudge`) are clamped to ±2.0mm
  (`Z_OFFSET_MIN_MM`/`_MAX_MM` in `web/printer_ops.py`) — there is no Anker-documented safe range,
  this bound exists specifically to prevent driving the nozzle into the bed.

## Gotchas and institutional knowledge

Things that have actually cost time here. Most are not visible from the code.

- **Flask's `template_folder` is `static/`, not `templates/`.** `web/__init__.py` constructs
  `Flask(..., static_folder="static", template_folder="static")`, so the Jinja templates are
  `static/base.html`, `static/index.html`, `static/macro.html`, `static/tabs/`. The root
  `templates/` directory holds transwarp codegen templates exclusively. Check which you mean
  before editing — the names invite exactly the wrong guess.

- **The UI JavaScript is ES modules under `static/js/`, run without a build step.** Each
  module only declares things at import time; the code that touches the page (event bindings,
  first loads, sockets) is in its exported `init()`, which `static/js/main.js` calls on DOM
  ready. Keep it that way: the tests import the modules in node (`tests/_frontend_js.py`), and
  `script-src 'self'` forbids inline scripts. An imported binding is read-only, so state that
  another module changes needs a setter in its owning module (see
  `setExternalCameraPreviewFlag`). Requests go through `apiFetch()` (`core/http.js`), not
  `fetch()`: it encodes JSON bodies and returns `{ resp, data, error }` with the server's error
  message; a test fails on any other `fetch(` call.

- **Four files are generated, not hand-written:** `libflagship/pppp.py`, `libflagship/mqtt.py`,
  `libflagship/amtypes.py` and `static/js/core/mqtt-msg-type.js`. Edit `specification/*.stf` or
  the templates in `templates/`, then `make update` (`make diff` previews). Editing the generated
  file directly is silently undone by the next codegen run.
- **MQTT command types are compared by name, never by number:** `MqttMsgType` from
  `libflagship.mqtt` in Python, the same names from `static/js/core/mqtt-msg-type.js` in the web
  UI. A command type the catalog lacks goes into `specification/mqtt.stf` first (`make update`);
  `tests/test_command_type_names.py` fails on a bare `commandType == 1085`.

- **`transwarp/` is a git submodule.** A clone without `--recursive` leaves it empty and
  `make update` fails. `make install-tools` runs `git submodule update --init` then installs it.

- **Dependency direction is one-way:** `ankerctl.py` -> `cli/` and `web/` -> `libflagship/`.
  `libflagship/` is protocol-only and must not import from `cli/` or `web/`.

- **Printer I/O belongs in a service, never in a request handler.** `web/lib/service.py`
  provides `ServiceManager`, `RunState` and the holdoff/restart signalling; the workers in
  `web/service/` are what actually touch printers. Websocket routes only pump their queues.

- **`PrintHistory` and `FilamentStore` share one SQLite connection across threads; `_connect()` holds the lock.**
  Both inherit the connection plumbing (WAL, locked `_connect()`, `close()`, corruption
  quarantine, `reinit_schema()`, degraded in-memory mode) from `SqliteStore` in
  `web/lib/sqlite_store.py` (QUAL-04); change it there, never in one store only. The connection is opened with `check_same_thread=False`, so two threads inside one implicit
  transaction corrupt it (`cannot start a transaction within a transaction`,
  `cannot commit - no transaction is active`). This was the long-standing
  `tests/test_print_history.py` flake: tests called `_connect()` directly while the
  `history-prune` thread spawned by `record_start` held the lock. Fixed (2026-11-28) by having
  `_connect()` take `self._lock` (an RLock) itself. Regression tests:
  `test_connect_waits_for_other_lock_holders` and
  `test_direct_connect_does_not_race_background_prune`. Never touch `self._conn` outside
  `_connect()`. A new red history test is a real regression, not the old race.
  Start-up recovery (`web/lib/sqlite_recovery.py`) quarantines only genuine corruption to
  `<name>.corrupt-<ts>`; never delete on `OperationalError` (locked, read-only, disk full).

- **`login.json` is credential material.** Its `user_id` authenticates to the MQTT broker and
  works as a password, which is why `config show` redacts it. It is gitignored here. Never
  commit one, and never paste `config show` / `config decode` output into an issue.

- **Upstream issue and PR citations must keep pointing upstream.** The links in `CHANGELOG.md`
  and `documentation/issue77_code_fix.md` (#77, #85, #89) refer to issues in Django1982's
  repository and exist nowhere else; retargeting them would produce dead links and misattribute
  the work. `.github/FUNDING.yml` likewise still names the upstream maintainer, deliberately —
  a comment in the file records why.

- **A forked repository suppresses GitHub Actions behind a one-time acknowledgement banner**
  in the Actions tab, and no API clears it. Every programmatic signal lies while the gate is
  shut: `actions/permissions` reports `enabled: true`, `gh workflow list` shows the workflow
  `active`, and `gh workflow enable` exits zero. The only reliable indicator is `total_count: 0`
  from `gh api repos/OWNER/REPO/actions/runs`. If CI appears not to fire on a fork, check that
  before debugging the workflow.

- **Bump `pyproject.toml`, `hassio-addon/config.yaml` and the `BUILD_FROM`/`BUILD_VERSION`
  defaults in `hassio-addon/Dockerfile` together** (tests/test_release_manifests.py and
  tests/test_packaging_hardening.py fail otherwise).

- **The container image starts as `ankerctl`** (`USER ankerctl`); the entrypoint's root path
  (chown of foreign-owned volumes, then `gosu`) is only a fallback, and the Home Assistant app
  image switches back to `USER root` for `run.sh`. `scripts/container_smoke.sh` checks both.

- **Uploads must stay streaming** (`read_upload()`, `_iter_gcode_lines()`, `iter_chunks()` in
  `cli/util.py`): no whole-file `decode()`/`splitlines()`/`bytes(data)`. A Pi 3B has <900 MB;
  `tests/test_upload_memory.py` fails above 1.5x the file size.

- **Default branch here is `main`; upstream's is `master`.** `ci.yml` triggers on both, so it
  works either way — but re-check after any merge from upstream, and note that the release
  workflow publishes only on a tag push (`v**`). On pull requests that touch packaging (and by
  hand) it runs as a dry run: the gate, source archives, native bundles and the multi-arch
  image build, with nothing pushed or released.

- **Release tags are checked before anything is built** (`scripts/release_check.py`): the tag
  must spell `pyproject.toml`'s version (`1.17.0rc1` -> `v1.17.0-rc.1`), a final tag must be on
  `main`, a pre-release on `main` or `dev/**`. The publishing jobs then wait for the full gate
  (tests on 3.13/3.14/3.15, lint, mypy, the coverage floor, the lock check). Source archives
  hold the tracked files only and fail on any compiled binary (`scripts/source_archives.py`);
  each native bundle must serve `/api/health`, `/api/version` and `/` (`scripts/smoke_bundle.py`).

<<< MC-PROJECT-END >>>

