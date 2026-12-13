# Web API, services and service framework

Web API auth rules, per-printer service instances, per-service notes and the service framework, moved verbatim from AGENTS.md. The always-needed summary stays in `AGENTS.md`.

## Web API Reference

Endpoints are served by the Flask blueprints in `web/routes/` (one module per area, registered
in `web/__init__.py`; WebSockets in `web/routes/ws.py`) — re-grep for `@(app|bp)\.(get|post|put|delete)` / `@sock\.route` rather than
trusting a hardcoded count, or read `tests/data/route_inventory.json`, which lists every rule. Authentication is enforced by
the `_check_api_key()` before-request middleware (`web/auth.py`) when `ANKERCTL_API_KEY` (or a config-file key)
is set.

**Multi-printer routing:** almost every endpoint below accepts an optional `?printer_index=N`
query parameter (resolved by `_requested_printer_index()`) that scopes the request to a specific
configured printer, independent of whichever printer is globally "active" in the navbar. Always
prefer this over assuming the active printer — several past bugs (see project memory / CHANGELOG)
came from endpoints silently falling back to the global active index instead of the requested one.

**OctoPrint-compatible API:** OctoPrint's routes (`/api/version`, `/api/printer`, `/api/job`,
`POST /api/files/local`, and the rest of ADR 0013 as they land) are in the `octoprint` blueprint
(`web/routes/octoprint.py`), payloads in `web/octoprint.py`. They serve OctoPrint 2.0.3's
pre-2.0 shapes and ignore `X-OctoPrint-Api-Version`. `web.octoprint.is_compat_path()` names
OctoPrint's paths one by one, because native routes share prefixes with them
(`/api/printer/*`, `/api/files/printer`, `/api/settings/*`); on those paths HTTP errors are JSON
`{"error": ...}` (`_compat_http_error`, app-wide so routing 404/405 are covered), elsewhere
Flask's default pages are unchanged. User-facing description: `documentation/octoprint-api.md`. Contract tests against recorded
OctoPrint 2.0.3 responses: `tests/test_octoprint_contract.py` (re-record with
`scripts/record_octoprint_responses.py`); a new endpoint should get a recording and a test there.
The write routes (`POST /api/job`, `/api/connection`, `/api/printer/tool|bed|printhead|command`)
parse requests with the helpers in `web/octoprint.py` (`command_of()`, `tool_target()`,
`jog_gcode()`, `command_lines()`, ...), which raise `web.octoprint.CommandError` (status + message,
turned into JSON by the blueprint's error handler); they refuse with 409 when the printer is not
online (`_require_operational()`), then borrow the MQTT service and send the same commands as the
native routes. `/api/printer/command` uses `web.routes.printer.motion_blocked()`, the SEC-13 guard
the G-code console uses, and its 200-line cap; temperatures clamp with
`filament_swap._hotend_nozzle_max_c()` and `cli.model.HOTEND_BED_MAX_C`.
Authentication on those paths is `_check_octoprint_auth()` (`web/auth.py`, called from
`_check_api_key()`): admin key, signed-in session or an application key (`web/appkeys.py`,
blueprint `appkeys` in `web/routes/appkeys.py`) within its scope (`web.octoprint.required_scope()`;
the upload view also checks `control` for `print=true` with `octoprint_scope_allows()`); keys from
`X-Api-Key`, `Authorization: Bearer`, or `?apikey=` on GET/HEAD only; Basic ignored; every refusal
403. `/plugin/appkeys/*` pass that hook: probe/request/poll are bounded by the pairing window in
`web/appkeys.py`, and the decision view requires `auth.human_session_ok()` (a session, never a key
header). Application keys are worthless on native routes, which compare against the admin key only.
The webcam routes (`web.octoprint.WEBCAM_PATHS`) also accept `?token=`: the camera token
(admin) or an application key's webcam token (`AppKeyStore.webcam_token()`, an HMAC of the key's
record) via `_webcam_token_verdict()`; views read the credential with `auth.octoprint_principal()`.

### Authentication Rules

- **GET/HEAD/OPTIONS requests** are unauthenticated by default (read-only).
- **POST / PUT / DELETE requests** always require auth (session cookie, `X-Api-Key` header, or `?apikey=` param) once a key is configured. There is no setup-time exemption anymore — if a key is already configured, even the setup endpoints (`/api/ankerctl/config/upload`, `/api/ankerctl/config/login`) require it. If no key is configured at all, everything is open (backwards compatible).
- **Protected GET paths** (exact-match set `_PROTECTED_GET_PATHS` in `web/auth.py`) also require auth. As of this writing that set includes: `/api/ankerctl/server/reload`, `/api/console/logs`, `/api/debug/state`, `/api/debug/logs`, `/api/debug/services`, `/api/camera/frame`, `/api/camera/stream`, `/api/snapshot`, `/api/settings/mqtt`, `/api/settings/filament-service`, `/api/settings/filament-service/advanced`, `/api/settings/timelapse`, `/api/notifications/settings`, `/api/printers`, `/api/settings/camera`, `/api/printer/bed-leveling`, `/api/printer/bed-leveling/last`, `/api/printer/settings-summary`, `/api/printer/z-offset`, `/api/filaments`, `/api/filaments/service/swap`, `/api/history`, `/api/timelapses`, `/api/timelapse-snapshots`, `/api/printer/runtime-state`, `/api/files/printer/thumbnail`. **This list changes often — grep `_PROTECTED_GET_PATHS` in `web/__init__.py` for the current set rather than trusting this snapshot.**
- **All `/api/debug/*` paths** require auth (prefix match), regardless of method.
- **`/api/health/details` and `/metrics`** (monitoring, `web/routes/health.py`) require auth like
  any non-public `/api/` read; `/metrics` is outside `/api/` and is listed in
  `_PROTECTED_NON_API_PATHS` in `web/auth.py`. A key in their URL authorizes the request only.
  `/api/health` stays public (`_PUBLIC_API_GET_PATHS`).
- **All `/api/timelapse/*` and `/api/timelapse-snapshot/*` paths** require auth (prefix match) **for every method, including GET** — downloading a timelapse video or snapshot is not anonymous when a key is configured.
- **`/api/history/<id>/thumbnail`** requires auth (suffix/prefix match) because it proxies the same outbound preview-image fetch as `/api/files/printer/thumbnail`.
- **All WebSocket routes** (`/ws/*`) enforce auth inline via `_validate_ws_auth()` when a key is configured — Flask's `before_request` does not gate WebSocket upgrade requests, so every `@sock.route` handler checks explicitly. This applies to all five WS routes, not just `/ws/ctrl`.

- **Backup endpoints** (`POST /api/ankerctl/config/export`, `POST /api/ankerctl/config/import`)
  follow the same rules (auth + same-origin check from the `before_request` hooks). Export is
  additionally refused (403) while no API key is configured, always encrypts (form field
  `passphrase`, 12+ characters) and returns the archive as an attachment with
  `Cache-Control: no-store`. Import takes multipart `backup_file`, optional `passphrase` and
  `confirm_overwrite`; it answers 409 `{"confirm_required": true}` when a config exists and
  the confirmation is missing, 413 above 64 MB, and on success `{"redirect": <reload URL>}`.
  One export, restore or manual save runs at a time (scrypt costs 32 MiB; saves would race on
  `default.json`); a concurrent request gets 429 before its body is parsed. Export and manual
  bodies above 64 KiB or without `Content-Length` (chunked) get 413 before the form is read,
  and the per-request `max_content_length` is set so Werkzeug stops reading at the limit; an
  import above 64 MB or without `Content-Length` gets 413 the same way.
  Import and manual sign the browser in afterwards only when the request did not carry the
  key itself (`X-Api-Key` or `?apikey=`), matching SEC-10: key clients never get a session.
  After a restore, `_reinit_databases()` re-opens `PrintHistory` and `FilamentStore`
  (`reinit_schema()`): right after the import succeeds, and again on the service reload while
  all workers are stopped (`ServiceManager.restart_all(before_start=...)`). Schema creation and
  migrations run once per database file; other stores on the same file only reconnect. The new
  connection is set up before the old one is closed, so a failure leaves the old one working;
  failures are logged and reported to the user (`warning` in the import response, a warning
  flash on reload).
- **`POST /api/ankerctl/config/manual`** (Setup "Offline / manual") takes form fields
  `manual_sn`, `manual_mqtt_key`, `manual_p2p_duid`, `manual_p2p_key`, `manual_ip_addr`,
  `manual_user_id`, `manual_email`, `manual_region`, `manual_model`, `manual_name` and
  `confirm_overwrite`, validated by `cli.config.build_manual_config`. 400 carries `field`, never
  the value; 409 `confirm_required` before replacing a config; success returns the reload URL.
  Neither echoes or logs key values or the passphrase. Format: `cli/backup.py`.
- **Printer address** (Setup "Refresh Printer IP"; auth + same-origin like the other Setup
  routes). `POST /api/printers/lan-search` runs `cli.pppp.lan_search()`: it sends the PPPP LAN
  search to `255.255.255.255` and, on Linux, to the directed broadcast address of every
  interface that is up and broadcast-capable (`libflagship/lanbroadcast.py`; names from
  `/sys/class/net`, so it works inside the systemd unit's `RestrictAddressFamilies` sandbox, with
  `socket.if_nameindex()` only as a fallback), so a multi-homed host also reaches a printer on a
  second network such as a Pi-hosted access point. It saves the addresses of configured
  printers that answer and returns `discovered`, `saved_count` and `active_printer`; 404 when
  nothing answered. `POST /api/printers/ip` (JSON `{"ip_addr": "..."}`, since v1.18.0) saves the
  active printer's address by hand for a printer the search cannot reach: unicast IPv4 only
  (no host names, IPv6, loopback, multicast or broadcast; 400 otherwise), saved through the same
  `cli.pppp.persist_printer_ip()` as the search. Either way the PPPP services pick the address
  up on **Reload Services**.
- **MQTT broker status:** Setup's "Printer MQTT Broker" card reads `GET /api/health/details`
  (`mqtt_broker` from `cli.broker.summary()`, and `printers.<index>.online`); there is no
  separate route. See `docs/agents/configuration.md` (Monitoring) and
  `documentation/local-mqtt-broker.md`.

### Endpoint list

The per-endpoint tables (General, Configuration, Printer, Files, Control, Camera, Notification, Settings, History, Filament, Timelapse, WebSocket, Debug, with the debug simulation event types) were removed from this file and kept verbatim in `docs/history/AGENTS-archive.md` (2026-10-07): they went stale as routes changed. Read the live list from the source:

```bash
grep -rnE '@bp\.(get|post|put|delete)|@sock\.route' web/routes/   # routes; protected GET paths: _PROTECTED_GET_PATHS in web/auth.py
```

## Web Services Reference

All services are registered in `register_services()` in `web/lifecycle.py` and managed by
`ServiceManager` (in `web/lib/service.py`). Always access services via `app.svc.borrow("name")`.
Per-service methods and attributes are in the source files named in each subsection below.

**Per-printer service instances:** `MqttQueue`, `PPPPService`, and `VideoQueue` are instantiated
**once per supported printer**, not as global singletons. `register_services()` computes the set
of supported printer indexes from the config on every reload/printer-switch and registers/starts
one instance per index, named with an index suffix:

| Service class | Registered name | Registered for |
|---|---|---|
| `MqttQueue` | `mqttqueue:<printer_index>` | Every printer whose model is not in `UNSUPPORTED_PRINTERS` |
| `PPPPService` | `pppp:<printer_index>` | Every camera-supported printer (i.e. not in `PRINTERS_WITHOUT_CAMERA`) |
| `VideoQueue` | `videoqueue:<printer_index>` | Every camera-supported printer |
| `FileTransferService` | `filetransfer` | Singleton (one shared upload pipeline for all printers) |

A handful of unqualified legacy names (`"mqttqueue"`, `"pppp"`, `"videoqueue"`) are still
recognized as fallback aliases for printer index 0 in a few lookup helpers, but new code should
resolve the indexed name via `mqtt_service_name(idx)` / `pppp_service_name(idx)` /
`video_service_name(idx)` (all in `web/runtime.py`, with `borrow_mqtt()`, `get_mqtt_service()`,
`set_printer_light_state()` and the other service accessors) rather than hardcoding the bare
name. Services and route modules import `from web import runtime` and call `runtime.<name>`, so
a test patches `web.runtime.<name>` once for every caller. `runtime.app` is the Flask app
(`web/__init__.py` binds it when it creates it); `web/runtime.py` imports nothing from
`web/__init__.py`, which is what keeps the services free of import cycles.
Route handlers resolve `printer_index` per-request via `_requested_printer_index()`
(honors `?printer_index=`, falls back to the globally active printer) — see "Multi-printer
routing" in the Web API Reference.

Switching the active printer (`POST /api/printers/active`) or reloading config
(`GET /api/ankerctl/server/reload`) calls `register_services()` again, which registers newly
supported printers, unregisters printers that dropped out of config, and leaves already-running
per-printer services alone (so an in-progress print/timelapse on a non-active printer is not
interrupted by switching the UI to a different printer).

**Unsupported-device guard:** models listed in `UNSUPPORTED_PRINTERS` (e.g. the eufyMake E1 UV
printer, model `V8260`) never get a `MqttQueue`/`PPPPService`/`VideoQueue` registered, and all
`/api/printer/*`, `/api/files/*`, `/api/filaments*` requests scoped to that printer index are
rejected with 503 by the `_block_unsupported_device` before-request hook — this runs before auth,
so the block applies even to unauthenticated requests.

### MqttQueue (`web/service/mqtt.py`)

Core service that drives print state for one printer. One instance per supported printer index
(constructor takes `printer_index`); registered as `mqttqueue:<printer_index>`.

**Lifecycle:** `worker_init()` creates sub-services (PrintHistory, TimelapseService,
HomeAssistantService). `worker_start()` opens the MQTT connection. `worker_run()` polls
for messages every 100ms.

**Key public methods:** `send_gcode(gcode)`, `send_home(axis)`, `send_print_control(value)`,
`send_auto_leveling()`, `start_stored_file(...)`, `get_z_offset_state()` / `refresh_z_offset()` /
`wait_for_z_offset_target()` (asks the printer for its status at once, then once a second, until
the target is confirmed or the timeout passes), `mark_pending_print_start(...)`, `get_stored_file_preview_url(...)`,
`start_timelapse_for_current_print()` / `pause_.../resume_.../stop_.../dismiss_timelapse_start_offer()`,
`set_gcode_layer_count(count)`, `simulate_event(type, payload)`, `set_debug_logging(enabled)`,
`get_state()`, `reset_reconnect_backoff()`.

**Properties:** `is_printing` (bool), `is_preparing_print` (bool), `has_pending_print_start` (bool),
`history` (PrintHistory), `timelapse` (TimelapseService), `ha` (HomeAssistantService),
`last_message_time`, `nozzle_temp` / `nozzle_temp_target`, `z_offset_mm`.

**MQTT state machine (ct=1000):**

| value | Action |
|-------|--------|
| `1` | Print active — records start in history, starts timelapse, sends EVENT_PRINT_STARTED |
| `0` | Print ended — if stop was requested: record fail/cancelled; else: record finish, sends EVENT_PRINT_FINISHED |
| `2` | Print paused (no internal state change; ct=1008 value=2 triggers this) |
| `8` | Printer-side abort (touchscreen cancel) — record fail with reason "aborted" |

**Progress scale:** ct=1001 `progress` field is on a 0-10000 scale. `_normalize_progress()` converts to 0-100 (divides by 100). Frontend divides by 100 directly.

**Layer count:** ct=1052 provides `real_print_layer` and `total_layer`. If `_gcode_layer_count` is set (from GCode header), `total_layer` is overridden before forwarding to WebSocket.

**Nozzle temperature ceiling:** `_hotend_nozzle_max_c()` (module-level helper in `web/filament_swap.py`,
not on `MqttQueue` itself) resolves the effective max nozzle temperature per printer — see the
All-Metal Hotend note under Filament Profiles below. All server-side code paths that set a nozzle
target (GCode send, filament-profile apply, Filament Service preheat/manual-swap) clamp through
this helper rather than trusting the caller-supplied value.

### PPPPService (`web/service/pppp.py`)

Manages the LAN (PPPP) connection for one printer. One instance per camera-supported printer index
(constructor takes `printer_index`); registered as `pppp:<printer_index>`. Reference-counted:
started when first `borrow()`ed. Key: `connected` (bool), `api_command(commandType, **kwargs)`,
`await_connected()`. The module also exposes a `reserve_session(printer_index)` context manager
(not a method on the class) that `FileTransferService` uses to exclusively stop/restart this
service for the duration of a GCode upload, so the upload doesn't race the printer's single PPPP
session slot against an active video/timelapse session.

### VideoQueue (`web/service/video.py`)

H.264 video from printer camera over PPPP channel 1. One instance per camera-supported printer
index; registered as `videoqueue:<printer_index>`.
Key methods: `api_light_state(bool)`, `api_video_profile(id)`, `viewer_connected()` /
`viewer_disconnected()` (ref-counted), `set_video_enabled(bool)`, `set_timelapse_enabled(bool)`,
`request_live_recovery()`.
Video profiles: `"sd"` (848×480), `"hd"` (1280×720, default), `"fhd"` (1920×1080, snapshot-only).
Stall detection: no frames for 5 seconds → soft restart; after 3 consecutive failures → `ServiceRestartSignal`.

### FileTransferService (`web/service/filetransfer.py`)

GCode upload pipeline. Singleton, registered as `"filetransfer"` (shared across all printers;
each call takes an explicit `printer_index`). Calls `patch_gcode_time()`,
`extract_layer_count()`, and `pppp_send_file()`. Progress streamed via `/ws/upload`. `send_bytes()`
is the same pipeline used by History's "reprint" action. `POST /api/files/local` answers
`400 {"error": ...}` before anything reaches this service when the request has no `file` part or
its file name is empty once sanitized (`""`, `..`, a bare directory).

### PrintHistory (`web/service/history.py`)

SQLite print log (`~/.config/ankerctl/history.db`, one shared file across all printers). Not a
`Service` — accessed via `mqtt.history`. Connection, locking, WAL, recovery and degraded mode
come from `SqliteStore` (`web/lib/sqlite_store.py`), shared with `FilamentStore`.
Schema: `id, filename, printer_index, status, started_at, finished_at, duration_sec, progress,
failure_reason, task_id, archive_relpath, archive_size, preview_url`.
Status values: `started`, `finished`, `failed`, `interrupted`.
Placeholder filenames ignored: `"unknown"`, `"unknown.gcode"`, `""`.
`archive_upload()` saves the uploaded GCode + a thumbnail (`get_archive_path()`/`get_thumbnail_path()`);
`POST /api/history/<id>/reprint` re-sends the archived GCode through `FileTransferService`.
Every upload is archived (T-09.3-03): `FileTransferService.send_bytes()` archives before sending and,
once sent, `record_upload()` adds a row to the second table, `archived_uploads` (`archive_relpath`
unique, `filename`, `printer_index`, `archive_size`, `uploaded_at`), so an upload without a print
is kept and listed. A file is kept while either table references it: the unreferenced sweep,
`delete_entries()` and `clear()` check both (`_referenced()`); the quota's eviction orders both by
their latest use (print start or upload); retention and the entry limit apply to upload rows
separately (`_prune_uploads()`). A requested print sets `print_requested_at` on the file's upload
row: a `print=true` upload (`record_upload(print_requested=True)`) or a print of a file already in
the archive (`mark_print_requested()`, from `send_bytes()` with `archive_info`: job start,
select+print, reprint). Only the newest request per printer counts; that file is active for the
quota and `busy` for DELETE for an hour (the sweep's grace) until `record_start()` clears it, and a
newer print request of that printer supersedes it (an upload without print does not), so repeated
print uploads cannot grow the archive. `archive_upload()` raises `ArchiveQuotaError` when the file
cannot fit beside what running and starting prints keep; `send_bytes()` then refuses an upload-only
(507 on `POST /api/files/local`) and prints a `print=true` upload unarchived. `list_archived_files()`/`archived_file()` read both,
`delete_archived_file()` is OctoPrint's DELETE (`deleted`, `missing`, `busy` for a running
print's file). The OctoPrint layer's file selection is in memory, per printer
(`web.octoprint.select_file()`/`selected_file()`/`clear_selection()`).
Because all configured printers share one history DB, most read/write methods accept a
`printer_index` filter — always scope by it explicitly rather than assuming a single-printer DB.

### TimelapseService (`web/service/timelapse.py`)

Periodic JPEG snapshots assembled into MP4. Not a `Service` — accessed via `mqtt.timelapse`.
Each frame is captured through `web/snapshot.py` (`capture_local_snapshot()`), the same path as
the snapshot route and the Apprise notifier: the local `/video` route on `runtime._local_web_host_port()`
with a fresh single-use internal token per ffmpeg run.
FPS formula: `max(1, min(30, ceil(frame_count / 30)))` (targets ~30-second videos).
Resume window: 60 min after `finish_capture(final=False)` — same filename restarts reuse frames.
Persistent frames: `TIMELAPSE_CAPTURES_DIR/in_progress/<name>_<ts>/` with `.meta` sidecar (survives restarts).

### HomeAssistantService (`web/service/homeassistant.py`)

External MQTT broker connection for HA Discovery. Not a `Service` — accessed via `mqtt.ha`.
Publishes: sensors (progress, status, temps, speed, layer, filenames, time), binary sensors
(mqtt_connected, pppp_connected), Printer Light switch (bidirectional), Camera (MJPEG).
Topics: `<HA_MQTT_TOPIC_PREFIX>/<printer_sn>/state` (JSON), `.../availability`, `.../light/set`.

### FilamentStore (`web/service/filament.py`)

SQLite filament profiles (`~/.config/ankerctl/filament.db`). Not a `Service` — attached as `app.filaments`.
Pre-seeded with 4 defaults (PLA, PETG, ABS, TPU). Schema includes: name, brand, material, color,
nozzle/bed temps (first-layer and other-layer), flow rate, diameter, pressure advance, speeds,
cooling, seam, scarf, retract, wipe settings, and notes.
Schema auto-migrates on startup (`ALTER TABLE`). Supports: `list_all()`, `get()`, `create()`, `update()`, `delete()`, `duplicate()`.
Connection plumbing: `SqliteStore` (`web/lib/sqlite_store.py`), as for `PrintHistory`.

## Service Framework (`web/lib/service.py`)

### Service Base Class

`Service` extends `threading.Thread`. The background thread calls lifecycle methods:

| Method | When called |
|--------|------------|
| `worker_init()` | Once on thread start (before any state transitions) |
| `worker_start()` | Each time service transitions Stopped → Running |
| `worker_run(timeout)` | Repeatedly while Running |
| `worker_stop()` | Each time service transitions Running → Stopped |

**States:** `Starting` → `Running` → `Stopping` → `Stopped`

**Signals:** Raise `ServiceRestartSignal` from `worker_run()` to trigger a clean restart.

**Notify pattern:** `self.notify(data)` broadcasts `data` to all registered handlers
(appended to `self.handlers`). Used by `ServiceManager.stream()` to feed WebSocket queues.

### ServiceManager

Ref-counted lifecycle manager. The `svcs` dict holds service instances.

```python
# Safe service access (use this pattern everywhere in Flask routes)
with app.svc.borrow("mqttqueue") as mqtt:
    state = mqtt.get_state()
    mqtt.send_gcode("G28")

# Non-blocking read (does not wait for service to start)
pppp = app.svc.get("pppp", ready=False)
# ... use pppp ...
app.svc.put("pppp")

# Raw dict access without ref-counting (read-only, no lifecycle effect)
vq = app.svc.svcs.get("videoqueue")
```

**Warning:** Accessing a service attribute outside the `with borrow()` block is a
use-after-release bug — the service may have been stopped.

**Shutdown (OPS-03):** `ServiceManager.atexit(timeout=SHUTDOWN_TIMEOUT_SECONDS)` stops every
service (video first, PPPP last) within 10 s in total and logs any service still stopping then.
It runs once: `web.shutdown()` calls it on SIGTERM/SIGINT (from gunicorn's worker, or after the
development server's `app.run()` returns; `web/server.py`), and the `atexit` registration later
returns at once. `Service.shutdown(timeout=None)` takes the same kind of bound.
