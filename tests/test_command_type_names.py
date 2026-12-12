"""MQTT command types are named from the protocol specification (T-06.5-01, ARCH-06).

`specification/mqtt.stf` (enum MqttMsgType) is the one catalog of command types. transwarp
generates `libflagship/mqtt.py` (Python) and `static/js/core/mqtt-msg-type.js` (the web UI's ES
module) from it, and the code compares `commandType` against those names, never against bare
numbers such as 1085. These tests parse the three files directly, so they hold even where the
generator itself is not installed (tests/test_codegen_reproducible.py then skips).
"""

import ast
import json
import re
from pathlib import Path

from _frontend_js import module_url, modules, run_module, source

from libflagship.mqtt import MqttMsgType

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "specification" / "mqtt.stf"
JS_MODULE = "core/mqtt-msg-type.js"

# Command types the fork handles that the original catalog lacked (ARCH-06).
OBSERVED = {
    "ZZ_MQTT_CMD_STOP_COMPLETE": 1057,
    "ZZ_MQTT_CMD_FILAMENT_RUNOUT": 1085,
    "ZZ_MQTT_CMD_FILAMENT_RUNOUT_CLEAR": 1086,
}


def _spec_constants():
    text = SPEC.read_text(encoding="utf-8")
    block = text.split("enum MqttMsgType", 1)[1].split("\nenum ", 1)[0].split("\nstruct ", 1)[0]
    return {name: int(value, 16) for name, value in re.findall(r"^\s+(ZZ_\w+)\s*=\s*(0x[0-9a-fA-F]+)", block, re.M)}


def test_python_enum_matches_the_specification():
    assert {m.name: m.value for m in MqttMsgType} == _spec_constants()


def test_observed_command_types_are_in_the_specification():
    spec = _spec_constants()
    for name, value in OBSERVED.items():
        assert spec.get(name) == value


def test_js_module_matches_the_specification():
    out = run_module(
        f'import {{ MqttMsgType }} from "{module_url(JS_MODULE)}";\n'
        "console.log(JSON.stringify({frozen: Object.isFrozen(MqttMsgType), values: MqttMsgType}));"
    )
    result = json.loads(out)
    assert result["frozen"]
    assert result["values"] == _spec_constants()


def test_js_module_source_lists_every_command_type():
    """Without node: the generated module carries every constant with its spec value."""
    js = source(JS_MODULE)
    found = {name: int(value, 16) for name, value in re.findall(r"(ZZ_\w+)\s*:\s*(0x[0-9a-fA-F]+)", js)}
    assert found == _spec_constants()


# ------------------------------------------------------------------ no bare numbers


def _mentions_command_type(node):
    text = ast.unparse(node)
    return "commandType" in text or "command_type" in text or "cmdtype" in text


def _int_literals(node):
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return [node.value]
    if isinstance(node, ast.Tuple | ast.List | ast.Set):
        return [v for elt in node.elts for v in _int_literals(elt)]
    return []


def _python_sources():
    yield ROOT / "ankerctl.py"
    for package in ("cli", "web", "libflagship"):
        for path in sorted((ROOT / package).rglob("*.py")):
            if path.name not in {"mqtt.py", "pppp.py", "amtypes.py"} or path.parent.name != "libflagship":
                yield path


def test_python_compares_command_types_by_name():
    offenders = []
    for path in _python_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Compare):
                sides = [node.left, *node.comparators]
                if any(_mentions_command_type(s) for s in sides) and any(_int_literals(s) for s in sides):
                    offenders.append(f"{path.relative_to(ROOT)}:{node.lineno}: {ast.unparse(node)}")
    assert offenders == []


def test_python_command_type_sets_use_names():
    """Module-level sets of command types (STOP_CONFIRMATION_COMMAND_TYPES) hold enum members."""
    offenders = []
    for path in _python_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            names = ast.unparse(node.targets[0]) if isinstance(node, ast.Assign) else ""
            if "COMMAND_TYPE" in names and _int_literals(node.value):
                offenders.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert offenders == []


def test_js_compares_command_types_by_name():
    offenders = []
    for path in modules():
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"commandType\)?\s*[!=]==?\s*\d|\d\s*[!=]==?\s*\S*commandType", line):
                offenders.append(f"{path.name}:{lineno}: {line.strip()}")
    assert offenders == []


def test_the_dead_generated_libflagship_js_is_gone():
    """ARCH-06: static/libflagship.js was generated but never loaded by any page."""
    assert not (ROOT / "static" / "libflagship.js").exists()
