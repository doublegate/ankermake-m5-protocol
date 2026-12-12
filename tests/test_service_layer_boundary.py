"""ARCH-02: route handlers do not open MQTT connections themselves.

One-shot printer queries (bed leveling grid, storage file list, G-code reports, settings
summary) live in web/printer_ops.py, which opens a short-lived client and always disconnects
it; everything else goes through the per-printer MqttQueue (web.runtime.borrow_mqtt). The web
app module and the route blueprints must not call the cli.mqtt connection functions directly.
"""

import ast
from pathlib import Path

import web.printer_ops

WEB = Path(__file__).resolve().parent.parent / "web"
DIRECT_MQTT_CALLS = {"mqtt_open", "mqtt_gcode_dump", "mqtt_file_list_probe", "mqtt_command"}


def _direct_mqtt_calls(path):
    calls = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            if name in DIRECT_MQTT_CALLS:
                calls.append(f"{path.name}:{node.lineno} {name}")
    return calls


def test_route_modules_make_no_direct_mqtt_calls():
    route_files = [WEB / "__init__.py", *sorted((WEB / "routes").glob("*.py"))]
    offenders = [call for path in route_files for call in _direct_mqtt_calls(path)]
    assert offenders == []


def test_printer_ops_is_where_the_direct_queries_live():
    """The guard above is not vacuous: the direct queries exist, in the service layer."""
    calls = _direct_mqtt_calls(Path(web.printer_ops.__file__))
    assert any("mqtt_open" in call for call in calls)
    assert any("mqtt_gcode_dump" in call for call in calls)
