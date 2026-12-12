# Configuration and Docker reference

Config storage, environment variables and Docker deployment detail moved verbatim from AGENTS.md. The always-needed summary stays in `AGENTS.md`.

## Configuration

### Storage Location

- **Linux/macOS:** `~/.config/ankerctl/default.json`
- **Container:** `/home/ankerctl/.config/ankerctl/` (mounted volume)

### Sensitive Data

- `login.json` and configuration files contain sensitive tokens
- The `config show` command redacts sensitive values (user_id, auth_token)
- `config export --output FILE [--encrypt]` writes one archive (`default.json`, `history.db`,
  `filament.db`) with mode 0600; it refuses to overwrite a file. Databases are taken with the
  SQLite online backup API. The passphrase comes from a hidden prompt or
  `ANKERCTL_BACKUP_PASSPHRASE`, never from the command line. Archive format: `cli/backup.py`.
  Which fields are cloud-issued: `docs/agents/cloud-issued-credentials.md`.
- Restore is all or nothing: every database must be non-empty, pass `PRAGMA quick_check` and
  hold its table (`print_history`, `filaments`); the config must be a well-formed `Config`
  (account `None` or region us/eu, every printer a `Printer` with a 16/24/32-byte MQTT key).
  Databases are staged, the replaced state is saved, then switched; on failure the switched
  databases are put back (each one attempted; the error lists any that could not be) and the
  error names the `backups/` archive. A live database SQLite cannot read, a missing one, or a
  symlink (never followed) is replaced as a file: written and fsynced beside it as 0600, renamed
  over it, and only then are stale `-wal`/`-shm`/`-journal` files removed.
- `config import --input FILE [--yes]` restores such an archive without any cloud call. It
  validates the manifest checksums, the config and each database (`PRAGMA quick_check`) before
  touching anything, asks before replacing an existing config, and saves the replaced state to
  `backups/pre-import-<time>.zip` (0600, directory 0700). Databases are written back through the
  SQLite backup API, so a running web server's open connections see the restored data; a
  database the archive does not contain is left as it is.
- Hostile archives: only the exporter's scrypt range is accepted (N 2^14..2^16, r <= 8, p = 1,
  at most 64 MiB), checked before any key derivation; at most 64 MB packed and 64 MB unpacked
  in total; only the four known member names, each once. The web endpoints run one export or
  restore at a time and answer 429 while one is running.
- `config manual` builds the config from values the user holds, with no cloud call
  (`cli.config.build_manual_config`). Formats: SN 8-32 letters/digits; MQTT key 32/48/64 hex
  digits (an AES key); DUID `PREFIX-123456-CHECK` (up to 7, exactly 6, up to 5); PPPP key 8-128
  characters without spaces; IP an IPv4 unicast address (optional); user ID letters, digits,
  `-`, `_` (optional); region `us`/`eu`; model M5/M5C. `auth_token` stays empty, which marks a
  config without a cloud account. Errors name the field, never the value.

### Environment Variables

```bash
# --- Server ---
PRINTER_INDEX          # Select/lock active printer (default: 0). When set, also locks the
                       # web UI printer selector (POST /api/printers/active returns 403)
FLASK_HOST             # Web server host (default: 127.0.0.1)
FLASK_PORT             # Web server port (default: 4470)
FLASK_SECRET_KEY       # Session cookie secret (auto-generated if unset; set for persistence).
                       # If unset, a random key is generated once and persisted to
                       # <config_root>/flask_secret.key so it survives restarts.
UPLOAD_MAX_MB                # Max file upload size in MB (default: 512)
UPLOAD_MAX_FORM_MEMORY_KB    # Max in-memory form size in KB (default: 512)
UPLOAD_MAX_FORM_PARTS        # Max multipart form parts (default: 20)

# --- Security ---
ANKERCTL_API_KEY       # API key for write-operation auth (unset = no auth)
                       # Takes precedence over key stored in config file
ANKERCTL_MQTT_CA_CERT  # CA cert path for local MQTT broker TLS verification (same as --mqtt-ca-cert)
ANKERCTL_CAMERA_TOKEN  # Camera-only credential (?camera_token=) for clients that can only authenticate
                       # through a URL, such as Home Assistant's MJPEG camera. Opens the camera
                       # stream, frame, unsaved snapshot and /video, nothing else. Default: generated
                       # once into <config dir>/camera_token.key (mode 0600)
ANKERCTL_TRUST_PROXY=0 # 1/true: trust one reverse-proxy hop (X-Forwarded-For/Proto/Host). Set it only
                       # when ankerctl is reachable solely through that proxy; the session cookie
                       # then defaults to Secure and the wrong-key lockout sees each client
ANKERCTL_ALLOWED_HOSTS= # Without an API key, only IP addresses and local names (.local, .lan, .ts.net, ...)
                        # are accepted as Host (DNS rebinding protection); comma-separated extra names.
                        # Ignored once an API key is set

# --- Feature Flags ---
ANKERCTL_ENV_OVERRIDES_CONFIG=0  # 1/true/yes: a set TIMELAPSE_*, HA_MQTT_* or FILAMENT_* (config-backed)
                                 # variable wins over the value stored in default.json. Default 0
                                 # keeps the config file winning (changes in v2.0.0); see below.
ANKERCTL_DEV_MODE=true   # Enable Debug tab and /api/debug/* endpoints (dev only)
ANKERCTL_LOG_DIR         # Directory for log files; enables file logging when set
                         # Default in CLI: /logs if /logs exists, else None
                         # Default in debug API: /logs
ANKERCTL_CONSOLE_BUFFER_LINES        # In-memory console log ring buffer size, GET /api/console/logs (default: 2000)
ANKERCTL_PRINTER_ALERT_BUFFER_SIZE   # In-memory printer alert ring buffer size, GET /api/printer/alerts (default: 100)

# --- Upload Rate ---
UPLOAD_RATE_MBPS       # Upload speed to printer in Mbit/s (choices: 5, 10, 25, 50, 100)
                       # Default: 10. Overrides the per-printer config file value.

# --- PPPP local ports ---
PPPP_LOCAL_PORT_RANGE  # Optional "LOW-HIGH" (e.g. 32109-32140): bind each LAN PPPP
                       # session/probe/discovery socket to the first free port in it.
                       # 1024-65535, must not contain 32108; unset = OS-assigned port.

# --- Apprise Notification Settings (all optional) ---
APPRISE_ENABLED=true                 # Enable/disable Apprise notifications
APPRISE_SERVER_URL=http://host:8000  # Apprise API server URL
APPRISE_KEY=ankerctl                 # Apprise notification key
APPRISE_TAG=critical                 # Optional tag filter

# Event toggles
APPRISE_EVENT_PRINT_STARTED=true
APPRISE_EVENT_PRINT_FINISHED=true
APPRISE_EVENT_PRINT_FAILED=true
APPRISE_EVENT_GCODE_UPLOADED=true
APPRISE_EVENT_PRINT_PROGRESS=true

# Progress settings
APPRISE_PROGRESS_INTERVAL=25         # Progress interval (%)
APPRISE_PROGRESS_INCLUDE_IMAGE=false # Attach snapshots to progress notifications
APPRISE_SNAPSHOT_QUALITY=hd          # 'sd' (848x480), 'hd' (1280x720), 'fhd' (1920x1080)
APPRISE_SNAPSHOT_FALLBACK=true       # Fallback to G-code preview image when no live snapshot
APPRISE_SNAPSHOT_LIGHT=false         # Turn printer light on for snapshot duration
APPRISE_PROGRESS_MAX=0               # Override progress scale divisor (0=auto-detect)

# --- Print History ---
PRINT_HISTORY_RETENTION_DAYS  # Days to keep history entries (default: 90)
PRINT_HISTORY_MAX_ENTRIES     # Max history entries (default: 500)

# --- Timelapse ---
TIMELAPSE_ENABLED=false        # Enable automatic timelapse capture (requires ffmpeg)
TIMELAPSE_INTERVAL_SEC=30      # Seconds between snapshot captures
TIMELAPSE_MAX_VIDEOS=10        # Max timelapse videos to keep (oldest pruned first)
TIMELAPSE_SAVE_PERSISTENT=true # Save assembled videos persistently
TIMELAPSE_CAPTURES_DIR=/captures  # Directory for timelapse video storage
TIMELAPSE_FFMPEG_PRESET=veryfast  # x264 preset for assembling the video (ultrafast ... veryslow)
TIMELAPSE_FFMPEG_THREADS=2     # Encoder threads; 0 lets x264 use every core
TIMELAPSE_ASSEMBLY_TIMEOUT_SEC=600  # Give up assembling after this long (minimum 60)
TIMELAPSE_LIGHT                # Light control mode: 'snapshot' | 'session' | unset
                               # 'snapshot': light on, wait 1.5s, shoot, wait 1s, light off
                               # 'session': light on at capture start, off at finish
TIMELAPSE_CAMERA_SOURCE=follow # Which camera source feeds the timelapse capture (default: follow active camera)

# --- Home Assistant MQTT Discovery ---
HA_MQTT_ENABLED=false          # Enable HA MQTT Discovery integration
HA_MQTT_HOST=localhost         # HA MQTT broker host
HA_MQTT_PORT=1883              # HA MQTT broker port
HA_MQTT_USER                   # MQTT broker username (optional)
HA_MQTT_PASSWORD               # MQTT broker password (optional)
HA_MQTT_DISCOVERY_PREFIX=homeassistant  # HA discovery prefix
HA_MQTT_TOPIC_PREFIX=ankerctl  # State/command topic prefix
HA_BASE_URL=http://homeassistant.local:8123  # HA REST API base URL for MJPEG camera auto-registration
HA_TOKEN=<long-lived-token>                  # HA long-lived access token (Profile → Long-Lived Access Tokens)

# --- Filament Service (swap wizard / quick extrude-retract defaults, all optional) ---
# All of these are also stored per-config (not just env) and editable at
# Filaments tab -> Filament Service, or via GET/POST /api/settings/filament-service.
FILAMENT_ALLOW_LEGACY_SWAP=false          # Default state of the "guided automatic swap" toggle
FILAMENT_MANUAL_SWAP_PREHEAT_TEMP_C=180   # Default manual-swap preheat temp
FILAMENT_QUICK_MOVE_LENGTH_MM=40          # Default quick extrude/retract length
FILAMENT_SWAP_PRIME_LENGTH_MM=10          # Default prime length before unload
FILAMENT_SWAP_UNLOAD_LENGTH_MM=40         # Default unload length
FILAMENT_SWAP_LOAD_LENGTH_MM=120          # Default load length
FILAMENT_SWAP_HOME_PAUSE_S=70             # Pause after Home-All before Z-lift/park move
                                          # (legacy alias: FILAMENT_SWAP_HOME_SETTLE_S)

# Advanced swap-wizard timing/thresholds (module-level constants in web/filament_swap.py;
# also overridable via the local JSON file exposed at
# GET/POST /api/settings/filament-service/advanced[/open]):
FILAMENT_SWAP_HOME_READY_TEMP_C=180       # Min nozzle temp considered "ready" before homing move
FILAMENT_SWAP_COOLDOWN_DELAY_S=0.75       # Delay before issuing cooldown after swap/cancel
FILAMENT_SWAP_MOTION_SETTLE_S=1.0         # Settle time after a motion command before the next step
FILAMENT_SWAP_PARK_MIN_TRAVEL_MM=250.0    # Minimum XY travel considered a valid park move
FILAMENT_SERVICE_TARGET_ACK_TIMEOUT_S=3.0 # Timeout waiting for MQTT ack of a target-temp command
FILAMENT_SERVICE_TEMP_MAX_AGE_S=15.0      # Max age of a cached temperature reading before re-polling
```

**Parsing.** Every variable above that is not a plain string is parsed by one reader in
`cli/env.py`: `env_int` / `env_float` (numbers, optional minimum), `env_bool`, `env_choice`
(one of a fixed set: `TIMELAPSE_FFMPEG_PRESET`, `UPLOAD_RATE_MBPS`) and `env_path` (blank
means unset). An empty, malformed, non-finite, too-small or unknown value (`""`, `abc`, `nan`)
is ignored: the default is used and a warning naming the variable is logged once. It never
raises, so a typo in `.env` cannot stop the server from starting or fail a request. Booleans
are read case-insensitively with surrounding whitespace ignored; `ANKERCTL_TRUST_PROXY`,
`FLASK_SESSION_COOKIE_SECURE`, `SESSION_COOKIE_SECURE` and the `HA_MQTT_TLS` override accept
`1/true/yes/on` and `0/false/no/off`; the config-default flags (`TIMELAPSE_ENABLED`,
`TIMELAPSE_SAVE_PERSISTENT`, `HA_MQTT_ENABLED`, `HA_MQTT_TLS` as a default,
`FILAMENT_ALLOW_LEGACY_SWAP`, `ANKERCTL_ENV_OVERRIDES_CONFIG`) accept `true/1/yes` and read
any other value as false; `ANKERCTL_DEV_MODE` accepts only `true`. A value a flag reads as
false although it looks true (`on`, or `1` for `ANKERCTL_DEV_MODE`) is logged. New variables
must use these readers and get a row in `tests/test_env_variables.py`, which pins every
variable's default and accepted values. The Apprise variables and `PPPP_LOCAL_PORT_RANGE` are
parsed in `libflagship/`, which may not import `cli/`.

**Config file vs environment.** The timelapse, Home Assistant MQTT (`HA_MQTT_*`, not
`HA_MQTT_TOPIC_PREFIX`) and filament-service variables above are only *defaults* for
settings stored in `default.json` (`CONFIG_ENV_VARS` in `cli/model.py`). Once a setting has
been written to the file (any `config import`/`login`, or a save from the web UI), the file
value wins and a later change to the variable has no effect. ankerctl now logs a warning,
once per variable, when a set variable differs from the stored value it is shadowed by
(names only, never values). Set `ANKERCTL_ENV_OVERRIDES_CONFIG=1` to make a set, non-empty,
parseable variable win instead; web-UI edits to those settings are then replaced by the
environment value on the next load, and a later save writes that value to the file. The
default flips to environment-wins in v2.0.0. `ANKERCTL_API_KEY`, `UPLOAD_RATE_MBPS`,
`APPRISE_*`, `HA_BASE_URL` and `HA_TOKEN` already prefer the environment.

## Docker

### Build and Run

```bash
docker compose up                    # Build and start
docker compose up --build            # Force rebuild
docker compose down                  # Stop
```

### Docker Networking

**CRITICAL:** Docker deployment requires `network_mode: host` due to PPPP's asymmetric UDP protocol. This currently limits Docker support to Linux hosts only.

### Multi-Architecture Support

CI builds for: `linux/arm/v7`, `linux/arm64`, `linux/amd64`

### Volume Mounts

- Configuration: `/home/ankerctl/.config/ankerctl` (maps to host config)
- SSL certificates: `/app/ssl`
- Log files: `/logs` (mapped when `ANKERCTL_LOG_DIR=/logs`)
- Timelapse captures: `/captures` (mapped when using `TIMELAPSE_CAPTURES_DIR=/captures`)

### Health Check

`GET /api/health` returns `{"status": "ok"}` with HTTP 200. No auth required.
The `HEALTHCHECK` in `Dockerfile` resolves `FLASK_HOST` (`0.0.0.0`/`::` → `127.0.0.1`).
