"""cli/env_registry.py lists exactly the environment variables the code reads (ARCH-07).

The registry feeds the generated documentation (docs/agents/configuration.md, the README table,
.env.example; scripts/gen_env_docs.py). These tests scan ankerctl.py, cli/, web/ and
libflagship/ for every environment read and fail when the code reads a variable the registry
does not list, when a listed variable is no longer read, or when a generated document is stale.
"""

import ast
import importlib.util
import inspect
import re
from pathlib import Path

import pytest

import cli.model
import cli.util
from cli.env_registry import BY_NAME, ENV_VARS, SECTION_NOTES, SECTIONS
from libflagship.notifications.events import EVENT_ENV_OVERRIDES

ROOT = Path(__file__).resolve().parent.parent
NAME_RE = re.compile(r"^[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*$")

# Calls that read the environment: function name -> position of the variable name.
READERS = {
    "getenv": 0,
    "env_str": 0,
    "env_bool": 0,
    "env_int": 0,
    "env_float": 0,
    "env_choice": 0,
    "env_path": 0,
    "_config_flag": 0,  # cli/model.py
    "_read_bool_env": 1,  # libflagship/notifications/apprise_client.py
    "_read_int_env": 1,
}

# Helpers that read a variable named by their caller: the callers are scanned instead.
WRAPPERS = {
    ("cli/model.py", "_config_flag"),
    ("libflagship/notifications/apprise_client.py", "_read_bool_env"),
    ("libflagship/notifications/apprise_client.py", "_read_int_env"),
}


def _dynamic_sources():
    """Reads whose variable comes from a table, with the names that table holds."""
    config_env_names = {
        name for section in cli.model.CONFIG_ENV_VARS.values() for _, names in section.values() for name in names
    }
    upload_rate = inspect.signature(cli.util.resolve_upload_rate_mbps_with_source).parameters["env_var"].default
    return {
        ("cli/model.py", "_config_env_value"): config_env_names,
        ("cli/util.py", "resolve_upload_rate_mbps_with_source"): {upload_rate},
        ("libflagship/notifications/apprise_client.py", "_resolve_settings"): set(EVENT_ENV_OVERRIDES.values()),
    }


def _sources():
    yield ROOT / "ankerctl.py"
    for package in ("cli", "web", "libflagship"):
        yield from sorted((ROOT / package).rglob("*.py"))


def _module_constants(trees):
    """Module-level ``NAME = "string"`` assignments of every scanned module."""
    constants = {}
    for tree in trees.values():
        for node in tree.body:
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        constants[target.id] = node.value.value
    return constants


def _is_environment(node):
    text = ast.unparse(node)
    return "environ" in text or text == "env" or text.endswith("_env") or text.endswith(".env")


def _read_target(node):
    """The expression naming the variable, when ``node`` reads (or sets) the environment."""
    if isinstance(node, ast.Call):
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else None
        if name in READERS and len(node.args) > READERS[name]:
            return node.args[READERS[name]]
        if name == "get" and isinstance(func, ast.Attribute) and _is_environment(func.value) and node.args:
            return node.args[0]
        for keyword in node.keywords:
            if keyword.arg == "envvar":  # click options
                return keyword.value
    if isinstance(node, ast.Subscript) and _is_environment(node.value):
        return node.slice
    if (
        isinstance(node, ast.Compare)
        and len(node.ops) == 1
        and isinstance(node.ops[0], ast.In | ast.NotIn)
        and _is_environment(node.comparators[0])
    ):
        return node.left
    return None


def _scan():
    """(names read, unresolved reads as "file:function:line: code")."""
    trees = {path: ast.parse(path.read_text(encoding="utf-8")) for path in _sources()}
    constants = _module_constants(trees)
    dynamic = _dynamic_sources()
    names, unresolved = set(), []

    def resolve(expr):
        if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
            return expr.value
        if isinstance(expr, ast.Name | ast.Attribute):
            return constants.get(expr.id if isinstance(expr, ast.Name) else expr.attr)
        return None

    def visit(node, rel, function):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            function = node.name
        target = _read_target(node)
        if target is not None:
            value = resolve(target)
            if value is not None:
                if NAME_RE.match(value):
                    names.add(value)
            elif (rel, function) in dynamic:
                names.update(dynamic[(rel, function)])
            elif (rel, function) not in WRAPPERS:
                unresolved.append(f"{rel}:{function}:{node.lineno}: {ast.unparse(node)}")
        for child in ast.iter_child_nodes(node):
            visit(child, rel, function)

    for path, tree in trees.items():
        visit(tree, str(path.relative_to(ROOT)), "<module>")
    return names, unresolved


def test_every_environment_read_names_its_variable():
    """A read the scanner cannot name must come from a table listed in _dynamic_sources()."""
    _, unresolved = _scan()
    assert unresolved == []


def test_every_variable_the_code_reads_is_registered():
    names, _ = _scan()
    assert sorted(names - set(BY_NAME)) == []


def test_every_registered_variable_is_read():
    names, _ = _scan()
    assert sorted(set(BY_NAME) - names) == []


def test_registry_is_well_formed():
    assert len(BY_NAME) == len(ENV_VARS), "duplicate names"
    for var in ENV_VARS:
        assert NAME_RE.match(var.name), var.name
        assert var.section in SECTIONS, var.name
        assert var.description.endswith((".", ")")), var.name
        if var.secret:
            assert bool(var.example) == var.required, f"{var.name}: only a required secret gets a placeholder"
    assert set(SECTION_NOTES) <= set(SECTIONS)


def test_every_pinned_variable_is_registered():
    """tests/test_env_variables.py pins parsing per variable; each of those is documented."""
    import test_env_variables

    assert sorted({name for name, _, _ in test_env_variables.TABLE} - set(BY_NAME)) == []


# ------------------------------------------------------------------ generated documents


def _generator():
    spec = importlib.util.spec_from_file_location("gen_env_docs", ROOT / "scripts" / "gen_env_docs.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_generated_docs_are_current():
    """Run `make env-docs` (python3 scripts/gen_env_docs.py) after changing the registry."""
    for path, content in _generator().generated_docs().items():
        assert path.read_text(encoding="utf-8") == content, f"{path.relative_to(ROOT)} is stale"


def test_reference_lists_every_variable():
    reference = (ROOT / "docs" / "agents" / "configuration.md").read_text(encoding="utf-8")
    for var in ENV_VARS:
        assert f"| `{var.name}` |" in reference


def _env_example_names():
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    return set(re.findall(r"^#?\s*([A-Z][A-Z0-9_]+)=", text, re.M))


# .env.example is generated too (`python3 scripts/gen_env_docs.py --write-env-example`), but agents
# may not write env files, so the maintainer regenerates it. Until then it still lists this
# variable, which no code reads (ARCH-07).
_STALE_IN_ENV_EXAMPLE = {"ANKERCTL_PRINT_CONTROLS"}


def test_env_example_names_only_registered_variables():
    assert sorted(_env_example_names() - set(BY_NAME) - _STALE_IN_ENV_EXAMPLE) == []


@pytest.mark.xfail(
    strict=True,
    reason="maintainer: run `python3 scripts/gen_env_docs.py --write-env-example`, then delete this "
    "marker and _STALE_IN_ENV_EXAMPLE in the same commit",
)
def test_env_example_is_generated():
    assert (ROOT / ".env.example").read_text(encoding="utf-8") == _generator().render_env_example()


def test_env_example_never_starts_an_open_or_guessable_server():
    """A copied template must not run with a published credential or without one (Codex on #81).

    Required settings are uncommented; the API key placeholder fails ankerctl's validation, so
    the server refuses to start until it is replaced, and no other credential gets a value (a
    published FLASK_SECRET_KEY would let anyone sign session cookies).
    """
    from cli.config import validate_api_key

    lines = _generator().render_env_example().splitlines()
    assigned = dict(line.split("=", 1) for line in lines if line and not line.startswith("#"))
    for var in ENV_VARS:
        if var.required:
            assert var.name in assigned, f"{var.name} is required but commented out"
        if var.secret and var.name in assigned:
            assert var.name == "ANKERCTL_API_KEY", f"{var.name}: a credential with a value"
    ok, _ = validate_api_key(assigned["ANKERCTL_API_KEY"])
    assert not ok, "the API key placeholder must be rejected so the server cannot start with it"


def test_deployment_files_set_only_registered_variables():
    """The Home Assistant add-on and the compose files export only variables ankerctl reads."""
    exported = set(re.findall(r"^\s*export\s+([A-Z][A-Z0-9_]+)=", (ROOT / "hassio-addon" / "run.sh").read_text(), re.M))
    exported.discard("HOME")  # redirects platformdirs to /data, not an ankerctl variable
    for compose in ROOT.glob("docker-compose*.yaml"):
        exported |= set(re.findall(r"^\s+([A-Z][A-Z0-9_]+):\s", compose.read_text(), re.M))
    assert exported, "nothing found: the patterns no longer match the files"
    assert sorted(exported - set(BY_NAME)) == []
