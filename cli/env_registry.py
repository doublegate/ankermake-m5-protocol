"""Every environment variable ankerctl reads: the one source of truth for their documentation.

``ENV_VARS`` lists each variable once with its section, default and a one-line description.
``scripts/gen_env_docs.py`` renders it into the environment-variable reference in
``docs/agents/configuration.md``, the README's table of common settings and ``.env.example``;
``tests/test_env_registry.py`` fails when the code reads a variable that is not listed here, when
an entry is no longer read, and when a generated document is out of date.

This module holds data only. Parsing stays in ``cli/env.py`` (and, for ``libflagship/``, which
may not import ``cli/``, in the module that reads the variable).

To add a variable: read it through a ``cli.env`` reader where it is used, add an entry here, add
a row to ``tests/test_env_variables.py``, then run ``python3 scripts/gen_env_docs.py``.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class EnvVar:
    name: str
    section: str
    default: str
    description: str
    # The value written into .env.example (commented out unless ``required``); None: the default.
    example: str | None = None
    # A credential: .env.example never shows a usable value. A required one gets an uncommented
    # placeholder that ankerctl rejects, so a copied template cannot start until it is replaced.
    secret: bool = False
    # Must be set for a sensible deployment (.env.example lists it uncommented).
    required: bool = False
    # Shown in the README's short table of the settings most people touch.
    common: bool = False
    # Left out of .env.example: set by the platform or only meaningful on the command line.
    env_example: bool = True


SERVER = "Server"
SECURITY = "Security and sessions"
PRINTER = "Printer and uploads"
LOGGING = "Logging and development"
DISK = "Disk space"
HISTORY = "Print history"
TIMELAPSE = "Timelapse"
HOME_ASSISTANT = "Home Assistant"
APPRISE = "Apprise notifications"
FILAMENT = "Filament service"
FILAMENT_ADVANCED = "Filament swap wizard (advanced)"
NETWORK = "Network"
MQTT_BROKER = "Printer MQTT broker (local broker, opt-in)"
CONFIG = "Configuration precedence and backups"
PLATFORM = "Platform"

SECTIONS = (
    SERVER,
    SECURITY,
    PRINTER,
    LOGGING,
    DISK,
    HISTORY,
    TIMELAPSE,
    HOME_ASSISTANT,
    APPRISE,
    FILAMENT,
    FILAMENT_ADVANCED,
    NETWORK,
    MQTT_BROKER,
    CONFIG,
    PLATFORM,
)

# A sentence shown under a section's heading.
SECTION_NOTES = {
    DISK: "On a Raspberry Pi the archive, the timelapses, the logs and the databases share the SD "
    "card, and a full card breaks the databases. The quotas are off by default, so an upgrade "
    "deletes nothing; see also `PRINT_HISTORY_MAX_ARCHIVE_MB`, `TIMELAPSE_MAX_STORAGE_MB` and "
    "`ANKERCTL_LOG_MAX_MB`.",
    TIMELAPSE: "Defaults for settings stored in the config file (see *Config file vs environment*), "
    "except `TIMELAPSE_FFMPEG_*`, `TIMELAPSE_ASSEMBLY_TIMEOUT_SEC`, `TIMELAPSE_MAX_STORAGE_MB` and "
    "`TIMELAPSE_KEEP_RAW_FRAMES`.",
    HOME_ASSISTANT: "The `HA_MQTT_*` settings except `HA_MQTT_TOPIC_PREFIX` and `HA_MQTT_CA_CERT` are "
    "defaults for settings stored in the config file.",
    APPRISE: "Each one, when set, overrides the stored Apprise setting.",
    FILAMENT: "Defaults for settings stored in the config file, editable in the Filaments tab "
    "(Filament Service) or through `GET/POST /api/settings/filament-service`.",
    MQTT_BROKER: "Anker's cloud broker is the default and stays unchanged. `ANKERCTL_MQTT_BROKER=local` "
    "connects to a Mosquitto you run instead (documentation/local-mqtt-broker.md); setting it back to "
    "`cloud` (or removing it) and restarting returns to the cloud.",
    FILAMENT_ADVANCED: "Module constants in `web/filament_swap.py`; the local JSON file behind "
    "`GET/POST /api/settings/filament-service/advanced` overrides them too.",
}

ENV_VARS = (
    # --- Server ---
    EnvVar(
        "FLASK_HOST",
        SERVER,
        "127.0.0.1",
        "Address the web server binds to; `0.0.0.0` makes it reachable from the LAN (the Docker image sets `0.0.0.0`).",
        example="0.0.0.0",  # noqa: S104 -- documentation of a bind address, nothing binds here
        required=True,
        common=True,
    ),
    EnvVar("FLASK_PORT", SERVER, "4470", "Web server port.", common=True),
    EnvVar(
        "FLASK_SECRET_KEY",
        SERVER,
        "generated",
        "Session cookie secret. Unset: generated once and kept in `<config dir>/flask_secret.key`, "
        "so sessions survive restarts. Generate one with "
        '`python3 -c "import secrets; print(secrets.token_urlsafe(32))"`. A placeholder here would '
        "be a published signing key, so the template leaves it unset.",
        secret=True,
        common=True,
    ),
    EnvVar(
        "UPLOAD_MAX_MB",
        SERVER,
        "512",
        "Largest accepted upload, in MB (minimum 1).",
        common=True,
    ),
    EnvVar(
        "ANKERCTL_WEB_SERVER",
        SERVER,
        "auto",
        "HTTP server for `webserver run` (same as `--server`): `gunicorn` (production: one process, "
        "a bounded thread pool, graceful SIGTERM), `werkzeug` (Flask's development server) or `auto` "
        "(gunicorn where installed, except on Windows).",
    ),
    EnvVar(
        "ANKERCTL_WEB_THREADS",
        SERVER,
        "32",
        "gunicorn's request threads (same as `--threads`, 8 to 512). Each open websocket or camera "
        "stream holds one; a browser tab holds five.",
    ),
    EnvVar("UPLOAD_MAX_FORM_MEMORY_KB", SERVER, "512", "Largest form field kept in memory, in KB (minimum 1)."),
    EnvVar("UPLOAD_MAX_FORM_PARTS", SERVER, "20", "Most parts accepted in a multipart form (minimum 1)."),
    # --- Security and sessions ---
    EnvVar(
        "ANKERCTL_API_KEY",
        SECURITY,
        "unset",
        "Enables API-key authentication for write operations and sensitive endpoints; takes "
        "precedence over the key stored in the config file. Unset: no authentication. At least 16 "
        "letters, digits, `-` or `_`; generate one with "
        '`python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.',
        # Invalid on purpose (`<`, `>`): ankerctl refuses to start until it is replaced.
        example="<replace-with-a-random-key>",
        secret=True,
        required=True,
        common=True,
    ),
    EnvVar(
        "ANKERCTL_CAMERA_TOKEN",
        SECURITY,
        "generated",
        "Camera-only credential (`?camera_token=`) for clients that authenticate only through a "
        "URL, such as Home Assistant's MJPEG camera. Unset: generated once into "
        "`<config dir>/camera_token.key` (mode 0600).",
        secret=True,
    ),
    EnvVar(
        "ANKERCTL_TRUST_PROXY",
        SECURITY,
        "false",
        "`1`/`true`/`yes`/`on`: trust one reverse-proxy hop (`X-Forwarded-For`/`-Proto`/`-Host`). "
        "Set it only when ankerctl is reachable solely through that proxy; the session cookie "
        "then defaults to Secure.",
    ),
    EnvVar(
        "ANKERCTL_ALLOWED_HOSTS",
        SECURITY,
        "empty",
        "Without an API key only IP addresses and local names (`.local`, `.lan`, `.ts.net`, ...) "
        "are accepted as `Host` (DNS-rebinding protection); comma-separated extra names. Ignored "
        "once an API key is set.",
    ),
    EnvVar(
        "FLASK_SESSION_COOKIE_SECURE",
        SECURITY,
        "false (true behind a trusted proxy)",
        "Mark the session cookie Secure (`1`/`true`/`yes`/`on`).",
        example="false",
    ),
    EnvVar(
        "SESSION_COOKIE_SECURE",
        SECURITY,
        "false",
        "Older name of `FLASK_SESSION_COOKIE_SECURE`, read when that one is unset.",
    ),
    EnvVar(
        "FLASK_PERMANENT_SESSION_LIFETIME",
        SECURITY,
        "31536000 (365 days)",
        "How long a browser stays signed in after `?apikey=`, in seconds (minimum 1).",
        example="31536000",
        common=True,
    ),
    EnvVar(
        "ANKERCTL_MQTT_CA_CERT",
        SECURITY,
        "unset",
        "CA certificate for verifying a local MQTT broker's TLS certificate (same as `--mqtt-ca-cert`).",
    ),
    # --- Printer and uploads ---
    EnvVar(
        "PRINTER_INDEX",
        PRINTER,
        "0",
        "Which configured printer is active. When set, it also locks the web UI's printer "
        "selector (`POST /api/printers/active` answers 403).",
        common=True,
    ),
    EnvVar(
        "UPLOAD_RATE_MBPS",
        PRINTER,
        "10",
        "Transfer rate to the printer in Mbit/s: one of 5, 10, 25, 50, 100. Overrides the per-printer setting.",
        common=True,
    ),
    # --- Logging and development ---
    EnvVar(
        "ANKERCTL_LOG_DIR",
        LOGGING,
        "/logs if that directory exists, else unset",
        "Directory for the log files (`ankerctl.log`, `mqtt.log`, `web.log`, ...). Set but empty: no file logging.",
        example="/logs",
        common=True,
    ),
    EnvVar(
        "ANKERCTL_LOG_MAX_MB",
        LOGGING,
        "10",
        "Each log file in `ANKERCTL_LOG_DIR` is renamed to `<name>.1` at this size, in MB; `0`: "
        "never rotate (then use the logrotate file in `packaging/linux/`).",
    ),
    EnvVar(
        "ANKERCTL_LOG_BACKUPS",
        LOGGING,
        "4",
        "Rotated files kept per log file (`<name>.1` ... `<name>.N`), minimum 1.",
    ),
    EnvVar(
        "ANKERCTL_DEV_MODE",
        LOGGING,
        "false",
        "`1`/`true`/`yes`/`on` enables the Debug tab and `/api/debug/*` (development only).",
        common=True,
    ),
    EnvVar(
        "ANKERCTL_CONSOLE_BUFFER_LINES",
        LOGGING,
        "2000",
        "Lines kept for the web console (`GET /api/console/logs`), minimum 100.",
    ),
    EnvVar(
        "ANKERCTL_PRINTER_ALERT_BUFFER_SIZE",
        LOGGING,
        "100",
        "Printer alerts kept in memory (`GET /api/printer/alerts`), minimum 10.",
    ),
    # --- Disk space ---
    EnvVar(
        "ANKERCTL_MIN_FREE_MB",
        DISK,
        "64",
        "Free space to keep, in MB: below it an upload is not archived, and timelapse frames, "
        "timelapse videos and saved snapshots are not written (logged once). `0`: no floor.",
    ),
    # --- Print history ---
    EnvVar("PRINT_HISTORY_RETENTION_DAYS", HISTORY, "90", "Days a history entry is kept.", common=True),
    EnvVar("PRINT_HISTORY_MAX_ENTRIES", HISTORY, "500", "Most history entries kept.", common=True),
    EnvVar(
        "PRINT_HISTORY_MAX_ARCHIVE_MB",
        HISTORY,
        "0 (no quota)",
        "Most MB of uploaded G-code kept for reprinting (`gcode_archive/`). Over it, the oldest "
        "prints lose their stored G-code (their history entries stay); a running print's file is "
        "never removed. Checked when a print starts and on every upload: an upload that does not "
        "fit even after pruning is refused (507) unless it is printed right away (then it is not "
        "archived).",
        example="0",
        common=True,
    ),
    # --- Timelapse (defaults for settings stored in the config file) ---
    EnvVar(
        "TIMELAPSE_ENABLED",
        TIMELAPSE,
        "false",
        "Automatic timelapse capture (needs `ffmpeg`).",
        common=True,
    ),
    EnvVar("TIMELAPSE_INTERVAL_SEC", TIMELAPSE, "30", "Seconds between snapshots."),
    EnvVar("TIMELAPSE_MAX_VIDEOS", TIMELAPSE, "10", "Videos kept; the oldest are pruned first."),
    EnvVar("TIMELAPSE_SAVE_PERSISTENT", TIMELAPSE, "true", "Keep assembled videos."),
    EnvVar(
        "TIMELAPSE_CAPTURES_DIR",
        TIMELAPSE,
        "<config dir>/captures",
        "Directory for timelapse frames and videos (mount `/captures` in Docker).",
        example="/captures",
    ),
    EnvVar(
        "TIMELAPSE_LIGHT",
        TIMELAPSE,
        "unset (light left alone)",
        "`snapshot`: light on for each frame (1.5 s before, 1 s after); `session`: on from capture start to finish.",
        example="snapshot",
    ),
    EnvVar(
        "TIMELAPSE_CAMERA_SOURCE",
        TIMELAPSE,
        "follow",
        "Camera for the timelapse: `follow` (the Home tab's choice), `printer` or `external`.",
    ),
    EnvVar(
        "TIMELAPSE_FFMPEG_PRESET",
        TIMELAPSE,
        "veryfast",
        "x264 preset for assembling the video (`ultrafast` ... `veryslow`).",
    ),
    EnvVar("TIMELAPSE_FFMPEG_THREADS", TIMELAPSE, "2", "Encoder threads; `0` lets x264 use every core."),
    EnvVar(
        "TIMELAPSE_MAX_STORAGE_MB",
        TIMELAPSE,
        "0 (no quota)",
        "Most MB of finished timelapse media kept per printer (videos, their frames, saved "
        "snapshots). Over it the oldest go first; the newest video with its frames, the newest "
        "snapshot collection and a capture in progress are never removed.",
        example="0",
        common=True,
    ),
    EnvVar(
        "TIMELAPSE_KEEP_RAW_FRAMES",
        TIMELAPSE,
        "true",
        "Keep a print's JPG frames (Snapshots tab) after its video is assembled; `false` deletes "
        "them once the video exists. Frames of a print without a video are always kept.",
    ),
    EnvVar(
        "TIMELAPSE_ASSEMBLY_TIMEOUT_SEC",
        TIMELAPSE,
        "600",
        "Give up assembling a video after this many seconds (at least 60 is used).",
    ),
    # --- Home Assistant ---
    EnvVar("HA_MQTT_ENABLED", HOME_ASSISTANT, "false", "Home Assistant MQTT Discovery."),
    EnvVar("HA_MQTT_HOST", HOME_ASSISTANT, "localhost", "MQTT broker host."),
    EnvVar("HA_MQTT_PORT", HOME_ASSISTANT, "1883", "MQTT broker port."),
    EnvVar("HA_MQTT_USER", HOME_ASSISTANT, "empty", "MQTT broker user name.", example=""),
    EnvVar(
        "HA_MQTT_PASSWORD",
        HOME_ASSISTANT,
        "empty",
        "MQTT broker password; a broker that requires authentication refuses an empty one (rc=5).",
        secret=True,
    ),
    EnvVar("HA_MQTT_DISCOVERY_PREFIX", HOME_ASSISTANT, "homeassistant", "Home Assistant discovery prefix."),
    EnvVar("HA_MQTT_TOPIC_PREFIX", HOME_ASSISTANT, "ankerctl", "Prefix of the state and command topics."),
    EnvVar(
        "HA_MQTT_TLS",
        HOME_ASSISTANT,
        "false",
        "TLS to the broker. Set, it also overrides the stored "
        "setting (`1`/`true`/`yes`/`on` or `0`/`false`/`no`/`off`).",
    ),
    EnvVar(
        "HA_MQTT_CA_CERT",
        HOME_ASSISTANT,
        "empty (system CAs)",
        "CA certificate for the broker's TLS certificate.",
        example="",
    ),
    EnvVar(
        "HA_BASE_URL",
        HOME_ASSISTANT,
        "empty",
        "Home Assistant base URL for registering the MJPEG camera "
        "(e.g. `http://homeassistant.local:8123`); preferred over the config file.",
        example="http://homeassistant.local:8123",
    ),
    EnvVar(
        "HA_TOKEN",
        HOME_ASSISTANT,
        "empty",
        "Home Assistant long-lived access token for the camera registration; preferred over the config file.",
        secret=True,
    ),
    # --- Apprise (each one overrides the stored setting when set) ---
    EnvVar("APPRISE_ENABLED", APPRISE, "false", "Apprise notifications (needs an Apprise API server)."),
    EnvVar("APPRISE_SERVER_URL", APPRISE, "empty", "Apprise API server URL.", example="http://apprise:8000"),
    EnvVar("APPRISE_KEY", APPRISE, "empty", "Apprise configuration key.", example="ankerctl"),
    EnvVar("APPRISE_TAG", APPRISE, "empty", "Only notify services with this tag.", example=""),
    EnvVar("APPRISE_EVENT_PRINT_STARTED", APPRISE, "true", "Notify when a print starts."),
    EnvVar("APPRISE_EVENT_PRINT_FINISHED", APPRISE, "true", "Notify when a print finishes."),
    EnvVar("APPRISE_EVENT_PRINT_FAILED", APPRISE, "true", "Notify when a print fails or is cancelled."),
    EnvVar("APPRISE_EVENT_GCODE_UPLOADED", APPRISE, "true", "Notify when an upload completes."),
    EnvVar("APPRISE_EVENT_PRINT_PROGRESS", APPRISE, "true", "Send progress notifications."),
    EnvVar("APPRISE_PROGRESS_INTERVAL", APPRISE, "25", "Progress notification step, in percent."),
    EnvVar("APPRISE_PROGRESS_INCLUDE_IMAGE", APPRISE, "false", "Attach a snapshot to progress notifications."),
    EnvVar(
        "APPRISE_PROGRESS_MAX",
        APPRISE,
        "0 (detect)",
        "Scale of the printer's progress value; `0` detects it.",
        example="0",
    ),
    EnvVar(
        "APPRISE_SNAPSHOT_QUALITY",
        APPRISE,
        "hd",
        "Snapshot size: `hd` (1280x720) or `fhd` (1920x1080); any other value uses `hd`.",
    ),
    EnvVar(
        "APPRISE_SNAPSHOT_FALLBACK",
        APPRISE,
        "true",
        "Attach the G-code preview image when no live snapshot is available.",
    ),
    EnvVar("APPRISE_SNAPSHOT_LIGHT", APPRISE, "false", "Switch the printer light on for the snapshot."),
    # --- Filament service (defaults for settings stored in the config file) ---
    EnvVar(
        "FILAMENT_ALLOW_LEGACY_SWAP",
        FILAMENT,
        "false",
        'Default of the "guided automatic swap" toggle.',
    ),
    EnvVar("FILAMENT_MANUAL_SWAP_PREHEAT_TEMP_C", FILAMENT, "180", "Manual-swap preheat temperature, in deg C."),
    EnvVar("FILAMENT_QUICK_MOVE_LENGTH_MM", FILAMENT, "40", "Quick extrude/retract length, in mm."),
    EnvVar("FILAMENT_SWAP_PRIME_LENGTH_MM", FILAMENT, "10", "Prime length before unloading, in mm."),
    EnvVar("FILAMENT_SWAP_UNLOAD_LENGTH_MM", FILAMENT, "40", "Unload length, in mm."),
    EnvVar("FILAMENT_SWAP_LOAD_LENGTH_MM", FILAMENT, "120", "Load length, in mm."),
    EnvVar(
        "FILAMENT_SWAP_HOME_PAUSE_S",
        FILAMENT,
        "70",
        "Pause after Home All before the Z lift and park move, in seconds.",
    ),
    EnvVar(
        "FILAMENT_SWAP_HOME_SETTLE_S",
        FILAMENT,
        "70",
        "Older name of `FILAMENT_SWAP_HOME_PAUSE_S`, read when that one is unset.",
    ),
    # --- Filament swap wizard, advanced (module constants in web/filament_swap.py) ---
    EnvVar(
        "FILAMENT_SWAP_HOME_READY_TEMP_C",
        FILAMENT_ADVANCED,
        "180",
        'Lowest nozzle temperature counted as "ready" before the homing move, in deg C.',
    ),
    EnvVar("FILAMENT_SWAP_COOLDOWN_DELAY_S", FILAMENT_ADVANCED, "0.75", "Delay before cooling down after a swap."),
    EnvVar("FILAMENT_SWAP_MOTION_SETTLE_S", FILAMENT_ADVANCED, "1.0", "Settle time after a motion command."),
    EnvVar("FILAMENT_SWAP_PARK_MIN_TRAVEL_MM", FILAMENT_ADVANCED, "250.0", "Shortest XY travel counted as parking."),
    EnvVar(
        "FILAMENT_SERVICE_TARGET_ACK_TIMEOUT_S",
        FILAMENT_ADVANCED,
        "3.0",
        "Wait for the printer to acknowledge a target temperature, in seconds.",
    ),
    EnvVar(
        "FILAMENT_SERVICE_TEMP_MAX_AGE_S",
        FILAMENT_ADVANCED,
        "15.0",
        "Oldest temperature reading used before polling again, in seconds.",
    ),
    # --- Network ---
    EnvVar(
        "PPPP_LOCAL_PORT_RANGE",
        NETWORK,
        "unset (OS-assigned ports)",
        "`LOW-HIGH` (1024-65535, must not contain 32108): bind each LAN PPPP socket to the first "
        "free port in it, so a firewall can allow just that range.",
        example="32109-32140",
    ),
    # --- Printer MQTT broker (local broker, opt-in) ---
    EnvVar(
        "ANKERCTL_MQTT_BROKER",
        MQTT_BROKER,
        "cloud",
        "Which MQTT broker ankerctl uses for the printer: `cloud` (Anker's, by the account's region) "
        "or `local` (the broker set below). An unknown value means `cloud`.",
    ),
    EnvVar(
        "ANKERCTL_MQTT_LOCAL_HOST",
        MQTT_BROKER,
        "127.0.0.1",
        "Local broker host. Only loopback addresses are accepted unless "
        "`ANKERCTL_MQTT_LOCAL_ALLOW_REMOTE=true`; it must be a name in the broker's certificate.",
    ),
    EnvVar("ANKERCTL_MQTT_LOCAL_PORT", MQTT_BROKER, "8789", "Local broker TLS port."),
    EnvVar(
        "ANKERCTL_MQTT_LOCAL_ALLOW_REMOTE",
        MQTT_BROKER,
        "false",
        "Allow `ANKERCTL_MQTT_LOCAL_HOST` to name another machine (it receives ankerctl's broker password).",
    ),
    EnvVar(
        "ANKERCTL_MQTT_LOCAL_CA_CERT",
        MQTT_BROKER,
        "unset (then `--mqtt-ca-cert`/`ANKERCTL_MQTT_CA_CERT`)",
        "CA certificate the local broker's certificate is verified against, host name included; "
        "required for `local`. The bundled Anker certificate is never used for it, and `-k` does not apply.",
        example="/etc/ankerctl/mqtt-ca.pem",
    ),
    EnvVar(
        "ANKERCTL_MQTT_LOCAL_USERNAME",
        MQTT_BROKER,
        "ankerctl",
        "ankerctl's account on the local broker (not the Anker account).",
    ),
    EnvVar(
        "ANKERCTL_MQTT_LOCAL_PASSWORD_FILE",
        MQTT_BROKER,
        "unset",
        "File holding that account's password (one line, mode 0600); required for `local`.",
        example="/etc/ankerctl/mqtt-password",
    ),
    # --- Configuration precedence and backups ---
    EnvVar(
        "ANKERCTL_ENV_OVERRIDES_CONFIG",
        CONFIG,
        "false",
        "`1`/`true`/`yes`/`on`: a set `TIMELAPSE_*`, `HA_MQTT_*` or `FILAMENT_*` variable wins over the "
        "value stored in `default.json`. Default: the config file wins (changes in v2.0.0).",
    ),
    EnvVar(
        "ANKERCTL_BACKUP_PASSPHRASE",
        CONFIG,
        "unset (prompt)",
        "Passphrase for `config export --encrypt` and `config import` instead of the hidden prompt.",
        secret=True,
        env_example=False,
    ),
    # --- Platform ---
    EnvVar(
        "LOCALAPPDATA",
        PLATFORM,
        "set by Windows",
        "Windows only: where ffmpeg is looked for (WinGet packages) when it is not on `PATH`.",
        env_example=False,
    ),
)

BY_NAME = {var.name: var for var in ENV_VARS}
