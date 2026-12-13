# The OctoPrint-compatible API

ankerctl answers part of [OctoPrint](https://octoprint.org/)'s REST API, so slicers, Home
Assistant and monitoring apps can use an AnkerMake M5 as if it were an OctoPrint printer. The
design is recorded in the OctoPrint-RPi repository: ADR 0013 (endpoints and shapes) and ADR 0014
(keys and scopes). This page describes what ankerctl serves today; it grows with each step of the
v1.19.0 work.

## What is emulated

ankerctl serves the shapes **OctoPrint 2.0.3 serves to clients that send no
`X-OctoPrint-Api-Version` header** (OctoPrint's pre-2.0 shapes, the same as 1.11). Every slicer
and app known to talk to OctoPrint sends no such header. ankerctl ignores the header: a client
that sends it still gets the pre-2.0 shapes.

`GET /api/version` answers:

```json
{"api": "0.1", "server": "1.11.8", "text": "OctoPrint 1.11.8 (ankerctl <version>)"}
```

`api` is a string and `text` starts with `OctoPrint`, which OrcaSlicer's and PrusaSlicer's
connection test require; `server` names OctoPrint's last 1.x release because those are the
shapes served. The route is public (no key needed), as before.

## Endpoints

| Endpoint | Methods | Notes |
|---|---|---|
| `/api/version` | GET | the banner above; public |
| `/api/server` | GET | `{"version": "1.11.8", "safemode": null}` |
| `/api/connection` | GET | `current.state` (`Operational`, `Printing`, `Paused`, `Offline`), one "port" `ankermake-<index>` per configured printer, profile `_default`; ankerctl owns the printer connection, so there is nothing to choose |
| `/api/printer` | GET | nozzle (`tool0`) and bed temperatures, the state text and OctoPrint's eleven state flags, from the printer's MQTT state; `exclude=temperature,state` honoured; `history=true` adds an empty `temperature.history`; no `sd` key (the M5 has no SD card OctoPrint could drive); `409` when the printer has sent nothing for 60 s |
| `/api/printer/chamber`, `/api/printer/sd` | GET | `409`: the M5 has neither |
| `/api/job` | GET | file name, progress and times of the current print; size and date when the file is in the print archive; `printTimeLeftOrigin: "estimate"`; while nothing prints, the selected file (see [Uploads and files](#uploads-and-files)) |
| `/api/connection` | POST | `connect`: `204` when ankerctl holds the printer's MQTT connection (nothing is opened; ankerctl owns it), `409` otherwise; `disconnect`, `repair`: `501` |
| `/api/job` | POST | `pause` with `action` `pause`, `resume` or `toggle` (the default), `cancel`, `start` (prints the selected file); see [Job and printer control](#job-and-printer-control) |
| `/api/printer/tool`, `/api/printer/bed` | POST | `target` temperatures, clamped; see below |
| `/api/printer/printhead` | POST | `home` and `jog`; see below |
| `/api/printer/command` | POST | G-code, with the console's guard; see below |
| `/api/files/local` | POST | upload from a slicer: `201` with OctoPrint's reply; `print=true` prints, the default `false` only transfers the file; `select=true` selects it; see [Uploads and files](#uploads-and-files) |
| `/api/files`, `/api/files/local` | GET | ankerctl's print archive as OctoPrint's flat `local` storage: `name`/`path` are the stored (unique) file name, `display` the name it was uploaded with, `size`, `date`, `type: "machinecode"`, `refs` (resource and download URLs), and `gcodeAnalysis.estimatedPrintTime` from the `;TIME:` marker ankerctl writes into each upload; `free`/`total` are the archive quota (`PRINT_HISTORY_MAX_ARCHIVE_MB`) when set, else the disk's; `recursive` is accepted (the archive has no folders); with `?printer_index=N` only that printer's files (and files archived before ankerctl recorded printers) |
| `/api/files/local/<path>` | GET | one archived file, `404` when unknown |
| `/api/files/local/<path>` | POST | `select` (with `"print": true` also prints it), `unselect`; see below |
| `/api/files/local/<path>` | DELETE | removes the file from the archive; `409` while it prints |
| `/downloads/files/local/<path>` | GET | the archived G-code itself (the `refs.download` URL) |
| `/api/settings` | GET | a fixed subset: `feature.sdSupport: false`, `gcodeAnalysis.runAt: "never"`, `api.allowCrossOrigin: false`, `plugins.discovery.upnpUuid` (a UUID created once per installation, in `octoprint_upnp_uuid`; Home Assistant's unique ID), and `webcam` (see below); never a key |
| `/api/settings` | POST | `501`: settings are changed on ankerctl's Setup page |
| `/api/printerprofiles`, `/api/printerprofiles/_default` | GET | one profile, the AnkerMake M5: 235 x 235 x 250 mm, heated bed, one 0.4 mm nozzle |
| `/api/currentuser` | GET | `name` = the application key's name (`ankerctl` for the admin key or a session), `permissions` = the OctoPrint permissions of its scopes, `groups: []` |
| `/api/login` | POST | `{"passive": true}` returns the same user record with `active: true` and `apikey: null` (a key is never echoed); `user`/`pass` answer 403 (ankerctl has no user accounts) |
| `/api/logout` | POST | `204` |
| `/api/system/commands` | GET | `{"core": [], "custom": [], "plugin": []}`: apps offer no shutdown or reboot; posting a command is `404` |
| `/webcam/?action=stream`, `?action=snapshot` | GET | the camera on ankerctl's shared MJPEG stream, or one JPEG (mjpg-streamer's URL convention, which OctoPi uses) |
| `/downloads/camera/current` | GET | one JPEG (OctoPrint's own snapshot route) |

Not provided: OctoPrint's push socket (`/sockjs/*`, `404`): apps that need it for live state
(OctoPod and similar) get REST snapshots only. `/api/files/sdcard` is `404`; the printer's own
storage stays on ankerctl's native `/api/files/printer`.

### Webcam URLs

`webcam.streamUrl` and `snapshotUrl` in `/api/settings` are relative URLs with a `token`
parameter, because Cura and Home Assistant fetch the camera without sending their key: an
application key gets a **webcam token** of its own (an HMAC of its record, valid only on the two
webcam routes and only for GET, dead once the key is revoked); the admin key and a signed-in
session get ankerctl's existing camera token. The webcam routes also accept a normal key header. When
`/api/settings` was asked for a specific printer (`?printer_index=N`), the URLs carry that index,
so they show that printer's camera rather than the active one.

`?printer_index=N` selects the printer as on every ankerctl route; the default is the active
printer. The code is in `web/routes/octoprint.py` (routes) and `web/octoprint.py` (payloads).

## Keys and scopes

Without an ankerctl API key everything is open, as on the rest of ankerctl. With one, every route
of this layer except `GET /api/version` needs a credential:

| Credential | Where it works |
|---|---|
| The **admin key** (`ANKERCTL_API_KEY`) | everywhere, as before; existing slicer profiles keep working |
| A signed-in browser session | everywhere the admin key works |
| An **application key** | only on OctoPrint's routes, within its scopes; never on ankerctl's own routes, never signs in to the web UI |

Send a key as `X-Api-Key: <key>` or `Authorization: Bearer <key>` (the same key if both are
sent), or as `?apikey=<key>` on GET and HEAD only: a write with the key only in its URL is refused,
so keys stay out of URLs and access logs on state changes. `Authorization: Basic` (which Cura
sends when a user and password are set, for a reverse proxy) is ignored. Every refusal on this
layer is **403** with a JSON body, as OctoPrint answers (Home Assistant recognises only 403);
ankerctl's own routes keep 401. Wrong keys count toward the lockout (10 in 60 s, then 429 with
`Retry-After`).

Each application key has scopes, chosen when it is created:

| Scope | Allows | OctoPrint permissions reported |
|---|---|---|
| `read` (always) | every GET of the layer: status, job, files, settings, camera | `STATUS`, `CONNECTION`, `FILES_LIST`, `FILES_DOWNLOAD`, `WEBCAM`, `SETTINGS_READ` |
| `files` | upload without printing, select, unselect, delete | `FILES_UPLOAD`, `FILES_SELECT`, `FILES_DELETE` |
| `control` | start, pause, cancel; print on upload; temperatures; G-code | `PRINT`, `CONTROL`, `MONITOR_TERMINAL` |

A slicer that only uploads needs `read` + `files` (the default); one that also starts prints needs
`control`; a dashboard needs `read`.

ankerctl stores only an HMAC-SHA256 of each key (under a secret of its own,
`octoprint_app_keys.secret`), with its name, scopes, creation and last use, in
`octoprint_app_keys.json` in the configuration directory (both 0600). At most 32 keys. The key is
shown once and never again; revoking it takes effect on the next request.

**Backups.** The keys move only in **encrypted** backups (`config export --encrypt`, and every
web export): there the store and its secret are included, and restoring brings the keys back,
still valid. An unencrypted archive never carries them, and restoring one keeps the keys already
installed. The web restore applies restored keys at once (a key revoked in the backup stops
working); after `config import` on the command line, restart ankerctl. `octoprint_upnp_uuid` is
in every backup, so Home Assistant keeps recognising the instance. Importing a backup trusts
everything in it, including its application keys: only import your own backups. The import logs
and shows each key it installed (ID and name, never the key); review them afterwards under
**Setup -> OctoPrint apps** and revoke any you don't recognise.

### Creating keys

**Setup -> OctoPrint apps** in the web UI:

- **Create an application key** (name and scopes) for clients that take a pasted key: OrcaSlicer,
  PrusaSlicer, scripts. Copy the key when it is shown.
- **Pair an OctoPrint app** for clients that request a key themselves (Cura, Home Assistant,
  OctoPod): click **Open pairing**, start the request in the client, then **Approve** it (pick the
  scopes) or **Deny** it. Pairing stays open for 5 minutes or until one key is issued.
- **Application keys** lists each key's name, scopes, creation, last use and last address, with
  **Revoke**.

### The pairing flow

ankerctl implements OctoPrint's application-key flow with OctoPrint's paths and status codes, with
these differences: it answers only while a signed-in user has opened the pairing window, and only
that user, in ankerctl's own page, can approve a request. Nothing is approved automatically.

| Request | Answer |
|---|---|
| `GET /plugin/appkeys/probe` | 204 while pairing is open, 404 otherwise |
| `POST /plugin/appkeys/request` `{"app": ..., "user": ...}` | 201 with `app_token`, `auth_dialog` and `Location`; 403 outside the window; 429 for a second request from the same address within 10 s or more than 3 pending; 413 above 4 KB |
| `GET /plugin/appkeys/request/<app_token>` | 202 while pending, 200 `{"api_key": ...}` once after approval, 404 when denied, expired or unknown |
| `GET /plugin/appkeys/auth/<app_token>` | redirects to Setup -> OctoPrint apps |
| `POST /plugin/appkeys/decision/<user_token>` `{"decision": bool, "scopes": [...]}` | 204; needs a signed-in session from ankerctl's own page, never a key header |

A request that is not polled for 5 s, or is older than 5 minutes, expires. Requests outside the
window and polls with unknown tokens count toward the lockout. The log records, without any key
or token: pairing opened and closed, requests (application, address, User-Agent), approvals with
their scopes, denials, expiry, keys created and revoked, and a key's first use from a new address.

The Setup page uses ankerctl's own routes, `GET`/`POST /api/octoprint/appkeys`,
`DELETE /api/octoprint/appkeys/<id>` and `POST`/`DELETE /api/octoprint/pairing` (opening pairing
needs a signed-in session).

## Uploads and files

**Every upload is archived** in ankerctl's print archive (`gcode_archive/` beside `history.db`),
whether it prints or not, so `GET /api/files/local` lists it and it can be selected and printed
later. The archive's limits apply to these files as to printed ones: `PRINT_HISTORY_MAX_ARCHIVE_MB`
(the oldest files go first; a running print's file never, nor, for up to an hour until the
printer reports the start, the file of each printer's newest print request: a `print=true` upload,
a job start or a reprint), `PRINT_HISTORY_RETENTION_DAYS` and
`PRINT_HISTORY_MAX_ENTRIES` (counted separately for uploads), and the free-space floor
`ANKERCTL_MIN_FREE_MB` (below it the upload is sent without being archived, and is then not
listed). A file that cannot fit in the quota beside what running and starting prints keep is not
archived: an upload without `print` is then refused with **507** before anything is sent (it exists
only to be stored), one with `print=true` still prints, unarchived. Clearing the print history keeps uploaded files; deleting a file keeps the history entries
that printed it, without their stored G-code (no reprint).

`POST /api/files/local` (multipart, scope `files`; `print=true` also needs `control`):

| Field | Meaning |
|---|---|
| `file` | the G-code |
| `print` | `true` sends and starts the print (`409` while the printer is busy, `503` when its status is unknown); default `false`: the file is only transferred to the printer |
| `select` | `true` selects the file, so `POST /api/job {"command": "start"}` prints it; printing selects it too |
| `path`, `filename` | refused (`400`) with control characters (CR, LF, NUL, ...), a `..` component or an absolute path (`/x`, `\\server`, `C:`); otherwise ignored (the archive has no folders). The uploaded file's own name is checked for control characters and `..` too |
| others | ignored (OrcaSlicer's `plateindex`, `userdata`) |

The reply is OctoPrint's, **201** with `Location` (the file's resource URL), plus ankerctl's own
keys for scripts that read them:

```json
{"files": {"local": {"name": "20261213_120000_1a2b3c4d_cube.gcode", "display": "cube.gcode",
  "origin": "local", "path": "20261213_120000_1a2b3c4d_cube.gcode",
  "refs": {"resource": ".../api/files/local/20261213_...", "download": ".../downloads/files/local/20261213_..."}}},
 "folder": null, "done": true, "effectiveSelect": false, "effectivePrint": false,
 "status": "ok", "upload_rate_mbps": 10, "upload_rate_source": "default"}
```

`name` and `path` are the stored, unique name; `display` is the name the file was uploaded with.
`done` is always true (the transfer is finished when ankerctl answers). If archiving failed, `name`
is the uploaded name, the file is not listed and `effectiveSelect` is false.

`POST /api/files/local/<path>` (JSON, scope `files`):

| Command | Effect |
|---|---|
| `{"command": "select"}` | selects the file for `POST /api/job start` and `GET /api/job` |
| `{"command": "select", "print": true}` | also prints it (needs `control`): the archived file is sent to the printer again and started, as the history's **Reprint** does; `409` while a print is active or starting, or when the printer is offline |
| `{"command": "unselect"}` | clears the selection |
| `slice`, `analyse`, `copy`, `move`, `refresh_thumbnails`, `uploadSd` | `501` |

`404` for an unknown file, `400` for another command. The selection is per printer, kept in
memory (as OctoPrint keeps it) until it is unselected, the file is deleted or ankerctl restarts.
`POST /api/job {"command": "start"}` with a selected file answers once the file has been sent and
the start requested, which can take as long as the upload did; `409` when nothing is selected or
the selected file is no longer in the archive, `503` when the printer cannot be reached.

`DELETE /api/files/local/<path>` (scope `files`) removes the file: `204`, `404` when unknown, `409`
while it is the file of a running print or of a print request the printer has not yet reported
as started.

## Job and printer control

All of these need the `control` scope, answer `204` with no body on success, and answer `409`
`{"error": "Printer is not operational"}` when the printer has sent nothing over MQTT for 60 s
(ankerctl has no connection to it). They go through the same MQTT commands as ankerctl's own
buttons and console, so the native guards apply.

| Request | What ankerctl does | Refusals |
|---|---|---|
| `POST /api/job {"command": "pause", "action": "pause"\|"resume"\|"toggle"}` | print control 2 (pause) or 3 (resume); `toggle` (the default) pauses a running print and resumes a paused one; a pause of a paused print or a resume of a running one sends nothing (`204`, as OctoPrint) | `409` when nothing prints; `400` for another `action` |
| `POST /api/job {"command": "cancel"}` | print control 4 (stop), also while a print is starting | `409` when nothing prints |
| `POST /api/job {"command": "start"}` | prints the selected file (see [Uploads and files](#uploads-and-files)) | `409` while a print is active or starting, `409` when no file is selected (OctoPrint 2.0.3 answers `204` and does nothing) or it left the archive; `503` when the printer cannot be reached |
| `POST /api/job {"command": "restart"}` | | `501`: the M5 cannot restart a job from the beginning |
| `POST /api/printer/tool {"command": "target", "targets": {"tool0": 210}}` | `M104 S<t>`, rounded to whole degrees and clamped to 0..260 °C (300 °C with an all-metal hotend: the per-printer Setup option, or a model that ships with one), as the filament paths clamp | `400` for any tool but `tool0` (the M5 has one extruder; OctoPrint ignores unknown tools) or a non-numeric target; `select`, `offset`, `extrude`, `flowrate`: `501` |
| `POST /api/printer/bed {"command": "target", "target": 60}` | `M140 S<t>`, clamped to 0..100 °C | `400` for a non-numeric target; `offset`: `501` |
| `POST /api/printer/printhead {"command": "home", "axes": ["x", "y"]}` | the printer's native homing: `x`/`y` home X and Y together (the M5 has no single-axis XY home); any list with `z` homes every axis (the M5's Z home does) | `409` while a print is active, paused or starting; `400` for an empty list or another axis |
| `POST /api/printer/printhead {"command": "jog", "x": 10, "y": -5, "z": 1}` | `G91`, `G0 ... F<speed>`, `G90`, as the jog buttons send it; `absolute: true` sends `G90`, `G0 ...`; `speed` in mm/min (default 3000, 600 when `z` moves) | as for `home`; `400` for no axis, a move beyond ±300 mm, or a speed outside 0..30000; `feedrate`: `501` |
| `POST /api/printer/command {"command": "M106 S255"}` or `{"commands": [...]}` | the lines (comments stripped) through ankerctl's G-code console path: at most 200 lines | `400` when both `command` and `commands` (or either with `script`) are given, when neither is, or when no executable line remains; `409` **while a print is active** for motion, homing, levelling, positioning-mode, stepper and emergency-stop commands (SEC-13: `G0`-`G3`, `G28`, `G29`, `G90`-`G92`, `M18`, `M84`, `M112`, `M502`, `M420 S0`; parsed as Marlin does, failing closed); `script`: `501` |

The fan has no endpoint of its own in OctoPrint's API; clients send `M106`/`M107` through
`/api/printer/command`, which is allowed while printing.

## Errors

On OctoPrint's paths, errors are JSON, `{"error": "<message>"}`, never an HTML page: `403` for a
missing, wrong or insufficient key, `404` for
an unknown path or file, `405` for a wrong method, `409` when the printer's state does not allow
the request (offline, busy), `400` for invalid input or unknown commands, `501` for a command
OctoPrint knows that the M5 or ankerctl cannot carry out (`restart`, `disconnect`, tool offsets,
scripts), `503` when ankerctl's MQTT service for the printer is not available. Routes elsewhere in ankerctl keep their
own error pages. The upload's refusals are JSON too (since v1.19.0; before, its `503`s were plain
text). PrusaSlicer and OrcaSlicer show an upload error as `HTTP <status>: <body>`, so each `error`
is one readable sentence without line breaks, for example `HTTP 503: {"error": "Cannot connect to
the printer. Please verify that the printer is online and on the same network as ankerctl."}`.

## Compatibility testing

`tests/test_octoprint_contract.py` compares every implemented endpoint with responses recorded
from a real **OctoPrint 2.0.3** (its bundled virtual printer, no version header), stored
sanitised in `tests/data/octoprint_2_0_3_responses.json`: same status code, no key OctoPrint
does not send, the same JSON types, and, where clients need it, every key OctoPrint sends. A
second set pins what each client checks: OrcaSlicer's and PrusaSlicer's `/api/version` rule,
Home Assistant's exact 204/201 app-key statuses, `upnpUuid`, 409 and 403, and Cura's 409 and
the fields it reads. The write side is compared by status code and error body for every command recorded. Known,
deliberate differences: `POST /api/job {"command": "start"}` with nothing selected and a target for
a tool other than `tool0` answer 409 and 400 (OctoPrint 2.0.3: 204, ignored); an upload whose `path`
or `filename` holds `..` or a control character answers 400 (OctoPrint 2.0.3 strips them and answers
201); the upload reply keeps ankerctl's `status` and `upload_rate_*` keys; `POST /api/logout` answers 204 (OctoPrint
2.0.3 answers 200, its docs say 204); `gcodeAnalysis` carries only `estimatedPrintTime`;
`/api/settings` is a subset. `scripts/record_octoprint_responses.py` records the fixture again
(only responses are stored, never OctoPrint's AGPL code).

## Client setup

**OrcaSlicer and PrusaSlicer.** Add a physical printer with the host type **OctoPrint**, the
URL of ankerctl (for example `http://ankerctl.local:4470`) and, when ankerctl has an API key,
an application key in **API Key / Password** (scopes `read` + `files`, plus `control` for
**Send and Print**; the admin key also works). **Test** calls `GET /api/version`; **Send** uploads
with `POST /api/files/local`, and **Send and Print** adds `print=true`.

**Home Assistant (`octoprint` integration).** Open **Setup -> OctoPrint apps -> Open pairing**
first, then add the integration with ankerctl's host and port (and SSL and path if Caddy fronts
it) and any user name; Home Assistant requests a key, which you approve with `read` (add `control`
for its pause, resume and cancel buttons). It reads `/api/settings` (its unique ID is
`plugins.discovery.upnpUuid`), polls `/api/job` and `/api/printer` (409 marks the printer
offline) and shows the camera from the webcam URLs. Its shutdown and reboot buttons find no
system commands. Zeroconf discovery is not offered: add the integration by hand.

**Cura (OctoPrint Connection plugin).** Add the instance manually with ankerctl's address, open
pairing, and click **Request** in Cura; approve with `read` + `files` (+ `control` to start
prints). Cura checks the key with `/api/settings`, reads `/api/version`, a passive `/api/login`
and `/api/printerprofiles`, and polls `/api/printer` and `/api/job`.

**OctoPod (iOS) and similar apps.** OctoPod can pair the same way. Its live view needs OctoPrint's
push socket (`/sockjs/websocket`), which ankerctl does not provide; such apps get REST snapshots only.
