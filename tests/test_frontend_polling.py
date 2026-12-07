"""Front-end polling (T-05.2-04): a hidden browser tab stops polling the Pi, and the
temperature chart redraws only when there is something new."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

JS = (Path(__file__).resolve().parent.parent / "static" / "ankersrv.js").read_text()


def _run_node(script):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    return subprocess.run(  # noqa: S603 -- node from PATH runs code cut from ankersrv.js
        [node, "-e", script], capture_output=True, text=True, check=True
    ).stdout


def test_when_visible_skips_hidden_tabs():
    fn = re.search(r"function whenVisible\(fn\) \{.*?\n    \}", JS, re.S).group(0)
    out = _run_node(
        "const document = { hidden: false };\n"
        + fn
        + "\nlet calls = 0; const poll = whenVisible(function (x) { calls += x; return 'ran'; });"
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
    listener = re.search(r'document\.addEventListener\("visibilitychange".*?\n    \}\);', JS, re.S).group(0)
    assert "loadPrinterRuntimeState()" in listener
    assert "pollHomeConsoleUpdates()" in listener


def test_the_temperature_chart_skips_redraws_without_new_samples():
    refresh = re.search(r'\["tempChartRefresh"\] = setInterval\(.*?\}\), 2000\);', JS, re.S).group(0)
    assert "tempData.length === tempChartRenderedLength" in refresh
