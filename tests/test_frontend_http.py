"""The web UI's one fetch() wrapper, apiFetch() in static/js/core/http.js (QUAL-08, T-06.1-04).

node runs the page's own module against a stubbed global fetch() that answers with real
``Response`` objects, so JSON, text and Blob bodies behave as they do in the browser.
"""

import json
import re

from _frontend_js import JS_DIR, module_url, modules, run_module

HTTP = module_url("core/http.js")


def _run(cases):
    """Run ``cases`` (JS: an async function returning a JSON-able value) with a recording fetch."""
    script = f"""
import {{ apiFetch }} from {HTTP!r};
const calls = [];
let answer = null;
globalThis.fetch = async (url, init) => {{
    calls.push({{ url, init: {{ ...init, body: init.body === undefined ? null : String(init.body) }} }});
    if (answer instanceof Error) throw answer;
    return answer;
}};
const respond = (body, status = 200, type = "application/json") => {{
    answer = new Response(body, {{ status, headers: {{ "Content-Type": type }} }});
    return answer;
}};
const result = await ({cases})();
process.stdout.write(JSON.stringify({{ result, calls }}));
"""
    return json.loads(run_module(script))


def test_json_option_encodes_the_body_and_keeps_other_options():
    out = _run(
        """async () => {
    respond('{"ok": true}');
    const r = await apiFetch("/api/x", {
        method: "POST", json: { a: 1 }, headers: { "X-Extra": "1" }, cache: "no-store",
    });
    respond("{}");
    await apiFetch("/api/y");
    return { data: r.data, error: r.error };
}"""
    )
    assert out["result"] == {"data": {"ok": True}, "error": None}
    first, second = out["calls"]
    assert first["url"] == "/api/x"
    assert first["init"] == {
        "method": "POST",
        "headers": {"Content-Type": "application/json", "X-Extra": "1"},
        "body": '{"a":1}',
        "cache": "no-store",
    }
    # Without options the request is a plain GET, exactly as fetch(url) sends it.
    assert second == {"url": "/api/y", "init": {"body": None}}


def test_errors_use_the_server_message_or_the_status_code():
    out = _run(
        """async () => {
    const results = [];
    respond('{"error": "Unauthorized: valid API key required"}', 401);
    results.push(await apiFetch("/a"));
    respond("<html>Bad gateway</html>", 502, "text/html");   // a proxy's error page
    results.push(await apiFetch("/b"));
    respond('{"error": ""}', 404);
    results.push(await apiFetch("/c"));
    respond("not json", 200, "text/plain");                  // lenient: data falls back to {}
    results.push(await apiFetch("/d"));
    return results.map((r) => ({ status: r.resp.status, data: r.data, error: r.error }));
}"""
    )
    assert out["result"] == [
        {
            "status": 401,
            "data": {"error": "Unauthorized: valid API key required"},
            "error": "Unauthorized: valid API key required",
        },
        {"status": 502, "data": {}, "error": "HTTP 502"},
        {"status": 404, "data": {"error": ""}, "error": "HTTP 404"},
        {"status": 200, "data": {}, "error": None},
    ]


def test_strict_rejects_a_2xx_answer_that_is_not_json_only():
    out = _run(
        """async () => {
    respond("not json", 200, "text/plain");
    let rejected = null;
    try { await apiFetch("/a", { strict: true }); } catch (err) { rejected = err.name; }
    respond("<html></html>", 500, "text/html");
    const failed = await apiFetch("/b", { strict: true });
    respond('{"n": 1}');
    const fine = await apiFetch("/c", { strict: true });
    // "always": any answer must be JSON, as .then((r) => r.json()) required.
    respond("<html></html>", 502, "text/html");
    let rejectedAlways = null;
    try { await apiFetch("/d", { strict: "always" }); } catch (err) { rejectedAlways = err.name; }
    respond('{"error": "busy"}', 503);
    const jsonError = await apiFetch("/e", { strict: "always" });
    return {
        rejected, failed: [failed.data, failed.error], fine: fine.data,
        rejectedAlways, jsonError: [jsonError.data, jsonError.error],
    };
}"""
    )
    assert out["result"] == {
        "rejected": "SyntaxError",
        "failed": [{}, "HTTP 500"],
        "fine": {"n": 1},
        "rejectedAlways": "SyntaxError",
        "jsonError": [{"error": "busy"}, "busy"],
    }


def test_text_blob_and_unread_bodies():
    out = _run(
        """async () => {
    respond("plain words", 200, "text/plain");
    const text = await apiFetch("/t", { parse: "text" });
    respond("JPEGDATA", 200, "image/jpeg");
    const blob = await apiFetch("/b", { parse: "blob" });
    respond('{"error": "Snapshot unavailable"}', 503);
    const blobFailed = await apiFetch("/b", { parse: "blob" });
    const untouched = respond('{"x": 1}', 404);
    const none = await apiFetch("/n", { parse: "none", method: "POST" });
    return {
        text: text.data,
        blob: [blob.data instanceof Blob, await blob.data.text()],
        blobFailed: [blobFailed.data, blobFailed.error],
        none: [none.data, none.error, untouched.bodyUsed, none.resp === untouched],
    };
}"""
    )
    assert out["result"] == {
        "text": "plain words",
        "blob": [True, "JPEGDATA"],
        "blobFailed": [{"error": "Snapshot unavailable"}, "Snapshot unavailable"],
        "none": [None, "HTTP 404", False, True],
    }


def test_network_failures_reject_like_fetch():
    out = _run(
        """async () => {
    answer = new TypeError("Failed to fetch");
    try { await apiFetch("/a"); return "resolved"; } catch (err) { return `${err.name}: ${err.message}`; }
}"""
    )
    assert out["result"] == "TypeError: Failed to fetch"


def test_every_request_goes_through_api_fetch():
    """T-06.1-04: no module calls fetch() itself; core/http.js is the only caller."""
    offenders = []
    for path in modules():
        if path == JS_DIR / "core" / "http.js":
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("//", 1)[0]
            if re.search(r"(?<![\w.])fetch\(", code):
                offenders.append(f"{path.relative_to(JS_DIR)}:{number}")
    assert offenders == []
    assert "apiFetch(" in (JS_DIR / "core" / "http.js").read_text(encoding="utf-8")
