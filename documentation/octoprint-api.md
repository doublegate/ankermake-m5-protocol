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

## Errors

On OctoPrint's paths, errors are JSON, `{"error": "<message>"}`, never an HTML page: `404` for
an unknown path or file, `405` for a wrong method, `409` when the printer's state does not allow
the request (offline, busy), `400` for invalid input. Routes elsewhere in ankerctl keep their
own error pages. The upload's own refusals (`503` when the printer cannot be reached) stay plain
text, because PrusaSlicer and OrcaSlicer show that text to the user.

## Client setup

**OrcaSlicer and PrusaSlicer.** Add a physical printer with the host type **OctoPrint**, the
URL of ankerctl (for example `http://ankerctl.local:4470`) and, when ankerctl has an API key,
that key in **API Key / Password**. **Test** calls `GET /api/version`; **Send** uploads with
`POST /api/files/local`, and **Send and Print** adds `print=true`.

**Cura (OctoPrint Connection plugin), Home Assistant (`octoprint` integration).** Both need more
of the API (settings, application keys) than ankerctl serves yet; this page lists them once they
work.
