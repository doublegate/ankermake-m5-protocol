import hashlib
import json
from pathlib import Path

from _frontend_js import JS_DIR, module_url, modules, run_module, source

from cli.countrycodes import country_codes


def test_countrycodes_snapshot_guard():
    normalized = json.dumps(country_codes, sort_keys=True, separators=(",", ":"))
    by_code = {entry["c"]: entry["n"] for entry in country_codes}

    assert len(country_codes) == 249
    assert by_code["DE"] == "Germany"
    assert by_code["US"] == "United States"
    assert by_code["JP"] == "Japan"
    assert (
        hashlib.sha256(normalized.encode()).hexdigest()
        == "efe89ec0eb41a86eeb0b1254ccc5c8f3868f1194120984d8b306584a7d11a037"
    )


_STATIC = Path(__file__).resolve().parent.parent / "static"


def _ankersrv_js():
    """Every ES module of the page (static/js), split out of the former static/ankersrv.js."""
    return source()


def test_autolevel_progress_label_is_english():
    """FORK-04: the auto-leveling progress label was left in German ("Punkt")."""
    js = _ankersrv_js()
    assert "Punkt" not in js
    assert "Auto-Leveling… Point ${escapeHtml(point)} / ${total}" in js
    catalog = json.loads((_STATIC / "i18n" / "en_EN.json").read_text(encoding="utf-8"))
    assert catalog["setup.autolevel_progress"] == "Auto-Leveling… Point {point} / {total}"


def test_ui_never_reports_http_errors_with_status_text():
    """FEAT-01 / ARCH-11 / QUAL-08: resp.statusText is always empty over HTTP/2 (RFC 9113 has
    no reason phrase), so "HTTP Error 401: " told the user nothing. Failed requests must show
    the server's JSON ``error`` and fall back to the status code."""
    js = _ankersrv_js()
    assert "resp.statusText" not in js
    assert "HTTP Error ${" not in js
    assert "function httpErrorMessage(resp, data)" in js
    # Every request goes through apiFetch() (T-06.1-04, tests/test_frontend_http.py), whose
    # `error` is httpErrorMessage(); the converted call sites show that instead of rolling their own.
    http = source("core/http.js")
    assert "error: resp.ok ? null : httpErrorMessage(resp, data)" in http
    assert js.count("throw new Error(error);") >= 15
    assert "data.error || `HTTP ${resp.status}`" not in js
    for line in js.splitlines():
        if '"Unknown error"' in line:
            assert "resp.status" in line, line.strip()


def test_http_error_message_prefers_server_error_and_falls_back_to_status():
    script = (
        f"import {{ httpErrorMessage }} from {module_url('core/util.js')!r};"
        + """
const cases = [
  [{status: 401, statusText: ""}, {error: "Unauthorized: valid API key required"}],
  [{status: 502, statusText: ""}, {}],
  [{status: 500, statusText: ""}, null],
  [{status: 404, statusText: "NOT FOUND"}, {error: ""}],
  [{status: 400, statusText: ""}, "not json"],
];
console.log(JSON.stringify(cases.map(([r, d]) => httpErrorMessage(r, d))));
"""
    )
    assert json.loads(run_module(script)) == [
        "Unauthorized: valid API key required",
        "HTTP 502",
        "HTTP 500",
        "HTTP 404",
        "HTTP 400",
    ]


def test_every_asset_a_template_loads_exists():
    """A front-end library upgrade must update every page (locked.html kept 5.3.0-alpha3)."""
    import re

    referenced = set()
    for page in _STATIC.glob("*.html"):
        text = page.read_text(encoding="utf-8")
        referenced |= set(re.findall(r"static_(?:css|script|module)\(\s*\"([^\"]+)\"", text))
    assert "js/main.js" in referenced
    missing = sorted(p for p in referenced if not (_STATIC / p).is_file())
    assert missing == []


def test_the_page_modules_link_and_only_declare_at_import():
    """T-06.1-03: node links main.js and every module it imports, so each imported name is
    exported where it is imported from. ``$`` is stubbed to record the DOM-ready callback
    without running it: importing must not touch the DOM (all of that is in init())."""
    out = run_module(
        "const ready = []; globalThis.$ = (fn) => { ready.push(typeof fn); };\n"
        f"await import({module_url('main.js')!r});\n"
        "process.stdout.write(JSON.stringify(ready));"
    )
    assert out == '["function"]'


def test_main_runs_every_module_init_once():
    """Every module with an init() is imported by main.js and its init() called exactly once."""
    import re

    main = (JS_DIR / "main.js").read_text(encoding="utf-8")
    imported = dict(re.findall(r'import \{ init as (\w+) \} from "\./([\w/-]+\.js)";', main))
    with_init = {
        str(path.relative_to(JS_DIR))
        for path in modules()
        if re.search(r"^export function init\(\) \{", path.read_text(encoding="utf-8"), re.M)
    }
    assert sorted(imported.values()) == sorted(with_init)
    ready = main[main.index("$(function () {") :]
    for alias in imported:
        assert ready.count(f"{alias}();") == 1, alias
