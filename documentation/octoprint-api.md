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
| `/api/printer` | GET | temperatures and state flags from the printer's MQTT state; `409` when the printer has sent nothing for 60 s |
| `/api/job` | GET | file name, progress and times of the current print |
| `/api/files/local` | POST | upload from a slicer (`print=true` prints, the default `false` only transfers the file) |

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

## Errors

On OctoPrint's paths, errors are JSON, `{"error": "<message>"}`, never an HTML page: `403` for a
missing, wrong or insufficient key, `404` for
an unknown path or file, `405` for a wrong method, `409` when the printer's state does not allow
the request (offline, busy), `400` for invalid input. Routes elsewhere in ankerctl keep their
own error pages. The upload's own refusals (`503` when the printer cannot be reached) stay plain
text, because PrusaSlicer and OrcaSlicer show that text to the user.

## Client setup

**OrcaSlicer and PrusaSlicer.** Add a physical printer with the host type **OctoPrint**, the
URL of ankerctl (for example `http://ankerctl.local:4470`) and, when ankerctl has an API key,
an application key in **API Key / Password** (scopes `read` + `files`, plus `control` for
**Send and Print**; the admin key also works). **Test** calls `GET /api/version`; **Send** uploads
with `POST /api/files/local`, and **Send and Print** adds `print=true`.

**Cura (OctoPrint Connection plugin), Home Assistant (`octoprint` integration).** Both use the
pairing flow above; their status pages also need routes (`/api/settings` and others) that arrive
in the next steps of v1.19.0.

**OctoPod (iOS) and similar apps.** OctoPod can pair the same way. Its live view needs OctoPrint's
push socket (`/sockjs/websocket`), which ankerctl does not provide; such apps get REST snapshots only.
