"""Every parsed environment variable, its default and the values it accepts (QUAL-07).

One table row per variable and reader: unset, the accepted spellings, and the values that must
fall back to the default. T-06.3-02 moved these readers onto ``cli.env``; the table was
recorded from the code before that move and pins that nothing changed. Add a row when a new
variable is parsed.
"""

import os
from datetime import timedelta

import flask
import pytest

import cli.env
import cli.logfmt
import cli.model
import cli.util
import web
import web.runtime
import web.timelapse_settings
from web.lib import storage
from web.service import timelapse
from web.service.homeassistant import HomeAssistantService

UNSET = object()
_MB = 1024 * 1024


@pytest.fixture(autouse=True)
def _reset_warned():
    cli.env._warned.clear()
    yield
    cli.env._warned.clear()


def _flask_config(configure, key):
    def read():
        app = flask.Flask("t")
        configure(app, os.environ)
        return app.config[key]

    return read


def _assembly(index):
    return lambda: timelapse._assembly_settings()[index]


def _config_env(kind, name):
    return lambda: cli.model._config_env_value(kind, [name])[1]


# Every boolean variable accepts the same words (OPS-20): 1/true/yes/on and 0/false/no/off.
_LEGACY_TRUE = [("true", True), ("TRUE", True), ("1", True), ("yes", True), ("Yes", True), ("on", True), (" ON ", True)]
_LEGACY_FALSE = [("false", False), ("0", False), ("no", False), ("", False), ("off", False), ("maybe", False)]

# (variable, reader, [(raw value or UNSET, expected)])
TABLE = [
    # --- cli/model.py config defaults (1/true/yes/on, everything else false) ---
    (
        "TIMELAPSE_ENABLED",
        lambda: cli.model.default_timelapse_config()["enabled"],
        [(UNSET, False), *_LEGACY_TRUE, *_LEGACY_FALSE],
    ),
    (
        "TIMELAPSE_SAVE_PERSISTENT",
        lambda: cli.model.default_timelapse_config()["save_persistent"],
        [(UNSET, True), *_LEGACY_TRUE, *_LEGACY_FALSE],
    ),
    (
        "HA_MQTT_ENABLED",
        lambda: cli.model.default_home_assistant_config()["enabled"],
        [(UNSET, False), *_LEGACY_TRUE, *_LEGACY_FALSE],
    ),
    (
        "HA_MQTT_TLS",
        lambda: cli.model.default_home_assistant_config()["mqtt_tls"],
        [(UNSET, False), *_LEGACY_TRUE, *_LEGACY_FALSE],
    ),
    (
        "FILAMENT_ALLOW_LEGACY_SWAP",
        lambda: cli.model.default_filament_service_config()["allow_legacy_swap"],
        [(UNSET, False), *_LEGACY_TRUE, *_LEGACY_FALSE],
    ),
    (
        "ANKERCTL_ENV_OVERRIDES_CONFIG",
        cli.model.env_overrides_config,
        [(UNSET, False), *_LEGACY_TRUE, (" yes ", True), *_LEGACY_FALSE],
    ),
    # A config-backed variable read for env-over-config precedence: blank counts as unset.
    (
        "TIMELAPSE_ENABLED",
        _config_env("bool", "TIMELAPSE_ENABLED"),
        [(UNSET, None), ("", None), ("  ", None), *_LEGACY_TRUE, ("false", False), ("off", False), ("x", False)],
    ),
    (
        "HA_MQTT_PORT",
        _config_env("int", "HA_MQTT_PORT"),
        [(UNSET, None), ("", None), ("1884", 1884), ("abc", None)],
    ),
    (
        "FILAMENT_SWAP_PRIME_LENGTH_MM",
        _config_env("float", "FILAMENT_SWAP_PRIME_LENGTH_MM"),
        [(UNSET, None), ("12.5", 12.5), ("nan", None)],
    ),
    (
        "TIMELAPSE_INTERVAL_SEC",
        lambda: cli.model.default_timelapse_config()["interval"],
        [(UNSET, 30), ("45", 45), (" 45 ", 45), ("", 30), ("abc", 30), ("4.5", 30)],
    ),
    ("TIMELAPSE_MAX_VIDEOS", lambda: cli.model.default_timelapse_config()["max_videos"], [(UNSET, 10), ("3", 3)]),
    ("HA_MQTT_PORT", lambda: cli.model.default_home_assistant_config()["mqtt_port"], [(UNSET, 1883), ("x", 1883)]),
    (
        "FILAMENT_MANUAL_SWAP_PREHEAT_TEMP_C",
        lambda: cli.model.default_filament_service_config()["manual_swap_preheat_temp_c"],
        [(UNSET, 180), ("200", 200), ("", 180)],
    ),
    (
        "FILAMENT_QUICK_MOVE_LENGTH_MM",
        lambda: cli.model.default_filament_service_config()["quick_move_length_mm"],
        [(UNSET, 40.0), ("12.5", 12.5), ("inf", 40.0)],
    ),
    # --- web/runtime.py: ANKERCTL_DEV_MODE, the same words as every other flag (OPS-20) ---
    (
        "ANKERCTL_DEV_MODE",
        web.runtime.dev_mode_enabled,
        [
            (UNSET, False),
            *[(v, True) for v in ("true", "TRUE", "1", "yes", "on")],
            *[(v, False) for v in ("false", "0", "no", "off", "", "maybe")],
        ],
    ),
    # --- web/__init__.py: request limits, proxy, cookies, session lifetime ---
    (
        "UPLOAD_MAX_MB",
        _flask_config(web._configure_request_limits, "MAX_CONTENT_LENGTH"),
        [(UNSET, 512 * 1024 * 1024), ("100", 100 * 1024 * 1024), ("0", 512 * 1024 * 1024), ("x", 512 * 1024 * 1024)],
    ),
    (
        "UPLOAD_MAX_FORM_MEMORY_KB",
        _flask_config(web._configure_request_limits, "MAX_FORM_MEMORY_SIZE"),
        [(UNSET, 512 * 1024), ("64", 64 * 1024), ("-1", 512 * 1024)],
    ),
    (
        "UPLOAD_MAX_FORM_PARTS",
        _flask_config(web._configure_request_limits, "MAX_FORM_PARTS"),
        [(UNSET, 20), ("5", 5), ("0", 20)],
    ),
    (
        "ANKERCTL_TRUST_PROXY",
        _flask_config(web._configure_proxy_and_cookies, "TRUST_PROXY"),
        [
            (UNSET, False),
            *[(v, True) for v in ("1", "true", "TRUE", "yes", "on", " on ")],
            *[(v, False) for v in ("0", "false", "no", "off", "", "maybe")],
        ],
    ),
    (
        "FLASK_SESSION_COOKIE_SECURE",
        _flask_config(web._configure_proxy_and_cookies, "SESSION_COOKIE_SECURE"),
        [(UNSET, False), ("on", True), ("1", True), ("off", False), ("maybe", False)],
    ),
    (
        "SESSION_COOKIE_SECURE",
        _flask_config(web._configure_proxy_and_cookies, "SESSION_COOKIE_SECURE"),
        [(UNSET, False), ("yes", True), ("no", False), ("maybe", False)],
    ),
    (
        "FLASK_PERMANENT_SESSION_LIFETIME",
        _flask_config(web._configure_session_lifetime, "PERMANENT_SESSION_LIFETIME"),
        [
            (UNSET, timedelta(days=365)),
            ("3600", timedelta(seconds=3600)),
            (" 60 ", timedelta(seconds=60)),
            ("", timedelta(days=365)),
            ("0", timedelta(days=365)),
            ("-5", timedelta(days=365)),
            ("1.5", timedelta(days=365)),
        ],
    ),
    # --- web/service/homeassistant.py: HA_MQTT_TLS overrides the stored setting ---
    (
        "HA_MQTT_TLS",
        lambda: HomeAssistantService._tls_settings({"mqtt_tls": "config"})[0],
        [
            (UNSET, False),  # the stored "config" string is not a true word
            *[(v, True) for v in ("1", "true", "Yes", "on", " ON ")],
            *[(v, False) for v in ("0", "false", "no", "off", "", "maybe")],
        ],
    ),
    # --- web/service/timelapse.py: assembly settings ---
    (
        "TIMELAPSE_FFMPEG_PRESET",
        _assembly(0),
        [(UNSET, "veryfast"), ("slow", "slow"), (" Medium ", "medium"), ("", "veryfast"), ("turbo", "veryfast")],
    ),
    ("TIMELAPSE_FFMPEG_THREADS", _assembly(1), [(UNSET, 2), ("0", 0), ("4", 4), ("-1", 2), ("x", 2)]),
    ("TIMELAPSE_ASSEMBLY_TIMEOUT_SEC", _assembly(2), [(UNSET, 600), ("120", 120), ("30", 60), ("0", 600)]),
    # --- cli/util.py: upload rate (one of the fixed choices) ---
    (
        "UPLOAD_RATE_MBPS",
        lambda: cli.util.resolve_upload_rate_mbps_with_source(None),
        [
            (UNSET, (cli.model.DEFAULT_UPLOAD_RATE_MBPS, "default")),
            ("25", (25, "env")),
            (" 50 ", (50, "env")),
            ("7", (cli.model.DEFAULT_UPLOAD_RATE_MBPS, "default")),
            ("fast", (cli.model.DEFAULT_UPLOAD_RATE_MBPS, "default")),
            ("", (cli.model.DEFAULT_UPLOAD_RATE_MBPS, "default")),
        ],
    ),
    # --- disk-space limits (T-07.2-01): web/lib/storage.py, cli/logfmt.py, timelapse ---
    (
        "ANKERCTL_MIN_FREE_MB",
        storage.min_free_bytes,
        [(UNSET, 64 * _MB), ("0", 0), ("512", 512 * _MB), ("-1", 64 * _MB), ("", 64 * _MB), ("x", 64 * _MB)],
    ),
    (
        "PRINT_HISTORY_MAX_ARCHIVE_MB",
        storage.archive_quota_bytes,
        [(UNSET, 0), ("0", 0), ("2048", 2048 * _MB), ("-5", 0), ("x", 0)],
    ),
    (
        "TIMELAPSE_MAX_STORAGE_MB",
        storage.timelapse_quota_bytes,
        [(UNSET, 0), ("4096", 4096 * _MB), ("1.5", 0)],
    ),
    (
        "TIMELAPSE_KEEP_RAW_FRAMES",
        timelapse._keep_raw_frames,
        [(UNSET, True), ("false", False), ("0", False), ("off", False), ("on", True), ("maybe", True)],
    ),
    (
        "ANKERCTL_LOG_MAX_MB",
        lambda: cli.logfmt.log_rotation()[0],
        [(UNSET, 10 * _MB), ("0", 0), ("50", 50 * _MB), ("-1", 10 * _MB), ("x", 10 * _MB)],
    ),
    (
        "ANKERCTL_LOG_BACKUPS",
        lambda: cli.logfmt.log_rotation()[1],
        [(UNSET, 4), ("1", 1), ("9", 9), ("0", 4), ("x", 4)],
    ),
    # --- web/timelapse_settings.py: an administrator-set captures root ---
    (
        "TIMELAPSE_CAPTURES_DIR",
        lambda: os.path.realpath("/srv/tl") in web.timelapse_settings.allowed_output_roots(),
        [(UNSET, False), ("/srv/tl", True), ("  /srv/tl  ", True), ("", False), ("   ", False)],
    ),
]


def _cases():
    for name, reader, cases in TABLE:
        for raw, expected in cases:
            label = "unset" if raw is UNSET else repr(raw)
            yield pytest.param(name, reader, raw, expected, id=f"{name}={label}")


@pytest.mark.parametrize("name, reader, raw, expected", list(_cases()))
def test_environment_variable(monkeypatch, name, reader, raw, expected):
    if raw is UNSET:
        monkeypatch.delenv(name, raising=False)
    else:
        monkeypatch.setenv(name, raw)
    assert reader() == expected


def test_unrecognised_values_warn_once_naming_the_variable(monkeypatch, caplog):
    monkeypatch.setenv("ANKERCTL_TRUST_PROXY", "maybe")
    monkeypatch.setenv("ANKERCTL_DEV_MODE", "maybe")
    monkeypatch.setenv("TIMELAPSE_FFMPEG_PRESET", "turbo")
    with caplog.at_level("WARNING", logger="cli.env"):
        for _ in range(2):
            _flask_config(web._configure_proxy_and_cookies, "TRUST_PROXY")()
            web.runtime.dev_mode_enabled()
            timelapse._assembly_settings()
    messages = [r.getMessage() for r in caplog.records]
    assert messages == [
        "Ignoring unsupported ANKERCTL_TRUST_PROXY='maybe'; using default False",
        "Reading ANKERCTL_DEV_MODE='maybe' as false; it accepts 1/true/yes/on",
        "Ignoring unsupported TIMELAPSE_FFMPEG_PRESET='turbo'; using default 'veryfast'",
    ]


def test_parsing_stays_in_cli_env():
    """No hand-rolled bool/number parsing of the environment outside cli/env.py.

    libflagship/ may not import cli/ (one-way dependencies), so the Apprise client keeps its own
    parsers and the PPPP port range its own format; both are outside this check.
    """
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    pattern = re.compile(
        r"(?:os\.getenv|environ\.get|env\.get)\([^)]*\)[^\n]*\.(?:lower|strip)\(\)"
        r"|(?:int|float)\(\s*(?:os\.getenv|os\.environ|environ\.get|env\.get)"
    )
    offenders = []
    for entry in ("ankerctl.py", "cli", "web"):
        path = root / entry
        for file in [path] if path.is_file() else sorted(path.rglob("*.py")):
            if file.name == "env.py" and file.parent.name == "cli":
                continue
            for number, line in enumerate(file.read_text(encoding="utf-8").splitlines(), 1):
                if pattern.search(line):
                    offenders.append(f"{file.relative_to(root)}:{number}: {line.strip()}")
    assert offenders == []
