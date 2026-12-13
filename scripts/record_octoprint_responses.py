#!/usr/bin/env python3
"""Record OctoPrint 2.0.3's REST responses for the contract tests (T-09.2-03).

Writes ``tests/data/octoprint_2_0_3_responses.json``: responses from a real OctoPrint, requested
without the ``X-OctoPrint-Api-Version`` header (the shapes ankerctl serves, ADR 0013), sanitised.
Only responses are stored; no OctoPrint code enters this repository (OctoPrint is AGPL-3.0).

Run OctoPrint in a throwaway environment outside this repository, bound to loopback only, with
its bundled virtual printer, the first-run wizard skipped and a global API key (still honoured by
2.0.x):

    uv venv -p 3.13 /tmp/op203 && uv pip install -p /tmp/op203/bin/python "OctoPrint==2.0.3"
    mkdir /tmp/op203-base && cat > /tmp/op203-base/config.yaml <<'EOF'
    server: {firstRun: false, onlineCheck: {enabled: false}, seenWizards: {corewizard: 4}}
    plugins:
      virtual_printer: {enabled: true}
      tracking: {enabled: false}
      discovery: {zeroConf: [], upnpUuid: 00000000-0000-4000-8000-000000000000}
    api: {key: RECORDINGADMINKEY0123456789ABCDEF}
    EOF
    /tmp/op203/bin/octoprint --basedir /tmp/op203-base user add recorder --password recorder-pass --admin
    /tmp/op203/bin/octoprint --basedir /tmp/op203-base serve --host 127.0.0.1 --port 5005

then, from the repository root (it uploads and prints a small file on the virtual printer):

    python scripts/record_octoprint_responses.py --base http://127.0.0.1:5005 --key RECORDINGADMINKEY0123456789ABCDEF

Values that differ per run (progress, file positions) stay as recorded; the tests compare key
sets, JSON types and status codes, not values.
"""

import argparse
import json
import re
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "tests" / "data" / "octoprint_2_0_3_responses.json"
SETTINGS_SECTIONS = ("api", "feature", "gcodeAnalysis", "plugins", "webcam")
PLACEHOLDER_HOST = "http://octoprint.invalid"


class Recorder:
    def __init__(self, base: str, key: str) -> None:
        self.base, self.key = base.rstrip("/"), key
        self.responses: dict[str, dict] = {}

    def call(self, method, path, body=None, key=True, headers=None, raw=None, content_type=None):
        hdrs = dict(headers or {})
        if key:
            hdrs["X-Api-Key"] = self.key
        data = None
        if body is not None:
            data, hdrs["Content-Type"] = json.dumps(body).encode(), "application/json"
        if raw is not None:
            data, hdrs["Content-Type"] = raw, content_type
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=hdrs)  # noqa: S310 -- operator-given URL
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310
                status, resp_headers, text = resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as err:
            status, resp_headers, text = err.code, dict(err.headers), err.read()
        try:
            parsed = json.loads(text) if text else None
        except ValueError:
            parsed = {"_non_json": text[:200].decode("latin1")}
        return {
            "method": method,
            "path": path,
            "status": status,
            "headers": {k: v for k, v in resp_headers.items() if k.lower() in ("location", "allow")},
            "body": parsed,
        }

    def save(self, name, response):
        self.responses[name] = response
        print(f"{name}: {response['status']}")
        return response


def record(rec: Recorder) -> None:
    rec.save("version", rec.call("GET", "/api/version"))
    rec.save("server", rec.call("GET", "/api/server"))
    rec.save("printer_no_key", rec.call("GET", "/api/printer", key=False))
    rec.save("printer_wrong_key", rec.call("GET", "/api/printer", key=False, headers={"X-Api-Key": "wrong"}))
    rec.call("POST", "/api/connection", {"command": "disconnect"})
    time.sleep(2)
    rec.save("connection_closed", rec.call("GET", "/api/connection"))
    rec.save("printer_offline", rec.call("GET", "/api/printer"))
    rec.save("job_offline", rec.call("GET", "/api/job"))
    rec.save("job_pause_offline", rec.call("POST", "/api/job", {"command": "pause", "action": "pause"}))
    rec.save("tool_offline", rec.call("POST", "/api/printer/tool", {"command": "target", "targets": {"tool0": 0}}))
    rec.save("command_offline", rec.call("POST", "/api/printer/command", {"command": "M115"}))
    rec.save("settings", rec.call("GET", "/api/settings"))
    rec.save("currentuser", rec.call("GET", "/api/currentuser"))
    rec.save("login_passive", rec.call("POST", "/api/login", {"passive": True}))
    rec.save("logout", rec.call("POST", "/api/logout"))
    rec.save("printerprofiles", rec.call("GET", "/api/printerprofiles"))
    rec.save("printerprofile_default", rec.call("GET", "/api/printerprofiles/_default"))
    rec.save("system_commands", rec.call("GET", "/api/system/commands"))
    rec.save("system_command_unknown", rec.call("POST", "/api/system/commands/core/nosuchthing"))
    rec.save("appkeys_probe", rec.call("GET", "/plugin/appkeys/probe", key=False))
    req = rec.save("appkeys_request", rec.call("POST", "/plugin/appkeys/request", {"app": "Recorder"}, key=False))
    token = (req["body"] or {}).get("app_token")
    rec.save("appkeys_poll_pending", rec.call("GET", f"/plugin/appkeys/request/{token}", key=False))
    rec.save("appkeys_poll_unknown", rec.call("GET", "/plugin/appkeys/request/unknowntoken", key=False))
    rec.call("POST", "/api/connection", {"command": "connect", "port": "VIRTUAL", "baudrate": 115200})
    for _ in range(30):
        conn = rec.call("GET", "/api/connection")
        if conn["body"]["current"]["state"] == "Operational":
            break
        time.sleep(1)
    rec.save("connection_operational", conn)
    rec.save("printer_operational", rec.call("GET", "/api/printer"))
    rec.save("printer_history", rec.call("GET", "/api/printer?history=true&limit=2"))
    rec.save("printer_exclude", rec.call("GET", "/api/printer?exclude=temperature,sd"))
    rec.save("printer_chamber", rec.call("GET", "/api/printer/chamber"))
    rec.save("job_operational", rec.call("GET", "/api/job"))
    rec.save("tool_target", rec.call("POST", "/api/printer/tool", {"command": "target", "targets": {"tool0": 0}}))
    rec.save("tool_bad_target", rec.call("POST", "/api/printer/tool", {"command": "target", "targets": {"tool9": 0}}))
    rec.save("bed_target", rec.call("POST", "/api/printer/bed", {"command": "target", "target": 0}))
    rec.save("printhead_home", rec.call("POST", "/api/printer/printhead", {"command": "home", "axes": ["x", "y"]}))
    rec.save("printhead_jog", rec.call("POST", "/api/printer/printhead", {"command": "jog", "x": 1, "y": -1}))
    rec.save("command_single", rec.call("POST", "/api/printer/command", {"command": "M115"}))
    rec.save("command_list", rec.call("POST", "/api/printer/command", {"commands": ["M115", "M114"]}))
    rec.save("command_mixed", rec.call("POST", "/api/printer/command", {"command": "M115", "commands": ["M114"]}))
    rec.save("command_unknown", rec.call("POST", "/api/printer/command", {"foo": 1}))
    rec.save("job_pause_idle", rec.call("POST", "/api/job", {"command": "pause", "action": "pause"}))
    rec.save("job_start_nothing", rec.call("POST", "/api/job", {"command": "start"}))
    rec.save("job_unknown", rec.call("POST", "/api/job", {"command": "nosuchthing"}))
    rec.save("connection_connect", rec.call("POST", "/api/connection", {"command": "connect"}))
    boundary = uuid.uuid4().hex
    gcode = b";TIME:600\nG28\n" + b"G1 X10 Y10 F3000\nG4 P500\n" * 400 + b"M84\n"
    body = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="cube.gcode"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode()
    tail = f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="print"\r\n\r\nfalse\r\n--{boundary}--\r\n'
    body += gcode + tail.encode()
    multipart = f"multipart/form-data; boundary={boundary}"
    rec.save("upload", rec.call("POST", "/api/files/local", raw=body, content_type=multipart))
    bad_fields = (("upload_bad_path", "path", "../outside"), ("upload_bad_name", "filename", "a\nb.gcode"))
    for name, field, value in bad_fields:
        bad = body.replace(
            f"--{boundary}--".encode(),
            f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"\r\n\r\n{value}\r\n--{boundary}--'.encode(),
        )
        rec.save(name, rec.call("POST", "/api/files/local", raw=bad, content_type=multipart))
    # OctoPrint 2.0.3 sanitises both (folder "outside", file "ab.gcode"); remove them so runs repeat.
    for leftover in ("/api/files/local/outside", "/api/files/local/ab.gcode"):
        rec.call("DELETE", leftover)
    time.sleep(3)
    rec.save("files", rec.call("GET", "/api/files"))
    rec.save("files_local", rec.call("GET", "/api/files/local"))
    rec.save("file_local", rec.call("GET", "/api/files/local/cube.gcode"))
    rec.save("file_local_missing", rec.call("GET", "/api/files/local/missing.gcode"))
    rec.save("files_sdcard", rec.call("GET", "/api/files/sdcard"))
    rec.save("file_unknown_command", rec.call("POST", "/api/files/local/cube.gcode", {"command": "nosuchthing"}))
    rec.save("file_select_missing", rec.call("POST", "/api/files/local/missing.gcode", {"command": "select"}))
    rec.save("file_select", rec.call("POST", "/api/files/local/cube.gcode", {"command": "select"}))
    rec.save("job_selected", rec.call("GET", "/api/job"))
    rec.save("file_unselect", rec.call("POST", "/api/files/local/cube.gcode", {"command": "unselect"}))
    rec.call("POST", "/api/files/local/cube.gcode", {"command": "select"})
    rec.save("job_start", rec.call("POST", "/api/job", {"command": "start"}))
    time.sleep(4)
    rec.save("job_printing", rec.call("GET", "/api/job"))
    rec.save("printer_printing", rec.call("GET", "/api/printer"))
    rec.save("connection_printing", rec.call("GET", "/api/connection"))
    rec.save("job_start_printing", rec.call("POST", "/api/job", {"command": "start"}))
    rec.save("printhead_printing", rec.call("POST", "/api/printer/printhead", {"command": "jog", "x": 1}))
    rec.save("file_delete_printing", rec.call("DELETE", "/api/files/local/cube.gcode"))
    rec.save("job_resume_printing", rec.call("POST", "/api/job", {"command": "pause", "action": "resume"}))
    rec.save("job_pause", rec.call("POST", "/api/job", {"command": "pause", "action": "pause"}))
    time.sleep(3)
    rec.save("job_paused", rec.call("GET", "/api/job"))
    rec.save("printer_paused", rec.call("GET", "/api/printer"))
    rec.save("job_cancel", rec.call("POST", "/api/job", {"command": "cancel"}))
    time.sleep(3)
    rec.save("file_delete", rec.call("DELETE", "/api/files/local/cube.gcode"))
    rec.save("file_delete_missing", rec.call("DELETE", "/api/files/local/cube.gcode"))
    rec.save("method_not_allowed", rec.call("DELETE", "/api/version"))


def _scrub(value, base, key=None):
    if isinstance(value, dict):
        return {k: _scrub(v, base, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub(v, base) for v in value]
    if isinstance(value, str):
        if key in ("app_token",):
            return "APP_TOKEN"
        if key in ("session", "_credentials_seen"):
            return "GENERATED"
        value = value.replace(base, PLACEHOLDER_HOST)
        return re.sub(r"(/plugin/appkeys/(?:request|auth)/)[A-Za-z0-9_-]+", r"\1APP_TOKEN", value)
    if key == "date" and isinstance(value, int):
        return 1700000000
    if key in ("free", "total") and isinstance(value, int):
        return 1000000000
    return value


def sanitise(responses: dict, base: str) -> dict:
    fixtures = {}
    for name, resp in responses.items():
        body = resp["body"]
        if name == "settings":
            # Trimmed to what ankerctl serves; the rest holds local paths and the API key.
            body = {k: body[k] for k in SETTINGS_SECTIONS}
            body["api"] = {k: v for k, v in body["api"].items() if k != "key"}
            body["plugins"] = {"discovery": body["plugins"]["discovery"]}
        fixtures[name] = {
            "method": resp["method"],
            "path": _scrub(resp["path"], base),
            "status": resp["status"],
            "headers": _scrub(resp["headers"], base),
            "body": _scrub(body, base),
        }
    return {
        "_recorded": {
            "server": "OctoPrint 2.0.3 (PyPI) with its bundled virtual printer, local and loopback-only",
            "request_headers": "X-Api-Key with the global key (none or a wrong one where the name says so); "
            "no X-OctoPrint-Api-Version header",
            "sanitised": "host -> http://octoprint.invalid; app tokens, session and credential timestamps "
            "replaced; file dates and free/total replaced by constants; /api/settings trimmed to the sections "
            "ankerctl serves, api.key removed",
            "recorder": "scripts/record_octoprint_responses.py",
            "note": "Recorded responses only; no OctoPrint code. Compared by key set, types and status codes "
            "(tests/test_octoprint_contract.py).",
        },
        "responses": fixtures,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="http://127.0.0.1:5005", help="OctoPrint's URL (loopback)")
    parser.add_argument("--key", required=True, help="OctoPrint's global API key of the throwaway instance")
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()
    rec = Recorder(args.base, args.key)
    record(rec)
    version = rec.responses["version"]["body"] or {}
    if version.get("server") != "2.0.3":
        raise SystemExit(f"expected OctoPrint 2.0.3, got {version.get('server')!r}")
    doc = sanitise(rec.responses, rec.base)
    if args.key in json.dumps(doc):
        raise SystemExit("the API key survived sanitising; nothing written")
    args.out.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
