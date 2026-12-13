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
- OctoPrint layer state (ADR 0014): `octoprint_upnp_uuid` is in every archive (checked to be a
  UUID on restore). The application-key store, `octoprint_app_keys.json` plus its HMAC secret
  `octoprint_app_keys.secret`, goes **only into encrypted exports** (with the secret, the records
  yield each key's webcam token) and into the local pre-import archive; both or neither. On
  restore it is accepted only from an encrypted archive (an unencrypted one could plant keys: its
  copy is ignored with a warning, `skipped` in the summary, the existing files stay); ankerctl's
  own rollback reads the pre-import archive directly. Every record is checked as the store writes
  it (8-hex `id`, 64-hex `hash`, scopes in `SCOPES` order with `read`, a printable name of at most
  64 characters, no duplicates, at most 32), or the whole store is refused. The web import reloads
  the running store (`AppKeyStore.reload()`) under the import lock, so a key revoked in the backup
  stops working at once; after `config import` on the command line, restart ankerctl. The store is
  held (`AppKeyStore.held()`, a reentrant lock) from before the files are replaced until the reload,
  so a key use recorded in between cannot write the old records back. A restore that installed keys
  logs at WARNING and returns (`app_keys`, `app_keys_notice`; the web import's JSON and its flash)
  each key's ID and name, never a hash or the secret: importing trusts the archive, so the user
  reviews them. No MAC or extra confirmation: the import is an admin action that already trusts the
  archive's `default.json` with the printer keys.
  `camera_token.key` and `flask_secret.key` are never in an archive.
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

Every variable ankerctl reads, generated from `cli/env_registry.py` (the one source of truth;
`tests/test_env_registry.py` fails when the code reads a variable that is not listed there or
when this reference is stale). To add or change one, edit the registry and run
`make env-docs`. `.env.example` is generated from the same registry. Flask also loads every
`FLASK_<KEY>` variable into its own configuration (`app.config.from_prefixed_env()`); only the
ones below are supported.

<!-- env-registry:begin (generated by scripts/gen_env_docs.py from cli/env_registry.py) -->

#### Server

| Variable | Default | Description |
|---|---|---|
| `FLASK_HOST` | `127.0.0.1` | Address the web server binds to; `0.0.0.0` makes it reachable from the LAN (the Docker image sets `0.0.0.0`). |
| `FLASK_PORT` | `4470` | Web server port. |
| `FLASK_SECRET_KEY` | *generated* | Session cookie secret. Unset: generated once and kept in `<config dir>/flask_secret.key`, so sessions survive restarts. Generate one with `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`. A placeholder here would be a published signing key, so the template leaves it unset. |
| `UPLOAD_MAX_MB` | `512` | Largest accepted upload, in MB (minimum 1). |
| `ANKERCTL_WEB_SERVER` | `auto` | HTTP server for `webserver run` (same as `--server`): `gunicorn` (production: one process, a bounded thread pool, graceful SIGTERM), `werkzeug` (Flask's development server) or `auto` (gunicorn where installed, except on Windows). |
| `ANKERCTL_WEB_THREADS` | `32` | gunicorn's request threads (same as `--threads`, 8 to 512). Each open websocket or camera stream holds one; a browser tab holds five. |
| `UPLOAD_MAX_FORM_MEMORY_KB` | `512` | Largest form field kept in memory, in KB (minimum 1). |
| `UPLOAD_MAX_FORM_PARTS` | `20` | Most parts accepted in a multipart form (minimum 1). |

#### Security and sessions

| Variable | Default | Description |
|---|---|---|
| `ANKERCTL_API_KEY` | *unset* | Enables API-key authentication for write operations and sensitive endpoints; takes precedence over the key stored in the config file. Unset: no authentication. At least 16 letters, digits, `-` or `_`; generate one with `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`. |
| `ANKERCTL_CAMERA_TOKEN` | *generated* | Camera-only credential (`?camera_token=`) for clients that authenticate only through a URL, such as Home Assistant's MJPEG camera. Unset: generated once into `<config dir>/camera_token.key` (mode 0600). |
| `ANKERCTL_TRUST_PROXY` | `false` | `1`/`true`/`yes`/`on`: trust one reverse-proxy hop (`X-Forwarded-For`/`-Proto`/`-Host`). Set it only when ankerctl is reachable solely through that proxy; the session cookie then defaults to Secure. |
| `ANKERCTL_ALLOWED_HOSTS` | *empty* | Without an API key only IP addresses and local names (`.local`, `.lan`, `.ts.net`, ...) are accepted as `Host` (DNS-rebinding protection); comma-separated extra names. Ignored once an API key is set. |
| `FLASK_SESSION_COOKIE_SECURE` | false (true behind a trusted proxy) | Mark the session cookie Secure (`1`/`true`/`yes`/`on`). |
| `SESSION_COOKIE_SECURE` | `false` | Older name of `FLASK_SESSION_COOKIE_SECURE`, read when that one is unset. |
| `FLASK_PERMANENT_SESSION_LIFETIME` | 31536000 (365 days) | How long a browser stays signed in after `?apikey=`, in seconds (minimum 1). |
| `ANKERCTL_MQTT_CA_CERT` | *unset* | CA certificate for verifying a local MQTT broker's TLS certificate (same as `--mqtt-ca-cert`). |

#### Printer and uploads

| Variable | Default | Description |
|---|---|---|
| `PRINTER_INDEX` | `0` | Which configured printer is active. When set, it also locks the web UI's printer selector (`POST /api/printers/active` answers 403). |
| `UPLOAD_RATE_MBPS` | `10` | Transfer rate to the printer in Mbit/s: one of 5, 10, 25, 50, 100. Overrides the per-printer setting. |

#### Logging and development

| Variable | Default | Description |
|---|---|---|
| `ANKERCTL_LOG_DIR` | /logs if that directory exists, else unset | Directory for the log files (`ankerctl.log`, `mqtt.log`, `web.log`, ...). Set but empty: no file logging. |
| `ANKERCTL_LOG_MAX_MB` | `10` | Each log file in `ANKERCTL_LOG_DIR` is renamed to `<name>.1` at this size, in MB; `0`: never rotate (then use the logrotate file in `packaging/linux/`). |
| `ANKERCTL_LOG_BACKUPS` | `4` | Rotated files kept per log file (`<name>.1` ... `<name>.N`), minimum 1. |
| `ANKERCTL_DEV_MODE` | `false` | `1`/`true`/`yes`/`on` enables the Debug tab and `/api/debug/*` (development only). |
| `ANKERCTL_CONSOLE_BUFFER_LINES` | `2000` | Lines kept for the web console (`GET /api/console/logs`), minimum 100. |
| `ANKERCTL_PRINTER_ALERT_BUFFER_SIZE` | `100` | Printer alerts kept in memory (`GET /api/printer/alerts`), minimum 10. |

#### Disk space

On a Raspberry Pi the archive, the timelapses, the logs and the databases share the SD card, and a full card breaks the databases. The quotas are off by default, so an upgrade deletes nothing; see also `PRINT_HISTORY_MAX_ARCHIVE_MB`, `TIMELAPSE_MAX_STORAGE_MB` and `ANKERCTL_LOG_MAX_MB`.

| Variable | Default | Description |
|---|---|---|
| `ANKERCTL_MIN_FREE_MB` | `64` | Free space to keep, in MB: below it an upload is not archived, and timelapse frames, timelapse videos and saved snapshots are not written (logged once). `0`: no floor. |

#### Print history

| Variable | Default | Description |
|---|---|---|
| `PRINT_HISTORY_RETENTION_DAYS` | `90` | Days a history entry is kept. |
| `PRINT_HISTORY_MAX_ENTRIES` | `500` | Most history entries kept. |
| `PRINT_HISTORY_MAX_ARCHIVE_MB` | 0 (no quota) | Most MB of uploaded G-code kept for reprinting (`gcode_archive/`). Over it, the oldest prints lose their stored G-code (their history entries stay); a running print's file is never removed. Checked when a print starts and on every upload: an upload that does not fit even after pruning is refused (507) unless it is printed right away (then it is not archived). |

#### Timelapse

Defaults for settings stored in the config file (see *Config file vs environment*), except `TIMELAPSE_FFMPEG_*`, `TIMELAPSE_ASSEMBLY_TIMEOUT_SEC`, `TIMELAPSE_MAX_STORAGE_MB` and `TIMELAPSE_KEEP_RAW_FRAMES`.

| Variable | Default | Description |
|---|---|---|
| `TIMELAPSE_ENABLED` | `false` | Automatic timelapse capture (needs `ffmpeg`). |
| `TIMELAPSE_INTERVAL_SEC` | `30` | Seconds between snapshots. |
| `TIMELAPSE_MAX_VIDEOS` | `10` | Videos kept; the oldest are pruned first. |
| `TIMELAPSE_SAVE_PERSISTENT` | `true` | Keep assembled videos. |
| `TIMELAPSE_CAPTURES_DIR` | <config dir>/captures | Directory for timelapse frames and videos (mount `/captures` in Docker). |
| `TIMELAPSE_LIGHT` | unset (light left alone) | `snapshot`: light on for each frame (1.5 s before, 1 s after); `session`: on from capture start to finish. |
| `TIMELAPSE_CAMERA_SOURCE` | `follow` | Camera for the timelapse: `follow` (the Home tab's choice), `printer` or `external`. |
| `TIMELAPSE_FFMPEG_PRESET` | `veryfast` | x264 preset for assembling the video (`ultrafast` ... `veryslow`). |
| `TIMELAPSE_FFMPEG_THREADS` | `2` | Encoder threads; `0` lets x264 use every core. |
| `TIMELAPSE_MAX_STORAGE_MB` | 0 (no quota) | Most MB of finished timelapse media kept per printer (videos, their frames, saved snapshots). Over it the oldest go first; the newest video with its frames, the newest snapshot collection and a capture in progress are never removed. |
| `TIMELAPSE_KEEP_RAW_FRAMES` | `true` | Keep a print's JPG frames (Snapshots tab) after its video is assembled; `false` deletes them once the video exists. Frames of a print without a video are always kept. |
| `TIMELAPSE_ASSEMBLY_TIMEOUT_SEC` | `600` | Give up assembling a video after this many seconds (at least 60 is used). |

#### Home Assistant

The `HA_MQTT_*` settings except `HA_MQTT_TOPIC_PREFIX` and `HA_MQTT_CA_CERT` are defaults for settings stored in the config file.

| Variable | Default | Description |
|---|---|---|
| `HA_MQTT_ENABLED` | `false` | Home Assistant MQTT Discovery. |
| `HA_MQTT_HOST` | `localhost` | MQTT broker host. |
| `HA_MQTT_PORT` | `1883` | MQTT broker port. |
| `HA_MQTT_USER` | *empty* | MQTT broker user name. |
| `HA_MQTT_PASSWORD` | *empty* | MQTT broker password; a broker that requires authentication refuses an empty one (rc=5). |
| `HA_MQTT_DISCOVERY_PREFIX` | `homeassistant` | Home Assistant discovery prefix. |
| `HA_MQTT_TOPIC_PREFIX` | `ankerctl` | Prefix of the state and command topics. |
| `HA_MQTT_TLS` | `false` | TLS to the broker. Set, it also overrides the stored setting (`1`/`true`/`yes`/`on` or `0`/`false`/`no`/`off`). |
| `HA_MQTT_CA_CERT` | empty (system CAs) | CA certificate for the broker's TLS certificate. |
| `HA_BASE_URL` | *empty* | Home Assistant base URL for registering the MJPEG camera (e.g. `http://homeassistant.local:8123`); preferred over the config file. |
| `HA_TOKEN` | *empty* | Home Assistant long-lived access token for the camera registration; preferred over the config file. |

#### Apprise notifications

Each one, when set, overrides the stored Apprise setting.

| Variable | Default | Description |
|---|---|---|
| `APPRISE_ENABLED` | `false` | Apprise notifications (needs an Apprise API server). |
| `APPRISE_SERVER_URL` | *empty* | Apprise API server URL. |
| `APPRISE_KEY` | *empty* | Apprise configuration key. |
| `APPRISE_TAG` | *empty* | Only notify services with this tag. |
| `APPRISE_EVENT_PRINT_STARTED` | `true` | Notify when a print starts. |
| `APPRISE_EVENT_PRINT_FINISHED` | `true` | Notify when a print finishes. |
| `APPRISE_EVENT_PRINT_FAILED` | `true` | Notify when a print fails or is cancelled. |
| `APPRISE_EVENT_GCODE_UPLOADED` | `true` | Notify when an upload completes. |
| `APPRISE_EVENT_PRINT_PROGRESS` | `true` | Send progress notifications. |
| `APPRISE_PROGRESS_INTERVAL` | `25` | Progress notification step, in percent. |
| `APPRISE_PROGRESS_INCLUDE_IMAGE` | `false` | Attach a snapshot to progress notifications. |
| `APPRISE_PROGRESS_MAX` | 0 (detect) | Scale of the printer's progress value; `0` detects it. |
| `APPRISE_SNAPSHOT_QUALITY` | `hd` | Snapshot size: `hd` (1280x720) or `fhd` (1920x1080); any other value uses `hd`. |
| `APPRISE_SNAPSHOT_FALLBACK` | `true` | Attach the G-code preview image when no live snapshot is available. |
| `APPRISE_SNAPSHOT_LIGHT` | `false` | Switch the printer light on for the snapshot. |

#### Filament service

Defaults for settings stored in the config file, editable in the Filaments tab (Filament Service) or through `GET/POST /api/settings/filament-service`.

| Variable | Default | Description |
|---|---|---|
| `FILAMENT_ALLOW_LEGACY_SWAP` | `false` | Default of the "guided automatic swap" toggle. |
| `FILAMENT_MANUAL_SWAP_PREHEAT_TEMP_C` | `180` | Manual-swap preheat temperature, in deg C. |
| `FILAMENT_QUICK_MOVE_LENGTH_MM` | `40` | Quick extrude/retract length, in mm. |
| `FILAMENT_SWAP_PRIME_LENGTH_MM` | `10` | Prime length before unloading, in mm. |
| `FILAMENT_SWAP_UNLOAD_LENGTH_MM` | `40` | Unload length, in mm. |
| `FILAMENT_SWAP_LOAD_LENGTH_MM` | `120` | Load length, in mm. |
| `FILAMENT_SWAP_HOME_PAUSE_S` | `70` | Pause after Home All before the Z lift and park move, in seconds. |
| `FILAMENT_SWAP_HOME_SETTLE_S` | `70` | Older name of `FILAMENT_SWAP_HOME_PAUSE_S`, read when that one is unset. |

#### Filament swap wizard (advanced)

Module constants in `web/filament_swap.py`; the local JSON file behind `GET/POST /api/settings/filament-service/advanced` overrides them too.

| Variable | Default | Description |
|---|---|---|
| `FILAMENT_SWAP_HOME_READY_TEMP_C` | `180` | Lowest nozzle temperature counted as "ready" before the homing move, in deg C. |
| `FILAMENT_SWAP_COOLDOWN_DELAY_S` | `0.75` | Delay before cooling down after a swap. |
| `FILAMENT_SWAP_MOTION_SETTLE_S` | `1.0` | Settle time after a motion command. |
| `FILAMENT_SWAP_PARK_MIN_TRAVEL_MM` | `250.0` | Shortest XY travel counted as parking. |
| `FILAMENT_SERVICE_TARGET_ACK_TIMEOUT_S` | `3.0` | Wait for the printer to acknowledge a target temperature, in seconds. |
| `FILAMENT_SERVICE_TEMP_MAX_AGE_S` | `15.0` | Oldest temperature reading used before polling again, in seconds. |

#### Network

| Variable | Default | Description |
|---|---|---|
| `PPPP_LOCAL_PORT_RANGE` | unset (OS-assigned ports) | `LOW-HIGH` (1024-65535, must not contain 32108): bind each LAN PPPP socket to the first free port in it, so a firewall can allow just that range. |

#### Printer MQTT broker (local broker, opt-in)

Anker's cloud broker is the default and stays unchanged. `ANKERCTL_MQTT_BROKER=local` connects to a Mosquitto you run instead (documentation/local-mqtt-broker.md); setting it back to `cloud` (or removing it) and restarting returns to the cloud.

| Variable | Default | Description |
|---|---|---|
| `ANKERCTL_MQTT_BROKER` | `cloud` | Which MQTT broker ankerctl uses for the printer: `cloud` (Anker's, by the account's region) or `local` (the broker set below). An unknown value means `cloud`. |
| `ANKERCTL_MQTT_LOCAL_HOST` | `127.0.0.1` | Local broker host. Only loopback addresses are accepted unless `ANKERCTL_MQTT_LOCAL_ALLOW_REMOTE=true`; it must be a name in the broker's certificate. |
| `ANKERCTL_MQTT_LOCAL_PORT` | `8789` | Local broker TLS port. |
| `ANKERCTL_MQTT_LOCAL_ALLOW_REMOTE` | `false` | Allow `ANKERCTL_MQTT_LOCAL_HOST` to name another machine (it receives ankerctl's broker password). |
| `ANKERCTL_MQTT_LOCAL_CA_CERT` | unset (then `--mqtt-ca-cert`/`ANKERCTL_MQTT_CA_CERT`) | CA certificate the local broker's certificate is verified against, host name included; required for `local`. The bundled Anker certificate is never used for it, and `-k` does not apply. |
| `ANKERCTL_MQTT_LOCAL_USERNAME` | `ankerctl` | ankerctl's account on the local broker (not the Anker account). |
| `ANKERCTL_MQTT_LOCAL_PASSWORD_FILE` | *unset* | File holding that account's password (one line, mode 0600); required for `local`. |

#### Configuration precedence and backups

| Variable | Default | Description |
|---|---|---|
| `ANKERCTL_ENV_OVERRIDES_CONFIG` | `false` | `1`/`true`/`yes`/`on`: a set `TIMELAPSE_*`, `HA_MQTT_*` or `FILAMENT_*` variable wins over the value stored in `default.json`. Default: the config file wins (changes in v2.0.0). |
| `ANKERCTL_BACKUP_PASSPHRASE` | unset (prompt) | Passphrase for `config export --encrypt` and `config import` instead of the hidden prompt. |

#### Platform

| Variable | Default | Description |
|---|---|---|
| `LOCALAPPDATA` | set by Windows | Windows only: where ffmpeg is looked for (WinGet packages) when it is not on `PATH`. |

<!-- env-registry:end -->

**Parsing.** Every variable above that is not a plain string is parsed by one reader in
`cli/env.py`: `env_int` / `env_float` (numbers, optional minimum), `env_bool`, `env_choice`
(one of a fixed set: `TIMELAPSE_FFMPEG_PRESET`, `UPLOAD_RATE_MBPS`) and `env_path` (blank
means unset). An empty, malformed, non-finite, too-small or unknown value (`""`, `abc`, `nan`)
is ignored: the default is used and a warning naming the variable is logged once. It never
raises, so a typo in `.env` cannot stop the server from starting or fail a request. Every
boolean accepts the same words, case-insensitively with surrounding whitespace ignored:
`1/true/yes/on` and `0/false/no/off` (the Apprise flags also take `y/t` and `n/f`). An unknown
word gives the default, except for the config-default flags (`TIMELAPSE_ENABLED`,
`TIMELAPSE_SAVE_PERSISTENT`, `HA_MQTT_ENABLED`, `HA_MQTT_TLS`, `FILAMENT_ALLOW_LEGACY_SWAP`,
`ANKERCTL_ENV_OVERRIDES_CONFIG`) and `ANKERCTL_DEV_MODE`, which read it as false; either way
the value is logged. New variables
must use these readers, get a row in `tests/test_env_variables.py`, which pins every
variable's default and accepted values, and an entry in `cli/env_registry.py`. The Apprise variables and `PPPP_LOCAL_PORT_RANGE` are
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

### Monitoring: readiness details and Prometheus metrics

Two read-only endpoints for monitoring (Uptime Kuma, Prometheus, a systemd or container
check) that work without `ANKERCTL_DEV_MODE` (T-07.2-02, `web/health.py`). With an API key
configured both need it, like every other non-public read: the `X-Api-Key` header, or
`?apikey=` in the URL, which authorizes that one request and sets no cookie. A camera token
does not open them. Without an API key they are open, like every other endpoint. They name
printers by index and disks by role (`config`, `captures`), never by serial number, printer
address, path or file name, and carry no print, account or credential details. The one
exception is `mqtt_broker` in the JSON (since v1.18.0), which names the broker ankerctl is
configured for: its host and port, and the CA file it verifies against.

`GET /api/health/details` answers 200 when ankerctl is configured and running, and 503 with
`"status": "not_configured"` or `"stopping"` otherwise. A printer that is off does not make it
503: watch `printers.<index>.online` (a message from the printer in the last 60 s; since
v1.18.0), `mqtt` and `last_message_age_sec` for that.

```json
{
  "status": "ok", "ready": true, "version": "1.17.0", "uptime_sec": 5231.4,
  "services": {"mqttqueue:0": {"state": "Running", "wanted": true},
               "pppp:0": {"state": "Running", "wanted": true},
               "videoqueue:0": {"state": "Stopped", "wanted": false}},
  "printers": {"0": {"mqtt": "Running", "last_message_age_sec": 2.1, "online": true, "printing": true,
                     "progress": 42, "temperatures": {"nozzle": 210, "nozzle_target": 215,
                                                      "bed": 60, "bed_target": 60}}},
  "mqtt_broker": {"mode": "cloud", "host": null, "port": 8789, "ca_cert": null, "error": null},
  "ffmpeg": true,
  "disk": {"config": {"free_bytes": 21474836480, "total_bytes": 31254904832},
           "captures": {"free_bytes": 21474836480, "total_bytes": 31254904832}},
  "process": {"rss_bytes": 52428800, "threads": 24}
}
```

A value that is not known (no MQTT message yet, no print, no temperature reading) is `null`
(or left out of `temperatures`) rather than 0. `captures` is the filesystem of each printer's
actual timelapse folder (a saved per-printer output folder wins over `TIMELAPSE_CAPTURES_DIR`);
with several on different filesystems, the one with the least free space.

`mqtt_broker` is the same summary Setup's **Printer MQTT Broker** card shows: `mode` is `cloud`
(the default; `host` is `null` because it follows the account's region, `ca_cert` is the
`--mqtt-ca-cert` file or `null` for the bundled certificate) or `local` (the
`ANKERCTL_MQTT_LOCAL_*` host, port and CA file; `error` names a missing or refused setting, see
`documentation/local-mqtt-broker.md`). It never carries a credential.

`GET /metrics` serves the same figures in the Prometheus text format 0.0.4
(`text/plain; version=0.0.4`): `ankerctl_up`, `ankerctl_ready`, `ankerctl_info{version}`,
`ankerctl_uptime_seconds`, `ankerctl_process_resident_memory_bytes`, `ankerctl_threads`,
`ankerctl_ffmpeg_available`, `ankerctl_service_running{service}`,
`ankerctl_printer_mqtt_last_message_age_seconds{printer}`, `ankerctl_printer_printing{printer}`,
`ankerctl_printer_print_progress_ratio{printer}` (0 to 1),
`ankerctl_printer_temperature_celsius{printer,sensor}` and
`ankerctl_printer_target_temperature_celsius{printer,sensor}` (`nozzle`, `bed`), and
`ankerctl_disk_free_bytes{volume}` / `ankerctl_disk_size_bytes{volume}`. Unknown values are
left out rather than reported as 0. A scrape job that sends the key as a header:

```yaml
scrape_configs:
  - job_name: ankerctl
    static_configs:
      - targets: ["127.0.0.1:4470"]
    http_headers:
      X-Api-Key:
        files: ["/etc/prometheus/ankerctl-api-key"]
```

Behind a reverse proxy that asks for its own credentials (Caddy's basic auth on the tailnet
site), add `basic_auth` to the job as well, or scrape the host-local port directly.
