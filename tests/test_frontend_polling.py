"""Front-end polling (T-05.2-04): a hidden browser tab stops polling the Pi, and the
temperature chart redraws only when there is something new."""

import re

import pytest
from _frontend_js import module_url, run_module, source

JS = source()  # every module of the page
HOME = source("tabs/home.js")
UTIL = module_url("core/util.js")


def test_when_visible_skips_hidden_tabs():
    out = run_module(
        f"import {{ whenVisible }} from {UTIL!r};\n"
        "globalThis.document = { hidden: false };"
        "\nlet calls = 0; const poll = whenVisible(function (x) { calls += x; return 'ran'; });"
        "\nconst a = poll(1); document.hidden = true; const b = poll(10); document.hidden = false; poll(100);"
        "\nprocess.stdout.write(JSON.stringify([calls, a, b === undefined]));"
    )
    assert out == '[101,"ran",true]'


@pytest.mark.parametrize(
    "poll",
    [
        "setInterval(whenVisible(pollHomeConsoleUpdates)",
        "_printerRuntimePollInterval = setInterval(whenVisible(",
        '["printerAlertPoll"] = setInterval(whenVisible(',
        '["tempChartRefresh"] = setInterval(whenVisible(',
        "_timelapseVideoInterval = setInterval(whenVisible(",
        "_timelapseSnapshotInterval = setInterval(whenVisible(",
        "setInterval(whenVisible(dbgRefreshState)",
        "setInterval(whenVisible(dbgRefreshServices)",
        "setInterval(whenVisible(dbgLoadLogContent)",
    ],
)
def test_server_polls_pause_while_hidden(poll):
    assert poll in JS


def test_a_shown_tab_refreshes_at_once():
    listener = re.search(r'document\.addEventListener\("visibilitychange".*?\n    \}\);', HOME, re.S).group(0)
    assert "loadPrinterRuntimeState()" in listener
    assert "pollHomeConsoleUpdates()" in listener


def test_the_temperature_chart_redraws_for_every_new_sample_and_window_change():
    """The buffer stays at its maximum length once full (one sample in, one out), so the
    redraw must key on the newest sample itself, and on the selected window."""
    out = run_module(
        f"import {{ tempChartNeedsRedraw }} from {UTIL!r};\n"
        + """
const a = {t: 1}, b = {t: 2};
const r = {latest: a, windowSec: 300, at: 1000};
process.stdout.write(JSON.stringify([
  tempChartNeedsRedraw(r, a, 300, 2000),   // nothing new: skip
  tempChartNeedsRedraw(r, b, 300, 2000),   // new sample, same buffer length: redraw
  tempChartNeedsRedraw(r, a, 600, 2000),   // window changed: redraw
  tempChartNeedsRedraw(r, a, 300, 31000),  // 30 s on: redraw so old points leave
]));"""
    )
    assert out == "[false,true,true,true]"


def test_the_temperature_chart_uses_the_redraw_check():
    chart = source("tabs/home-chart.js")
    refresh = re.search(r'\["tempChartRefresh"\] = setInterval\(.*?\}\), 2000\);', chart, re.S).group(0)
    assert "tempChartNeedsRedraw(" in refresh
    assert "tempChartRenderedLength" not in refresh  # the length-based gate missed samples once full


def _fn(name, js):
    """A module-level function of ``js``, up to its closing brace in column 0."""
    return re.search(rf"function {name}\([^)]*\) \{{.*?\n\}}", js, re.S).group(0)


def test_retry_after_is_read_from_a_503_only():
    out = run_module(
        f"import {{ retryAfterMs }} from {UTIL!r};\n"
        "process.stdout.write(JSON.stringify(["
        "retryAfterMs(503, '48'), retryAfterMs(503, '900'), retryAfterMs(503, null),"
        "retryAfterMs(503, 'soon'), retryAfterMs(503, '-3'), retryAfterMs(200, '48'), retryAfterMs(502, '48')]));"
    )
    assert out == "[48000,300000,0,0,0,0,0]"


def test_runtime_polling_honours_retry_after():
    """During a reconnect back-off the page polled runtime-state every 5 s although each answer
    said when to come back: about 60 requests in a 5-minute back-off."""
    body = _fn("loadPrinterRuntimeState", HOME)
    assert "Date.now() < _printerRuntimeRetryAt" in body
    assert 'retryAfterMs(resp.status, resp.headers.get("Retry-After"))' in body
    reconnect = HOME[HOME.index('"/api/mqtt/reconnect"') - 400 : HOME.index('"/api/mqtt/reconnect"')]
    assert "_printerRuntimeRetryAt = 0" in reconnect  # the Reconnect button polls again at once


def test_live_mqtt_messages_end_the_polling_wait():
    """Another tab's reconnect can bring the printer back before this tab's Retry-After ends; a
    message on /ws/mqtt shows it is talking again (review of #40)."""
    handler = HOME[HOME.index("sockets.mqtt = new AutoWebSocket(") :]
    message = handler[handler.index("message: function (ev) {") :][:400]
    assert "_printerRuntimeRetryAt = 0" in message
