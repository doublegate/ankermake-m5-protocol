"""Typed parsing of environment variables (QUAL-07).

Every variable ankerctl parses from the environment goes through one of these readers:
``env_bool``, ``env_int``, ``env_float``, ``env_choice`` (one of a fixed set) or ``env_path``;
``env_str`` returns a value as it is. An unset variable yields the default silently. An empty,
malformed, non-finite, out-of-range or unknown value yields the default with a warning (logged
once per variable and value) instead of raising, so a typo in ``.env`` cannot crash startup or
turn a request into an HTTP 500. Warnings name the variable and the rejected value; never read
a secret through a reader that can warn (use ``env_str``).

Each reader takes an optional ``env`` mapping (default ``os.environ``) so callers and tests can
pass their own. To add a variable, call the reader for its type where it is used, add a row
to ``tests/test_env_variables.py`` and an entry to ``cli/env_registry.py`` (which generates the
documentation: ``make env-docs``).
"""

import logging
import math
import os
from collections.abc import Callable, Collection, Mapping
from typing import Any

log = logging.getLogger("cli.env")

# The words env_bool() understands, compared case-insensitively after stripping whitespace.
TRUE_WORDS = ("1", "true", "yes", "on")
FALSE_WORDS = ("0", "false", "no", "off", "")
# The older config-default flags (TIMELAPSE_ENABLED, HA_MQTT_ENABLED, ...) accept only these as
# true and read every other value as false.
CONFIG_TRUE_WORDS = ("true", "1", "yes")

# (name, raw value) pairs already reported, so a value re-read on every config
# load does not repeat its warning.
_warned: set[tuple[str, object]] = set()


def _warn_once(name, raw, message, *args):
    key = (name, raw)
    if key in _warned:
        return
    _warned.add(key)
    log.warning(message, *args)


def _warn_unsupported(name, raw, default):
    if default is None:  # the caller falls back to something else (config, another variable)
        _warn_once(name, raw, "Ignoring unsupported %s=%r", name, raw)
    else:
        _warn_once(name, raw, "Ignoring unsupported %s=%r; using default %r", name, raw, default)


def _source(env):
    return os.environ if env is None else env


def env_str(name: str, default: str | None = None, env: Mapping[str, str] | None = None) -> str | None:
    """Return ``env[name]`` unchanged (an empty value too), or ``default`` when unset."""
    return _source(env).get(name, default)


def env_path(name: str, default: str | None = None, env: Mapping[str, str] | None = None) -> str | None:
    """Return ``env[name]`` without surrounding whitespace, or ``default`` when unset or blank."""
    raw = _source(env).get(name)
    if raw is None:
        return default
    text = str(raw).strip()
    return text or default


def env_bool(
    name: str,
    default: bool | None,
    *,
    env: Mapping[str, str] | None = None,
    true_values: Collection[str] = TRUE_WORDS,
    false_values: Collection[str] | None = FALSE_WORDS,
) -> bool | None:
    """Parse a boolean, case-insensitively and ignoring surrounding whitespace.

    A value in ``true_values`` is True and one in ``false_values`` False; anything else yields
    ``default`` with a warning. With ``false_values=None`` every value that is not true is False
    (the older flags), with a warning when it is not one of ``FALSE_WORDS``.
    """
    raw = _source(env).get(name)
    if raw is None:
        return default
    text = str(raw).strip().lower()
    if text in true_values:
        return True
    if false_values is None:
        if text not in FALSE_WORDS:
            _warn_once(
                name, raw, "Reading %s=%r as false; it accepts %s", name, raw, "/".join(v for v in true_values if v)
            )
        return False
    if text in false_values:
        return False
    _warn_unsupported(name, raw, default)
    return default


def _env_number(name, default, parse, kind, min_value, env):
    raw = _source(env).get(name)
    if raw is None:
        return default

    text = str(raw).strip()
    if not text:
        _warn_once(name, raw, "Ignoring empty value for %s; using default %r", name, default)
        return default

    try:
        value = parse(text)
    except (TypeError, ValueError):
        _warn_once(name, raw, "Ignoring invalid %s value for %s: %r; using default %r", kind, name, raw, default)
        return default

    if isinstance(value, float) and not math.isfinite(value):
        _warn_once(name, raw, "Ignoring invalid %s value for %s: %r; using default %r", kind, name, raw, default)
        return default

    if min_value is not None and value < min_value:
        _warn_once(name, raw, "Ignoring %s=%r because it is smaller than %s", name, raw, min_value)
        return default

    return value


def env_int(
    name: str, default: int | None, min_value: int | None = None, env: Mapping[str, str] | None = None
) -> int | None:
    """Return ``int(env[name])``, or ``default`` when unset or unusable."""
    return _env_number(name, default, int, "integer", min_value, env)


def env_float(
    name: str, default: float | None, min_value: float | None = None, env: Mapping[str, str] | None = None
) -> float | None:
    """Return ``float(env[name])``, or ``float(default)`` when unset or unusable."""
    if default is not None:
        default = float(default)
    return _env_number(name, default, float, "float", min_value, env)


def env_choice(
    name: str,
    default: Any,
    choices: Collection[Any],
    *,
    parse: Callable[[str], Any] = str.lower,
    env: Mapping[str, str] | None = None,
) -> Any:
    """Return ``parse(env[name].strip())`` when it is one of ``choices``, else ``default``.

    Unset yields ``default`` silently; an empty, unparseable or unknown value yields it with a
    warning. ``parse`` converts the text before the lookup (lower-casing by default; ``int``
    for numeric choices).
    """
    raw = _source(env).get(name)
    if raw is None:
        return default
    try:
        value = parse(str(raw).strip())
    except (TypeError, ValueError):
        value = None
    if value is not None and value in choices:
        return value
    _warn_unsupported(name, raw, default)
    return default
