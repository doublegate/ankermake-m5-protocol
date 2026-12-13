# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Releases up to and including 1.11.1 are the work of the upstream
[`Django1982/ankermake-m5-protocol`](https://github.com/Django1982/ankermake-m5-protocol)
line and are preserved here unchanged, including their issue and PR links, which continue to
point at that repository. 1.11.2 is the first release of this fork
(`doublegate/ankermake-m5-protocol`). See "Lineage and attribution" in the README.

## [Unreleased]

### Changed

- The Setup tab's last section is labelled **OctoPrint Apps** (was "OctoPrint apps"), and the
  messages that point to it say so too.

## [1.19.0-rc.1] - 2026-12-13

First release candidate of 1.19.0, the OctoPrint-compatible API (OctoPrint-RPi phase 9, part A).
ankerctl answers OctoPrint's REST API as OctoPrint 2.0.3 serves it to clients that do not ask for a
version, checked against 37 responses recorded from a real OctoPrint 2.0.3: slicers (OrcaSlicer,
PrusaSlicer, Cura), Home Assistant and monitoring apps can use the M5 as an OctoPrint printer, each
with its own scoped, revocable application key (paired from Setup -> OctoPrint apps).

It also carries everything of the still unreleased 1.18.0: the opt-in local MQTT broker (verified
live with an M5 on firmware V8111), LAN search on every network interface, a manual printer-IP
field in Setup, and the offline stack's hardening. 1.18.0 is released first; this candidate is for
staging on the reference Pi and for testing OctoPrint clients there (OctoPrint-RPi T-09.3-02).
A pre-release: it is never marked Latest, never tagged `latest` on Docker, and the stable Home
Assistant add-on manifest is not updated.

### Added

- **Backups carry the OctoPrint layer's state** (ADR 0014). `octoprint_upnp_uuid` (Home
  Assistant's unique ID) is in every archive. The application keys (`octoprint_app_keys.json` and
  its secret) move **only in encrypted backups** (`config export --encrypt`, every web export):
  a plain archive never carries them, and on restore their copy in a plain archive is ignored with
  a warning (it could otherwise plant keys) while the installed keys stay. Every restored key
  record is validated, or the whole store is refused. The web restore reloads the running key
  store at once, so a key revoked in the backup stops working; `config import` needs a restart.
  `camera_token.key` and `flask_secret.key` stay out of every archive, as before. Importing a
  backup trusts everything in it: a restore that installed application keys logs and shows each
  one's ID and name (never the key) so they can be reviewed and revoked.
- **Uploads and files on the OctoPrint-compatible API** (OctoPrint-RPi T-09.3-03, FEAT-04, ADR
  0013). **Every upload is now archived**, printed or not (before, only printed uploads were), in
  the print archive and within its limits (`PRINT_HISTORY_MAX_ARCHIVE_MB`, retention, entry count,
  free-space floor), so `GET /api/files/local` lists it. `POST /api/files/local` answers OctoPrint's
  **201** with `Location`, `files.local` (`name`/`path` the stored name, `display`, `origin`,
  `refs`), `done`, `effectiveSelect` and `effectivePrint`; the existing `status`,
  `upload_rate_mbps` and `upload_rate_source` stay. `print` still defaults to false; `select=true`
  selects the file for `POST /api/job {"command": "start"}`, which now prints it. `path` and
  `filename` with control characters, a `..` component or an absolute path are refused with 400.
  New: `POST /api/files/local/<path>` `select` (with `print: true` it prints, as Reprint does),
  `unselect` (other OctoPrint commands 501) and `DELETE /api/files/local/<path>` (409 while the
  file prints). `GET /api/job` shows the selected file while nothing prints. Clearing the print
  history keeps uploaded files; deleting a file keeps the history entries that printed it. A file
  that cannot fit in `PRINT_HISTORY_MAX_ARCHIVE_MB` beside running and starting prints is not
  archived: an upload without `print` then answers **507** before anything is sent, a print still
  goes out. See `documentation/octoprint-api.md`.
- **Job and printer control on the OctoPrint-compatible API** (OctoPrint-RPi T-09.3-01, ADR 0013),
  for Home Assistant, Cura and scripts; every route needs the application-key scope `control` and
  answers 204, or 409 `Printer is not operational` when the printer has been silent for 60 s.
  `POST /api/job`: `pause` (`pause`, `resume`, `toggle`) and `cancel` through the same MQTT print
  control as the Home tab's buttons, `start` (409 while printing and, until file selection lands,
  when nothing is selected), `restart` 501. `POST /api/connection`: `connect` 204 while ankerctl
  holds the printer's MQTT connection, `disconnect`/`repair` 501. `POST /api/printer/tool` and
  `/bed`: `target` as `M104`/`M140`, clamped to 260 °C (300 °C with an all-metal hotend) and 100 °C
  as the filament paths clamp; `tool0` only. `POST /api/printer/printhead`: `home` (native homing)
  and `jog` (`G91`/`G0`/`G90` as the jog buttons send it), 409 while a print is active or starting.
  `POST /api/printer/command`: `command` or `commands` (400 when both, or with `script`), through
  the G-code console's path with its 200-line cap and the SEC-13 motion guard (409 while printing).
  See `documentation/octoprint-api.md`. The OctoPrint 2.0.3 recording
  (`tests/data/octoprint_2_0_3_responses.json`) gains the write side, and the contract tests
  compare it.
- **The OctoPrint-compatible API gets its own blueprint** (OctoPrint-RPi phase 9, T-09.2-04,
  ADR 0013). `/api/version`, `/api/printer`, `/api/job` and `POST /api/files/local` move into
  `web/routes/octoprint.py` with unchanged paths and behaviour, apart from two things:
  `GET /api/version` now answers `{"api": "0.1", "server": "1.11.8", "text": "OctoPrint 1.11.8
  (ankerctl <version>)"}` instead of the fixed `OctoPrint 1.9.0` banner (still public, still
  accepted by OrcaSlicer's and PrusaSlicer's connection test), and HTTP errors on OctoPrint's
  paths (unknown path, wrong method, oversized upload) are JSON `{"error": ...}` rather than an
  HTML page. The `X-OctoPrint-Api-Version` header is ignored: every client gets OctoPrint's
  pre-2.0 shapes. New page: `documentation/octoprint-api.md`.
- **Application keys and pairing for OctoPrint clients** (T-09.2-05, T-09.2-06, ADR 0014).
  **Setup -> OctoPrint apps** creates scoped (`read`, `files`, `control`), revocable keys that are
  valid only on the OctoPrint-compatible routes (never on ankerctl's own routes, never a web
  session), shown once and stored only as an HMAC-SHA256 in `octoprint_app_keys.json` (0600, at
  most 32, secret in `octoprint_app_keys.secret`). OctoPrint's app-key flow
  (`/plugin/appkeys/probe|request|request/<token>|auth/<token>|decision/<token>`, OctoPrint's
  status codes) lets Cura and Home Assistant request a key, but only inside a 5-minute, one-key
  pairing window opened by a signed-in user, who approves each request and picks its scopes;
  bounded to 3 pending requests, one per address per 10 s and 4 KB bodies. Keys are accepted in
  `X-Api-Key` or `Authorization: Bearer`; `Authorization: Basic` is ignored. Audit log lines
  carry key IDs and names, never keys; Bearer keys, `?token=` and the flow's path tokens are
  redacted from logs.

- **An opt-in local MQTT broker** (OctoPrint-RPi phase 8, T-08.3-01). `ANKERCTL_MQTT_BROKER=local`
  connects ankerctl to a broker you run instead of Anker's cloud broker; `cloud` (the default)
  leaves the cloud path exactly as it was. The local broker's certificate is verified against a
  CA you name (`ANKERCTL_MQTT_LOCAL_CA_CERT`, falling back to `--mqtt-ca-cert`), host name
  included, never against the bundled Anker certificate and never skipped by `-k` (OPS-22,
  T-08.2-03); the host is pinned to loopback unless `ANKERCTL_MQTT_LOCAL_ALLOW_REMOTE=true`
  (FORK-03, T-08.2-02); ankerctl signs in with its own broker account
  (`ANKERCTL_MQTT_LOCAL_USERNAME`, `ANKERCTL_MQTT_LOCAL_PASSWORD_FILE`), not the Anker
  credentials, and needs no Anker account for MQTT. On connect it logs the broker's certificate
  and warns 30 days before it expires. Verified with an M5 on firmware V8111 (2026-12-12): the
  printer accepts the local CA's certificate, and status, controls, camera, light and uploads
  work on the local broker, also after a printer power cycle and a host reboot. See
  `documentation/local-mqtt-broker.md`.
- **Setup -> Printer -> Printer MQTT Broker** shows the broker in use, whether ankerctl is
  connected (or which setting is missing) and whether the printer is talking to it;
  `GET /api/health/details` gains `mqtt_broker` and a per-printer `online` flag.
- `scripts/mqtt_broker_tool.py`: `passwd` adds broker accounts to a Mosquitto password file
  (passwords generated into 0600 files, never printed); `acl` writes the per-printer ACL;
  `probe` reports what a connecting printer presents (TLS handshake result, server name, TLS
  version, MQTT CONNECT fields), to check a printer's firmware against a local broker, and can
  store the printer's account: only the expected one (`--printer-sn`/`--expect-user`), never
  `ankerctl` or `healthcheck`, an existing entry only with `--replace`, on an explicit `--bind`
  address, optionally from `--allow-ip` only.
- `offline/setup-users.sh` creates the offline stack's `ankerctl` and `healthcheck` accounts and
  the per-printer ACL.
- **Setup -> Refresh Printer IP** can save the active printer's IPv4 address by hand (`POST
  /api/printers/ip`, JSON `{"ip_addr": "..."}`), for a printer the LAN search cannot reach. The
  address is validated server-side (IPv4 only, no host names, IPv6, loopback, multicast or
  broadcast addresses) and saved through the same path as the search; authenticated and
  same-origin checked like the other Setup routes. Reload Services afterwards, as after a search.

- **OctoPrint-compatible read endpoints** (T-09.2-01, T-09.2-02, T-09.2-07, ADR 0013):
  `GET /api/server`, `/api/connection` (one port per configured printer), `/api/settings` (a
  fixed subset with `plugins.discovery.upnpUuid`, created once per installation, and webcam URLs
  carrying a per-application-key webcam token), `/api/printerprofiles` (the M5 as profile
  `_default`), `/api/currentuser`, passive `POST /api/login` (`apikey` always `null`),
  `POST /api/logout`, `GET /api/system/commands` (empty), the print archive as OctoPrint's
  `local` storage (`GET /api/files`, `/api/files/local`, `/api/files/local/<path>`, and the file
  itself at `/downloads/files/local/<path>`), and the camera at
  `/webcam/?action=stream|snapshot` and `/downloads/camera/current` on the shared MJPEG stream.
  `/api/printer` gains OctoPrint's eleven state flags, `state.error`, `exclude` and `history`
  and loses the `sd` key (the M5 has no SD card); `/api/job` gains `display`,
  `printTimeLeftOrigin`, `error`, `user`, `lastPrintTime` and the file's size and date from the
  print archive. `/api/printer/chamber` and `/sd` answer 409, `POST /api/settings` 501.

- **Contract tests for the OctoPrint-compatible API** (T-09.2-03): every implemented endpoint
  is compared by status, key set and JSON type with responses recorded from a real OctoPrint
  2.0.3 (`tests/data/octoprint_2_0_3_responses.json`, sanitised; recorder
  `scripts/record_octoprint_responses.py`), plus the checks OrcaSlicer, PrusaSlicer, Home
  Assistant and Cura make. They found three gaps, now closed: `job.file.upload`, and `user`
  and `statistics` in file entries, which OctoPrint sends.

### Changed

- `PRINT_HISTORY_MAX_ARCHIVE_MB` documentation: the quota is also checked on every upload (an
  upload that does not fit even after pruning is refused with 507 unless it prints right away).

- **Upload errors on `POST /api/files/local` are JSON** (`{"error": "..."}`, ADR 0013) instead
  of plain text, each a single readable sentence because PrusaSlicer and OrcaSlicer show the body
  (`HTTP 503: {"error": "Cannot connect to the printer. ..."}`). Successful uploads answer 201
  instead of 200.
- **OctoPrint-compatible routes answer 403, not 401, without a valid credential** (ADR 0014),
  as OctoPrint does (Home Assistant recognises only 403). On those routes a key only in the URL
  (`?apikey=`) is refused for writes: `POST /api/files/local?apikey=...` now answers 403; send the
  key in `X-Api-Key`, as slicers do. ankerctl's own routes are unchanged.
- The Home tab's **Live Console** starts collapsed; it keeps loading in the background, so it
  is current when opened.
- **The offline Mosquitto stack is hardened** (OPS-19, T-08.2-09): TLS 1.2 or later only, no
  anonymous clients (accounts from a password file, including one for the printer made with the
  probe), connection notices logged to stdout only (no unrotated log file).
  - **Each printer is kept to its own topics.** `offline/setup-users.sh` writes
    `offline/mosquitto/config/acl.generated` from the printer accounts in the password file
    (`scripts/mqtt_broker_tool.py acl`): each `eufy_fdm_<serial>` account may use only its own
    serial's `/phone`, `/device`, `/smart` and `/server` `maker` trees, ankerctl's account every
    printer's, the health check the broker uptime. The shipped `acl` is now a deny-by-default
    fallback, and the global `pattern` rules are gone. Serials must be ASCII letters and digits
    (also for the probe's `--printer-sn`).
  - **No permission warnings.** The Mosquitto container starts through
    `offline/mosquitto/entrypoint.sh`, which copies the password file and ACL into a tmpfs owned
    by Mosquitto's user (1883) with mode 0600, so Mosquitto no longer warns that they are
    root-owned or world-readable ("future versions will refuse"), and the host files stay the
    operator's, 0600, with no `sudo chgrp`.
  - **Certificates.** `offline/setup-certs.sh` makes a CA with proper CA extensions (10 years)
    and a broker certificate (825 days) naming Anker's MQTT hosts plus `localhost`, `127.0.0.1`
    and `::1`, with `--san`, `--renew` (new broker certificate from the same CA) and `--check`
    (expiry warning); keys are 0600 (CA) and 0640 (broker).
  - The compose health check verifies the certificate and host name and signs in (FORK-03), and
    ankerctl runs there in local mode with only the CA certificate mounted.
  - **Upgrading the offline stack:** run `offline/setup-certs.sh --renew`, the printer probe
    (documentation/local-mqtt-broker.md), then `bash offline/setup-users.sh` (after the
    printer's account exists), and recreate the stack
    (`docker compose -f docker-compose_offline.yaml up -d`).
- **Setup -> Printer lays its cards out in two independent columns** (Reload Services, Upload
  Speed, Hotend | Printer MQTT Broker, Refresh Printer IP) with the settings snapshot full width
  below; narrow screens show one column in that order. In rows of two, a row was as tall as its
  taller card, so the grown "Refresh Printer IP" left a large gap under "Upload Speed" and pushed
  "Hotend" down.
- **Documentation:** `documentation/local-mqtt-broker.md` now reads end to end with the results
  of the 2026-12-12 printer sessions (firmware V8111): the printer needs internet to finish its
  Wi-Fi setup in the Anker app, falls back to Anker's broker by IP (so TCP 8789 is redirected as
  well as the names), and may get a new MQTT key when it joins through the app (`Padding is
  incorrect` in the log: fetch the configuration again, then refresh the key backup with
  `config export --encrypt`); day-to-day behaviour (the watchdog's "No messages for 90 s" lines
  while the printer is off, back on the broker about 40 s after a power cycle, a host reboot);
  a troubleshooting table; the reference deployment on OctoPrint-RPi. README,
  `documentation/offline-feasibility.md` (the firmware TLS question answered),
  `docs/agents/` (`mqtt_broker` and `online` in the monitoring reference, the printer-address
  routes, feature notes) and the AGENTS.md module map (`cli/broker.py`,
  `libflagship/lanbroadcast.py`) follow. ADR 0001 records the Pi 3B web-server numbers.

### Fixed

- **The LAN search misses printers on a second network** (`pppp lan-search`, Setup's "Find
  Printer on LAN", and the reconnect fallback). It only sent to `255.255.255.255`, which Linux
  sends out of the default-route interface alone, so a printer on another network of a
  multi-homed host (for example a Pi-hosted access point on wlan0 while the default route is
  eth0) never answered. On Linux the search now also goes to the directed broadcast address of
  every interface that is up, running and broadcast-capable (loopback and point-to-point links
  such as Tailscale excluded, at most 16), read with the standard library (`SIOCGIFFLAGS`,
  `SIOCGIFBRDADDR` on an `AF_INET` socket). Interface names come from `/sys/class/net`
  (validated with the kernel's interface-name rules), so this works inside the packaged systemd
  service too: `socket.if_nameindex()`, used only when sysfs is unavailable, is implemented by
  glibc with a netlink socket, which the unit's `RestrictAddressFamilies=AF_INET AF_INET6
  AF_UNIX` refuses (`EAFNOSUPPORT`). The unit's address families are unchanged; a fallback is
  logged once at debug level. Other platforms keep `255.255.255.255` alone. Retries now
  broadcast again instead of going to the printer that answered the first attempt.

### Changed (internal)

- The print history database gains the table `archived_uploads` (created on start; older
  versions ignore it, but would delete upload-only files an hour after a downgrade).
  `FileTransferService.send_file()`/`send_bytes()` return the archive entry.
- The G-code console's SEC-13 check is `web.routes.printer.motion_blocked()`, shared with the
  OctoPrint-compatible `/api/printer/command` (behaviour unchanged).
- Two tests that failed now and then on the slow armv7 job no longer depend on what other
  threads do: the Apprise snapshot test records only its own `time.sleep` calls (the patch is
  process-wide, and threads left by earlier tests sleep too), and the MQTT reconnect test checks
  that each socket pair's sockets are gone by inode instead of counting every descriptor in the
  process.
- `benchmarks/bench_web_server.py` measures the whole process tree on kernels without `/proc/<pid>/task/<pid>/children` (CONFIG_PROC_CHILDREN; the Raspberry Pi OS kernel lacks it). On the Pi it counted only gunicorn's master: 1 process and 19 MiB PSS instead of 2 and 37 MiB.

## [1.18.0] - 2026-12-13

**1.18.0, the local MQTT broker release** (OctoPrint-RPi phase 8). The printer and ankerctl
normally meet on Anker's cloud MQTT broker; this release lets them meet on a broker you run
instead, so the cloud is out of the MQTT path. **It is opt-in: without the new settings nothing
changes, and Anker's cloud broker stays the default.**

- **An opt-in local broker** (`ANKERCTL_MQTT_BROKER=local`): ankerctl verifies the broker
  against a CA you name, host name included, signs in with its own broker account and needs no
  Anker account for MQTT. The offline Mosquitto stack is hardened to match (TLS 1.2+, no
  anonymous clients, a per-printer ACL), and a probe tool checks what a printer's firmware
  presents to a local broker.
- **Made for a printer on its own access point.** The reference deployment
  ([OctoPrint-RPi](https://doublegate.github.io/OctoPrint-RPi/operations/local-mqtt-broker.html))
  runs an access point just for the printer on the Pi's spare Wi-Fi interface, with DNS that
  overrides only Anker's MQTT names, a TCP 8789 redirect, a time server and Mosquitto. ankerctl's
  LAN search now reaches a printer on such a second network, and Setup can take a printer's IP
  address by hand.
- **Verified on hardware** (M5, firmware V8111, 2026-12-12): on the reference Pi, with the
  printer on, the printer joined the access point through the Anker app and accepted the local
  CA's certificate; live status, camera (PPPP), the light, uploads and the LAN search
  over the access point work on the local broker; after a printer power cycle it was back on the local broker in about
  40 s, and everything came back after a Pi reboot. **Not yet done:** a print on the local
  broker (with its print controls) and a 24-hour soak; both follow on v1.19.0 final (maintainer decision, 2026-12-13).
- **Joining the printer through the Anker app may rotate its MQTT key.** ankerctl then logs
  `Padding is incorrect`: fetch the configuration again in Setup, and refresh the key backup
  (`config export --encrypt`).

What a user of the cloud broker notices: the Home tab's Live Console starts collapsed, Setup ->
Printer shows a broker card and lays its cards out in two columns, the LAN search also finds
printers on other local networks, and `GET /api/health/details` gains `mqtt_broker` and a
per-printer `online` flag. Users of the offline Docker stack must renew certificates and create
broker accounts (see Changed).

### Added

- **An opt-in local MQTT broker** (T-08.3-01; [#102]). `ANKERCTL_MQTT_BROKER=local` connects
  ankerctl to a broker you run instead of Anker's cloud broker; `cloud` (the default) leaves the
  cloud path exactly as it was. The local broker's certificate is verified against a CA you name
  (`ANKERCTL_MQTT_LOCAL_CA_CERT`, falling back to `--mqtt-ca-cert`), host name included, never
  against the bundled Anker certificate and never skipped by `-k` (OPS-22, T-08.2-03); the host
  is pinned to loopback unless `ANKERCTL_MQTT_LOCAL_ALLOW_REMOTE=true` (FORK-03, T-08.2-02);
  ankerctl signs in with its own broker account (`ANKERCTL_MQTT_LOCAL_USERNAME`,
  `ANKERCTL_MQTT_LOCAL_PASSWORD_FILE`), not the Anker credentials, and needs no Anker account
  for MQTT. On connect it logs the broker's certificate and warns 30 days before it expires.
  See `documentation/local-mqtt-broker.md`.
- **Setup -> Printer -> Printer MQTT Broker** shows the broker in use, whether ankerctl is
  connected (or which setting is missing) and whether the printer is talking to it;
  `GET /api/health/details` gains `mqtt_broker` and a per-printer `online` flag ([#102]).
- `scripts/mqtt_broker_tool.py` ([#102], [#108]): `passwd` adds broker accounts to a Mosquitto
  password file (passwords generated into 0600 files, never printed); `acl` writes the
  per-printer ACL; `probe` reports what a connecting printer presents (TLS handshake result,
  server name, TLS version, MQTT CONNECT fields), to check a printer's firmware against a local
  broker, and can store the printer's account: only the expected one
  (`--printer-sn`/`--expect-user`), never `ankerctl` or `healthcheck`, an existing entry only
  with `--replace`, on an explicit `--bind` address, optionally from `--allow-ip` only.
- `offline/setup-users.sh` creates the offline stack's `ankerctl` and `healthcheck` accounts and
  the per-printer ACL ([#108]).
- **Setup -> Refresh Printer IP** can save the active printer's IPv4 address by hand
  (`POST /api/printers/ip`, JSON `{"ip_addr": "..."}`), for a printer the LAN search cannot
  reach. The address is validated server-side (IPv4 only, no host names, IPv6, loopback,
  multicast or broadcast addresses) and saved through the same path as the search;
  authenticated and same-origin checked like the other Setup routes. Reload Services
  afterwards, as after a search ([#109]).

### Changed

- **The offline Mosquitto stack is hardened** (OPS-19, T-08.2-09; [#102], [#108]): TLS 1.2 or
  later only, no anonymous clients (accounts from a password file, including one for the
  printer made with the probe), connection notices logged to stdout only (no unrotated log
  file).
  - **Each printer is kept to its own topics.** `offline/setup-users.sh` writes
    `offline/mosquitto/config/acl.generated` from the printer accounts in the password file
    (`scripts/mqtt_broker_tool.py acl`): each `eufy_fdm_<serial>` account may use only its own
    serial's `/phone`, `/device`, `/smart` and `/server` `maker` trees, ankerctl's account every
    printer's, the health check the broker uptime. The shipped `acl` is now a deny-by-default
    fallback, and the global `pattern` rules are gone. Serials must be ASCII letters and digits
    (also for the probe's `--printer-sn`).
  - **No permission warnings.** The Mosquitto container starts through
    `offline/mosquitto/entrypoint.sh`, which copies the password file and ACL into a tmpfs owned
    by Mosquitto's user (1883) with mode 0600, so Mosquitto no longer warns that they are
    root-owned or world-readable ("future versions will refuse"), and the host files stay the
    operator's, 0600, with no `sudo chgrp`.
  - **Certificates.** `offline/setup-certs.sh` makes a CA with proper CA extensions (10 years)
    and a broker certificate (825 days) naming Anker's MQTT hosts plus `localhost`, `127.0.0.1`
    and `::1`, with `--san`, `--renew` (new broker certificate from the same CA) and `--check`
    (expiry warning); keys are 0600 (CA) and 0640 (broker).
  - The compose health check verifies the certificate and host name and signs in (FORK-03), and
    ankerctl runs there in local mode with only the CA certificate mounted.
  - **Upgrading the offline stack:** run `offline/setup-certs.sh --renew`, the printer probe
    (`documentation/local-mqtt-broker.md`), then `bash offline/setup-users.sh` (after the
    printer's account exists), and recreate the stack
    (`docker compose -f docker-compose_offline.yaml up -d`).
- The Home tab's **Live Console** starts collapsed; it keeps loading in the background, so it
  is current when opened ([#103]).
- **Setup -> Printer lays its cards out in two independent columns** (Reload Services, Upload
  Speed, Hotend | Printer MQTT Broker, Refresh Printer IP) with the settings snapshot full width
  below; narrow screens show one column in that order. In rows of two, a row was as tall as its
  taller card, so the grown "Refresh Printer IP" left a large gap under "Upload Speed" and
  pushed "Hotend" down ([#110]).
- **Documentation** ([#107], [#113]): `documentation/local-mqtt-broker.md` reads end to end with
  the results of the 2026-12-12 printer sessions (firmware V8111): the printer needs internet to
  finish its Wi-Fi setup in the Anker app, falls back to Anker's broker by IP (so TCP 8789 is
  redirected as well as the names), and may get a new MQTT key when it joins through the app
  (`Padding is incorrect` in the log: fetch the configuration again, then refresh the key backup
  with `config export --encrypt`); day-to-day behaviour (the watchdog's "No messages for 90 s"
  lines while the printer is off, back on the broker about 40 s after a power cycle, a host
  reboot); a troubleshooting table; the reference deployment on OctoPrint-RPi. README,
  `documentation/offline-feasibility.md` (the firmware TLS question answered), `docs/agents/`
  (`mqtt_broker` and `online` in the monitoring reference, the printer-address routes, feature
  notes) and the AGENTS.md module map (`cli/broker.py`, `libflagship/lanbroadcast.py`) follow.
  ADR 0001 records the Pi 3B web-server numbers.

### Fixed

- **The LAN search misses printers on a second network** (`pppp lan-search`, Setup's "Find
  Printer on LAN", and the reconnect fallback; [#109], [#110]). It only sent to
  `255.255.255.255`, which Linux sends out of the default-route interface alone, so a printer on
  another network of a multi-homed host (for example a Pi-hosted access point on wlan0 while the
  default route is eth0) never answered. On Linux the search now also goes to the directed
  broadcast address of every interface that is up, running and broadcast-capable (loopback and
  point-to-point links such as Tailscale excluded, at most 16), read with the standard library
  (`SIOCGIFFLAGS`, `SIOCGIFBRDADDR` on an `AF_INET` socket). Interface names come from
  `/sys/class/net` (validated with the kernel's interface-name rules), so this works inside the
  packaged systemd service too: `socket.if_nameindex()`, used only when sysfs is unavailable, is
  implemented by glibc with a netlink socket, which the unit's `RestrictAddressFamilies=AF_INET
  AF_INET6 AF_UNIX` refuses (`EAFNOSUPPORT`). The unit's address families are unchanged; a
  fallback is logged once at debug level. Other platforms keep `255.255.255.255` alone. Retries
  now broadcast again instead of going to the printer that answered the first attempt.

### Security

- The local broker never falls back to the bundled Anker certificate or to `-k`: its
  certificate is checked against the CA you configure, host name included (OPS-22), its host is
  loopback-only unless explicitly allowed (FORK-03), and ankerctl uses its own broker account
  instead of Anker credentials (see Added; [#102]).
- The offline Mosquitto stack refuses anonymous clients and TLS below 1.2, keeps each printer to
  its own topics, and holds its account files 0600 (OPS-19; see Changed; [#102], [#108]).

### Changed (internal)

- Two tests that failed now and then on the slow armv7 job no longer depend on what other
  threads do: the Apprise snapshot test records only its own `time.sleep` calls (the patch is
  process-wide, and threads left by earlier tests sleep too), and the MQTT reconnect test checks
  that each socket pair's sockets are gone by inode instead of counting every descriptor in the
  process ([#106]).
- `benchmarks/bench_web_server.py` measures the whole process tree on kernels without
  `/proc/<pid>/task/<pid>/children` (CONFIG_PROC_CHILDREN; the Raspberry Pi OS kernel lacks it).
  On the Pi it counted only gunicorn's master: 1 process and 19 MiB PSS instead of 2 and
  37 MiB ([#105]).
- Version 1.18.0 in `pyproject.toml`, `cli/version.py` and the Home Assistant app
  (`config.yaml`, the Dockerfile's `BUILD_FROM` and `BUILD_VERSION`).

[#102]: https://github.com/doublegate/ankermake-m5-protocol/pull/102
[#103]: https://github.com/doublegate/ankermake-m5-protocol/pull/103
[#105]: https://github.com/doublegate/ankermake-m5-protocol/pull/105
[#106]: https://github.com/doublegate/ankermake-m5-protocol/pull/106
[#107]: https://github.com/doublegate/ankermake-m5-protocol/pull/107
[#108]: https://github.com/doublegate/ankermake-m5-protocol/pull/108
[#109]: https://github.com/doublegate/ankermake-m5-protocol/pull/109
[#110]: https://github.com/doublegate/ankermake-m5-protocol/pull/110
[#113]: https://github.com/doublegate/ankermake-m5-protocol/pull/113

## [1.17.0] - 2026-12-12

**1.17.0, the operations and deployment release** (OctoPrint-RPi phase 7). 1.16.0 cleaned up how
the code is built; this release is about how ankerctl runs, day after day, on a small machine
such as the Raspberry Pi 3B it is deployed on:

- **A production web server with a clean shutdown.** `webserver run` serves with gunicorn (one
  process, one worker with 32 request threads) wherever gunicorn is installed, instead of Flask's
  development server; websockets and camera streams work as before. `SIGTERM` (`systemctl stop`,
  `docker stop`) now stops every service in order, the printer's PPPP session last, within 10 s,
  where it used to kill the process outright. `--server werkzeug` keeps the old server.
- **A shipped systemd unit** (`packaging/linux/`) with a graceful stop, memory and CPU limits
  sized from Raspberry Pi 3B measurements (`MemoryHigh=448M`, `MemoryMax=640M`,
  `CPUQuota=300%`, `TasksMax=256`), sandboxing and a logrotate configuration.
- **Bounded disk use.** Log files rotate themselves by size, and optional quotas cap the G-code
  archive and timelapse storage; a free-space floor (`ANKERCTL_MIN_FREE_MB`) now also stops
  timelapse frames and snapshots. Quotas are off by default, so an upgrade deletes nothing.
- **Health and metrics endpoints.** `GET /api/health/details` (JSON readiness) and `GET /metrics`
  (Prometheus text format) report services, each printer's MQTT link, print progress,
  temperatures, disk, memory and uptime, behind the API key, naming printers by index only.
- **Hash-verified installs and a non-root container.** `requirements.lock` carries sha256 hashes
  for PyPI and the piwheels wheels a 32-bit Pi installs, and every install path uses
  `pip install --require-hashes`. The Docker image starts as the `ankerctl` user; root is only a
  fallback for volumes owned by someone else (see the migration note under Security).
- **A least-privilege Home Assistant app** for the Supervisor's 2026 apps platform: no
  `full_access`, no extra capabilities, discovery on host networking without the deprecated
  multicast plugin, and a Dockerfile that sets the labels the retired builder used to add.
- **A release pipeline that checks itself.** A tag publishes only when it names
  `pyproject.toml`'s version and is on `main`, and only after tests on Python 3.13-3.15, ruff,
  mypy, the coverage floor and the lock check pass on it. Source archives hold exactly the
  tracked files, a `linux-arm64` bundle joins the native bundles, and every bundle is
  smoke-tested by starting its web server.
- **The 1.16 follow-ups:** a cyclomatic-complexity ceiling (ruff `C901`, 20) with every grade-D
  function split, type checking over all routes and the CLI, the PPPP worker split without a
  measurable cost, and fixes for two crashes on a configuration without an account.

A few defaults and answers change; they are listed under Changed and are worth reading before an
upgrade: `webserver run` now picks gunicorn, boolean variables accept `1`/`yes`/`on`,
`ANKERCTL_DEV_MODE=1` enables the Debug tab, an upload without a file name gets a 400, and the
container starts as `ankerctl` (bind mounts owned by another user need a `chown` or one start as
root).

### Security

- **The container starts as the `ankerctl` user** (T-07.3-06, SEC-15 residual): the image has
  `USER ankerctl` and creates its data directories owned by it, and the compose files drop every
  capability. Root is only a fallback for volumes owned by another UID: started as root, the
  entrypoint gives them to `ankerctl` (only entries it does not own yet, no more `chown -R` on
  every start) and drops to it with `gosu`; started as `ankerctl` on such a volume, it stops
  with instructions. **Migration:** named volumes from the compose files need nothing; a bind
  mount owned by another user needs `chown` on the host or one start with `user: "0:0"` (see
  `documentation/install-from-docker.md`).
- **Hash-verified installs** (T-07.3-05, SEC-15 residual): `requirements.lock` now carries the
  sha256 of every file PyPI has for each locked version plus the piwheels wheels a 32-bit
  Raspberry Pi installs (`scripts/lock_hashes.py`, run by `make lock` and `make lock-check`), and
  CI, the release workflow, the armv7 job and the Docker build install it with
  `pip install --require-hashes`. Install from a checkout the same way:
  `pip install --require-hashes -r requirements.lock`.
- **Home Assistant app (add-on) with least privilege** (T-07.3-03, OPS-14): no `full_access` and
  no extra capabilities (it works under the Supervisor's reduced default set without `NET_RAW`,
  `MKNOD`, `AUDIT_WRITE`, `SETFCAP`); discovery stays on host networking, independent of the
  deprecated multicast plugin; `run.sh` changes ownership only where needed and leaves
  `options.json` to root. Existing options and data are kept as they are.
- The app's Dockerfile pins its default `BUILD_FROM` to the released version (not `:latest`)
  and sets the `io.hass.*` labels the retired Home Assistant builder used to add (SEC-15
  residual, part of T-07.3-05). CI builds the app image and smoke-tests both images.
- **A warning when ankerctl is reachable without an API key** (T-07.3-02, OPS-12): listening on
  anything but loopback (the Docker image's and the add-on's `0.0.0.0` included) with no API key
  logs a startup warning. The defaults themselves change in 2.0.

### Added

- **A production web server.** `webserver run` now serves with gunicorn (one process, one worker
  with a pool of 32 request threads) wherever gunicorn is installed, which `requirements.txt` now
  does except on Windows. Websockets and camera streams work as before; the thread pool bounds
  how many connections are served at once, unlike Flask's development server. New options:
  `--server auto|gunicorn|werkzeug` (`ANKERCTL_WEB_SERVER`; `werkzeug` keeps the development
  server) and `--threads` (`ANKERCTL_WEB_THREADS`). gunicorn writes no access log; the reverse
  proxy keeps one. Decision and measurements: `docs/agents/adr/0001-production-web-server.md`;
  benchmark: `benchmarks/bench_web_server.py` (T-07.1-02, OPS-05).
- **A systemd unit and logrotate configuration** in `packaging/linux/`, with install steps:
  graceful stop (`KillSignal=SIGTERM`, `KillMode=mixed`, `TimeoutStopSec=30`), `MemoryHigh=448M`,
  `MemoryMax=640M`, `CPUQuota=300%` and `TasksMax=256` sized from the Raspberry Pi 3B
  measurements, and sandboxing (T-07.1-03, T-07.1-04, FEAT-13, OPS-18).
- **Monitoring endpoints** (T-07.2-02, FEAT-11): `GET /api/health/details` (JSON readiness:
  200 when configured and running, 503 when not configured or stopping) and `GET /metrics`
  (Prometheus text format 0.0.4) report service states, each printer's MQTT link age, print
  progress and temperatures, free disk space, memory and uptime, without `ANKERCTL_DEV_MODE`.
  Both need the API key when one is set (`X-Api-Key`, or `?apikey=` for that request only; a
  camera token does not open them) and name printers by index and disks by role, never by
  serial, address, path or file name. `GET /api/health` stays public and unchanged.
- **Bounded disk use** (T-07.2-01, OPS-06, FEAT-05). Log files in `ANKERCTL_LOG_DIR` now rotate
  by size: each is renamed to `<name>.1` at `ANKERCTL_LOG_MAX_MB` (default 10) and
  `ANKERCTL_LOG_BACKUPS` (default 4) old files are kept; `ANKERCTL_LOG_MAX_MB=0` turns it off for
  logrotate. Optional byte quotas, off by default so an upgrade deletes nothing:
  `PRINT_HISTORY_MAX_ARCHIVE_MB` removes the stored G-code of the oldest prints (their history
  entries stay; a running print's file is never removed) and `TIMELAPSE_MAX_STORAGE_MB` the
  oldest timelapse videos, frames and saved snapshots of a printer (never the newest video, the
  newest collection or a capture in progress). `TIMELAPSE_KEEP_RAW_FRAMES=false` deletes a
  print's frames once its video exists. The free-space floor the G-code archive kept (64 MB) is
  now `ANKERCTL_MIN_FREE_MB` and also stops timelapse frames, videos and saved snapshots, logged
  once until space recovers.

### Changed

- **`webserver run` uses gunicorn by default** where it is installed (Linux and macOS after
  `pip install -r requirements.txt`); Windows and bundles without gunicorn keep the development
  server, and `--server werkzeug` (`ANKERCTL_WEB_SERVER=werkzeug`) selects it anywhere. gunicorn
  runs two processes and writes no access log (see Added and the ADR).
- **Every boolean environment variable accepts the same words** (T-07.2-03, OPS-20):
  `1`/`true`/`yes`/`on` and `0`/`false`/`no`/`off`, any case. `on` used to read as false for
  `TIMELAPSE_ENABLED`, `TIMELAPSE_SAVE_PERSISTENT`, `HA_MQTT_ENABLED`, `HA_MQTT_TLS` (as a
  default), `FILAMENT_ALLOW_LEGACY_SWAP` and `ANKERCTL_ENV_OVERRIDES_CONFIG`, and
  `ANKERCTL_DEV_MODE` accepted only `true`: `ANKERCTL_DEV_MODE=1`, `yes` or `on` now enables the
  Debug tab. An unknown word still reads as false for these flags and is logged.
- Setting the Z-offset (`POST /api/printer/z-offset`, `.../nudge`) asks the printer for its
  status as soon as it starts waiting for the confirmation, not after a first half-second wait,
  so a printer that has already applied the offset is confirmed without that delay
  (T-07.6-03).
- `POST /api/files/local` refuses an upload without a usable file name with
  `400 {"error": "The upload has no file name"}` (an empty name, or one such as `..` that is
  empty once sanitized) and a request without a `file` part with
  `400 {"error": "The upload has no file"}`. Before, the first was sent to the printer as a
  file with an empty name, and the second got werkzeug's HTML error page (T-07.6-05).
- `docker-import.sh` streams the login file in as `ankerctl` and needs neither root nor
  `docker cp` in the container, nor a terminal.
- Releases (OPS-13, ARCH-04, OPS-23): a tag publishes only when it names `pyproject.toml`'s
  version and sits on `main` (a pre-release: `main` or `dev/**`), and only after the whole CI
  gate passes on it (tests on Python 3.13, 3.14 and 3.15, ruff, mypy, the coverage floor, the
  lock check). The GitHub release waits for the Docker images; the add-on manifest is bumped
  after the release. Images carry the commit in `org.opencontainers.image.revision`.
- Release source archives hold exactly the files git tracks (the `transwarp` submodule
  included) and the build fails on any compiled binary in them; they no longer include ignored
  or generated files from the build checkout.
- Native bundles: a `linux-arm64` bundle joins linux-amd64, windows-amd64 and both macOS ones,
  and each bundle's smoke test now starts its web server and fetches `/api/health`,
  `/api/version` and the main page (the old `--help` check never imported the web package).
  The bundles still do not include ffmpeg: install it separately for snapshots and timelapses.
- The release workflow runs as a dry run (nothing pushed or released) on pull requests that
  change packaging, and by hand.
- `.env.example` is regenerated from the environment-variable registry (`make env-docs`): it
  lists every variable the code reads, in English, without the unused `ANKERCTL_PRINT_CONTROLS`,
  and its test now requires the file to match the generator exactly.
- The documentation of `APPRISE_SNAPSHOT_QUALITY` no longer offers `sd`, which was never
  accepted (it used `hd`); the values are `hd` and `fhd`.

### Fixed

- A configuration without an account no longer raises `AttributeError`: `mqtt_open()` (the MQTT
  CLI commands and the web services) says the configuration has no account, and the account part
  of the configuration overview reads "(none)" (T-07.6-04).
- **SIGTERM (`systemctl stop`, `docker stop` without the image's STOPSIGNAL) stops ankerctl
  cleanly.** It used to kill the process outright, skipping the services' shutdown: the
  printer's PPPP session was left to time out and MQTT and Home Assistant were not told. Now
  SIGTERM and SIGINT stop every service (PPPP last) and close the filament store before exit,
  with either server. The shutdown is bounded to 10 s in total; a service that does not stop by
  then is named in the log instead of holding the process until it is killed (T-07.1-01, OPS-03).

### Changed (internal)

- Type checking covers the rest of the code (T-07.6-04): every Flask view in `web/routes/` and
  every CLI command in `ankerctl.py` is annotated, and `make typecheck` (mypy) now checks
  `web/routes/` and `ankerctl.py` too. `Config.account` is typed `Account | None`, which it can
  be (an empty install; a restored backup may hold printers without an account). Routes that use
  the MQTT service without a None check borrow it through `runtime.borrow_request_mqtt()`
  (unchanged behaviour: a 503 when the service is missing).
- `make lint` (ruff) now enforces a cyclomatic-complexity ceiling: rule `C901` with
  `max-complexity = 20` in `pyproject.toml`, and no per-function exemptions (T-07.6-02). The
  highest function today is at 19 (ruff's McCabe count).
- The grade-D functions in the service layer are split the same way (T-07.6-02), each pinned
  first: `HomeAssistantService.reload_config` 29 → 13, `FileTransferService.send_bytes` 28 → 14
  (traced step by step in `test_send_bytes_trace`), `lifecycle.register_services` 27 → 14,
  `TimelapseService.start_capture` 24 → 12 and `MqttQueue._update_filament_state` 22 → 12
  (radon); `web.camera.iter_mjpeg_frames` and `examples/password_hash_compare.py`'s `main`
  (ruff 21 and 47) likewise. New tests: `test_homeassistant_reload_actions`,
  `test_send_bytes_trace`, `test_filament_state_updates`, `test_timelapse_start_guards`,
  `test_register_services_paths`, `test_mjpeg_frame_reader`.
- The grade-D functions (radon complexity 21 to 29) in `cli/` and the web layer are split, each
  pinned first by characterization tests where the suite missed a path (T-07.6-02):
  `_find_time_patch` 28 → 6 (`_TimePatchScan`), `cli.backup.build_archive` 23 → 8,
  `read_archive` 23 → 4, `_config_is_well_formed` 23 → 12, `build_manual_config` 24 → 12,
  `web.auth._check_api_key` 28 → 19, `AppriseNotifier._capture_live_snapshot` 21 → 14, the home
  page view `app_root` 22 → 12, the filament swap start 21 → 19 and `/ws/ctrl` 22 → 9. The
  debug routes are defined at module level and registered from `_DEV_ROUTES` (ruff counted all
  eleven nested views against `create_blueprint`, 36). Routes, answers and log lines are
  unchanged; new tests: `test_backup_paths`, `test_auth_static_assets`, `test_home_page_context`,
  `test_notifier_printer_snapshot`, `test_filament_swap_start`, `test_ws_ctrl_messages`.
- Pinned: a clean shutdown (`ServiceManager.atexit()`, which the server runs on SIGTERM/SIGINT)
  closes the MQTT service's print history (`history.db`) before it returns, and a service restart
  keeps it open (`tests/test_mqtt_shutdown_closes_history.py`). The close itself already happened
  when the service thread ends (`MqttQueue._release_worker_resources()`); a service still stopping
  at the shutdown deadline is left to the process exit, as before, because closing the database
  under a running worker would be unsafe (T-07.1-01).
- `PPPPService.worker_run()`, the PPPP hot path tuned in 1.15.0, is split into steps
  (`_connected_api`, `_poll`, `_drain_socket`, `_dispatch_drw`, `_read_stream_head`,
  `_read_aabb_reply`): cyclomatic complexity 31 (radon) to 9, pinned first by
  `tests/test_pppp_worker_run_paths.py` (28 tests over every branch). `benchmarks/bench_pppp_hotpath.py`
  gains a `service_stream_cpu_us_per_pkt` case that streams XZYH video frames through
  `worker_run()` itself: 44.3 us per packet before and 44.7 after (median of 8 interleaved runs,
  run-to-run spread 1.8 us), the same within noise (T-07.6-01).

## [1.16.0] - 2026-12-12

**1.16.0, the code quality and structure release** (OctoPrint-RPi phase 6). Nothing here is
meant to change what ankerctl does for a user: the routes, JSON answers, environment variables,
CLI flags, configuration and database formats are the same as in 1.15.0, and every refactor was
pinned by tests before it moved code. What changed is how the code is laid out and how it is
kept honest:

- **The web server is split up.** `web/__init__.py` went from about 7,200 lines to 275: it now
  only creates and configures the Flask app, registers eleven blueprints
  (`web/routes/{camera,config,debug,files,filaments,history,printer,settings,timelapse,ws}.py`
  plus `auth`) and starts the server. Shared runtime state lives in `web/runtime.py`, request
  authentication in `web/auth.py`, synchronous MQTT work in a service layer
  (`web/printer_ops.py`), and no module in `web/` imports another in a cycle. A route
  inventory test pins every URL rule and the order of the security hooks.
- **The web UI's JavaScript is in ES modules.** The 7,400-line `static/ankersrv.js` became
  `static/js/main.js`, six core modules and one module per tab, loaded natively without a build
  step, and every request goes through one fetch helper (`apiFetch()`).
- **Lint, coverage and types are gates.** ruff went from 589 findings and 85 unformatted files
  to zero and is a blocking CI job (`make lint`); statement coverage rose from 81% to 85% with
  an 83% floor in CI (`make coverage`); mypy checks the annotated public interfaces of `cli/`,
  `libflagship/` and `web/` (`make typecheck`).
- **One registry of environment variables.** `cli/env_registry.py` names all 76 variables
  ankerctl reads, generates their documentation, and a test fails when code and registry
  disagree; every variable is parsed by one typed reader (`cli/env.py`).
- **Less duplicated and less hidden code.** `PrintHistory` and `FilamentStore` share one SQLite
  base class, the three camera snapshot paths share `web/snapshot.py`, the complexity hot spots
  (the 108-branch MQTT notification handler among them) are split into small handlers, no broad
  exception handler swallows an error silently any more (44 fixed), every module logs through
  its own named logger, MQTT command types are named from the protocol specification, and dead
  code and tracked Windows build outputs are gone.

The suite grew from 1,727 to 2,241 tests. A few small fixes and visible differences came out
of the work; they are listed first below.

### Fixed

- A NaN or infinite progress value from the printer no longer raises in MQTT message
  handling (`int(nan)` / `int(inf)`): it reads as unknown, like any other unusable progress
  value, and a non-finite progress scale is ignored. Temperatures got the same guard.
- Timelapse snapshots now reach the web server on the port it was started with
  (`webserver run --port`): they read only `FLASK_PORT` and fell back to 4470, unlike the
  snapshot button and the Apprise snapshots (T-06.2-03, QUAL-05).
- `cli.model.Serialize` reads field types through `typing.get_type_hints()`, so a model module
  with postponed annotations (`from __future__ import annotations`) still converts its `bytes`
  and `datetime` fields; they were silently passed through unconverted before (T-06.5-05).
- The example scripts in `examples/` close the files they open, set a timeout on their HTTP
  requests and catch the exceptions they expect instead of a bare `except:` (T-06.5-07).
- The `.env.example` template generated from the variable registry fails closed: the API key
  gets a placeholder that ankerctl rejects, so a copied template with `FLASK_HOST=0.0.0.0` no
  longer starts a LAN-reachable server without authentication (T-06.5-04). The committed
  `.env.example` is regenerated by the maintainer.

### Changed

Small differences a user or an integrator can see; everything else is internal.

- Boolean environment variables ignore surrounding whitespace everywhere (a padded `" true"`
  was read as false by some flags), and a value a flag does not recognise is logged once, for
  example `ANKERCTL_DEV_MODE=1`, which stays off because that variable accepts only `true`. An
  invalid `FLASK_PERMANENT_SESSION_LIFETIME` logs the shared reader's warning instead of its
  own (T-06.3-02).
- In `ankerctl.log`, records from nine modules carry their module name (for example
  `cli.config`, `libflagship.ppppapi`) instead of `root`, and the service framework's records
  (`web.lib.service`) also appear in `web.log`. Console output, the `-q`/`-v` levels and the
  web console are unchanged (T-06.3-03).
- `ankerctl mqtt monitor` labels the command types 1057, 1085 and 1086 by name
  (`ZZ_MQTT_CMD_STOP_COMPLETE`, `ZZ_MQTT_CMD_FILAMENT_RUNOUT`,
  `ZZ_MQTT_CMD_FILAMENT_RUNOUT_CLEAR`) instead of `unknown`, and `mqtt send` accepts those names
  (T-06.5-01).
- Tracebacks of errors re-raised inside an `except` block now say "The above exception was the
  direct cause" (`raise ... from exc`); the messages are unchanged (T-06.5-07).
- Flask endpoint names carry their blueprint prefix (`config.`, `printer.`, `files.`, ...).
  URLs are unchanged; only code calling `url_for()` with the old bare names is affected
  (T-06.1-01).

### Changed (internal)

- Type annotations for the public interfaces (T-06.5-05, QUAL-12): every public function and
  method in `cli/`, the hand-written `libflagship/` modules and `web/` (services, stores, the
  service framework and helpers; not yet the Flask views in `web/routes/` or the CLI commands in
  `ankerctl.py`) is annotated, 488 of 488, up from 17 of 606 counted over the whole tree.
  `make typecheck` runs mypy 2.4.1 (pinned in `requirements-dev.txt`, `[tool.mypy]` in
  `pyproject.toml`) over that scope, and the new CI job "Type check (mypy)" runs it as a blocking
  gate. `cli.model.Serialize` reads field types through `typing.get_type_hints()` instead of
  `Field.type`, so a model with postponed annotations still converts `bytes` and `datetime`
  fields (they were silently passed through before). No behaviour change otherwise.
- One list of environment variables (T-06.5-04, ARCH-07): `cli/env_registry.py` names every
  variable ankerctl reads (76) with its section, default and description, and
  `scripts/gen_env_docs.py` (`make env-docs`) generates the reference in
  `docs/agents/configuration.md`, the README's table of common settings and `.env.example`
  from it. `tests/test_env_registry.py` scans `ankerctl.py`, `cli/`, `web/` and `libflagship/`
  and fails when the code reads a variable the registry lacks, when a registered variable is no
  longer read, when a generated document is stale, or when the HA add-on or a compose file sets
  an unknown variable. The reference gains the eight variables it lacked
  (`FLASK_PERMANENT_SESSION_LIFETIME`, `FLASK_SESSION_COOKIE_SECURE`, `SESSION_COOKIE_SECURE`,
  `HA_MQTT_TLS`, `HA_MQTT_CA_CERT`, `FILAMENT_SWAP_HOME_SETTLE_S`, `ANKERCTL_BACKUP_PASSPHRASE`,
  `LOCALAPPDATA`), and the README no longer calls `.env.example` the authoritative list.
  `.env.example` itself is regenerated by the maintainer (agents may not write env files).
- Stale working documents removed and the release manifests checked (T-06.5-04; ARCH-09,
  QUAL-14): `CODE_REVIEW_REPORT.md`, `PROGRESS.md`, `IMPLEMENTATION_PLAN.md`,
  `documentation/PROGRESS.md`, `documentation/APPRISE_{INTEGRATION_PLAN,PROGRESS,TASKS}.md`,
  `documentation/SECURITY_{AUDIT,IMPLEMENTATION_PLAN}.md` and the German `ankerctl-plugin/`
  contradicted the current code; `docs/history/removed-working-docs.md` lists them and where
  their last version is. `documentation/MQTT_COMMANDS.md` lists the notification types the code
  handles (1005, 1021, 1023, 1057, 1085, 1086) and no longer derives print progress from ct=1052,
  and `docs/agents/features.md` gives the per-printer bed-leveling file name.
  `tests/test_release_manifests.py` fails when `pyproject.toml`, `hassio-addon/config.yaml` and
  the newest `CHANGELOG.md` release disagree or the changelog's releases are out of order. No
  German remains outside `.env.example`, which is regenerated in English from the variable
  registry.
- MQTT command types are named from the specification everywhere (T-06.5-01, ARCH-06). The three
  types the fork handles but the catalog lacked are in `specification/mqtt.stf` (and so in
  `libflagship.mqtt.MqttMsgType`): `ZZ_MQTT_CMD_STOP_COMPLETE` (1057),
  `ZZ_MQTT_CMD_FILAMENT_RUNOUT` (1085) and `ZZ_MQTT_CMD_FILAMENT_RUNOUT_CLEAR` (1086). The MQTT
  service and the web UI compare `commandType` against those names instead of bare numbers: the
  transwarp JS template now generates the ES module `static/js/core/mqtt-msg-type.js`, which the
  Home tab imports, and the never-loaded `static/libflagship.js` is gone.
  `tests/test_command_type_names.py` cross-checks the spec, the Python enum and the JS module and
  fails on a numeric comparison. Only visible difference: `ankerctl mqtt monitor` labels those
  three types by name instead of `unknown`, and `mqtt send` accepts the three names.
- Dead code and tracked build artifacts are gone (T-06.5-02, T-06.5-03; ARCH-08, ARCH-10,
  QUAL-13, QUAL-15). Removed without callers anywhere (code, tests, templates, the HA add-on):
  `cli.mqtt.mqtt_query`, `libflagship.notifications.events.is_known_event`,
  `web.runtime._camera_feature_available` and `_stop_switchable_services`,
  `web.filament_swap._send_filament_service_gcode`, and the front-end `getPercentage()` and
  `dbgRefreshBedLevel()` (its Debug-tab elements were gone). The `unittest.TestCase` embedded in
  `libflagship/cyclic.py` moved to `tests/test_cyclic_and_channel_locking.py`, so it now runs.
  `PacketWriter` (`--pppp-dump`) is a context manager, the Apprise attachment upload releases its
  handles and temporary files through one `contextlib.ExitStack`, the never-sent
  `PktSessionReady` reply is no longer built on every session-ready report, and the last
  out-of-order import (`cli/config.py`) moved to the top. The Windows build outputs of
  `examples/ankernet_probe.cpp` (`ankernet_probe.obj`, `examples/ankernet_probe.{exe,exp,lib}`,
  about 1.4 MB that shipped in every source archive) are no longer tracked; `.gitignore` covers
  MSVC outputs and `tests/test_repo_hygiene.py` keeps build outputs and scratch directories out
  of git. `AnkerHTTPHubApiV1`/`V2` stay as public `libflagship` API. No behaviour change.
- One typed environment parser (T-06.3-02, QUAL-07): `cli/env.py` gains `env_bool`,
  `env_choice`, `env_path` and `env_str` beside `env_int`/`env_float`, and every variable
  parsed in `ankerctl.py`, `cli/` and `web/` goes through them (25 sites: the config-default
  flags in `cli/model.py`, `ANKERCTL_DEV_MODE` in two places, the proxy and cookie flags and
  the session lifetime in `web/__init__.py`, the `HA_MQTT_TLS` override, the timelapse preset
  and captures directory, the upload rate, the log directory, and the duplicate
  `web.runtime._env_int` wrapper). Names, defaults and accepted values are unchanged and
  pinned per variable by `tests/test_env_variables.py`. Two visible differences: boolean
  values are read with surrounding whitespace ignored everywhere (a padded `" true"` was false
  for some flags), and a value a flag does not recognise is now logged once (for example
  `ANKERCTL_DEV_MODE=1`, which stays off: that variable accepts only `true`). An invalid
  `FLASK_PERMANENT_SESSION_LIFETIME` logs the shared reader's warning instead of its own.
- Every module logs through its own named logger (T-06.3-03, QUAL-09): the nine modules that
  logged through the root logger (`cli/config.py`, `cli/model.py`, `cli/pppp.py`,
  `cli/util.py`, `libflagship/httpapi.py`, `libflagship/mqttapi.py`,
  `libflagship/notifications/apprise_client.py`, `libflagship/ppppapi.py`,
  `web/lib/service.py`) use `logging.getLogger(__name__)`, and the deprecated `log.warn()` is
  gone. Console output, the `-q`/`-v` levels and the web console buffer are unchanged; in
  `ankerctl.log` those records now carry their module name instead of `root`, and the service
  framework's records (`web.lib.service`) also appear in `web.log`. ruff's `LOG015` is no
  longer ignored.
- No broad exception handler swallows an error silently any more (T-06.3-01, QUAL-06): the
  44 sites that caught `Exception` (or used `contextlib.suppress(Exception)`) without
  re-raising, logging or passing the error on now catch the narrow exception they expect
  (`OSError` from closing a socket, `ValueError` from parsing, `sqlite3.Error` from closing a
  connection, `AttributeError` for best-effort attribute updates) or log it at debug level
  (warning when an upload's G-code cannot be scanned for the print-time marker).
  `tests/test_no_silent_exception_swallowing.py` keeps it that way, and ruff's `S110`/`S112`
  are no longer ignored. No behaviour change otherwise.
- One module for local camera snapshots (T-06.2-03, QUAL-05): `web/snapshot.py` builds the
  ffmpeg capture against the local `/video` route (host and port, temp file, a fresh
  single-use internal token per ffmpeg run) for the snapshot route, the Apprise notifier and
  the timelapse, which each carried a copy; `web.camera.mjpeg_part()` frames the MJPEG parts
  of both `/api/camera/stream` sources. Timeouts, frame waits, the shared MJPEG transcoder and
  the token handling are unchanged.
- The cyclomatic-complexity hot spots are split (T-06.2-01, QUAL-03), each pinned first by
  characterization tests recorded from the unsplit code: `MqttQueue._handle_notification`
  (complexity 108) dispatches by command type to one handler per message and per ct=1000 state
  value, with one `_record_completed_print()` for the three completion paths (each keeps its
  order of steps); `MqttQueue._forward_to_ha` (30) uses one reader per command type; the
  `/ws/pppp-state` loop (40) moves its badge logic into `_PpppStateView`; and
  `VideoQueue.worker_run` (31) splits into PPPP attach, late live-view start and stall watch.
  No behaviour change.
- `PrintHistory` and `FilamentStore` share one SQLite store base class (T-06.2-02, QUAL-04):
  `web/lib/sqlite_store.py` (`SqliteStore`) owns the connection (WAL, pragmas), the locked
  `_connect()`, `close()`, corruption quarantine, `reinit_schema()` and the degraded in-memory
  mode, so a fix can no longer reach only one store (as BUG-06 did). Each store keeps its
  schema, migrations (history schema 3) and log messages. No behaviour change; new tests pin
  the shared plumbing for both stores.
- CI: the armv7 job runs on pull requests only when `requirements*.txt`, `requirements.lock`,
  `pyproject.toml`, the Dockerfile or its workflow change; every merge to `main` or `dev/**`,
  the weekly schedule and manual runs still run it.
- The last routes leave `web/__init__.py` (T-06.1-01, ARCH-03, QUAL-02): the page, health,
  version, printer list, LAN search and switch, config upload, slicer import, login, manual
  setup, encrypted export and import, upload rate and server reload move into blueprint
  `config` (`web/routes/config.py`, with the reload-URL and version template context
  processors); `register_services` and `_reinit_databases` move into `web/lifecycle.py`.
  `web/__init__.py` now only creates and configures the app, registers the blueprints and
  starts the server (7,187 lines before the split, about 320 now), and no module in `web/`
  imports another in a cycle any more. Pure move; endpoint names gain the `config.` prefix and
  every `url_for()` caller and the setup page template follow.
- The WebSocket routes move into blueprint `ws` (`web/routes/ws.py`, T-06.1-01): `/ws/mqtt`,
  `/ws/video`, `/ws/pppp-state` with the shared PPPP probe scheduler, `/ws/upload` and
  `/ws/ctrl`, registered through flask_sock on the blueprint. Pure move; the ping interval
  (`SOCK_SERVER_OPTIONS`) and the authentication before the upgrade are unchanged. Endpoint
  names gain the `ws.` prefix.
- The settings routes move into blueprint `settings` (`web/routes/settings.py`, T-06.1-01):
  notifications and the test message, camera, timelapse, MQTT and Home Assistant, filament
  service and its advanced command file, the Windows launcher, with the secret masking and
  destination checks they use. Pure move; endpoint names gain the `settings.` prefix. Two
  tests that replaced `AppriseClient` with `raising=False` patched a name the route no longer
  reads; they now patch `web.routes.settings` and fail loudly if it moves again.
- The filament routes move into blueprint `filaments` (`web/routes/filaments.py`, T-06.1-01):
  profiles (list, create, update, delete, duplicate, apply) and the filament service (preheat,
  move, guided swap start, confirm, cancel). The filament service machinery (settings
  normalisation, the advanced swap command config, hotend limits, the swap state registry and
  the background unload/load workers with their heat, motion and homing waits) moves into
  `web/filament_swap.py`. Pure move; endpoint names gain the `filaments.` prefix.
- The print history and timelapse routes move into blueprints `history` and `timelapse`
  (`web/routes/history.py`, `web/routes/timelapse.py`, T-06.1-01). Pure move; endpoint names
  gain the blueprint prefix and the history thumbnail `url_for()` call follows.
- The camera routes move into blueprint `camera` (`web/routes/camera.py`, T-06.1-01): `/video`,
  `/api/camera/frame`, `/api/camera/stream` and `/api/snapshot` with their camera selection and
  capture helpers. `_local_web_host_port` and the stream queue sizes move into `web/runtime.py`,
  so the notification service no longer imports the `web` package. Pure move; endpoint names
  gain the `camera.` prefix (no `url_for()` caller used them).
- The file routes move into blueprint `files` (`web/routes/files.py`, T-06.1-01): the
  OctoPrint-compatible upload `/api/files/local`, the printer storage list and thumbnails, and
  printing a stored file. The preview image proxy (size and type checks, remembered gone
  previews) moves into `web/previews.py`, shared with the history routes. Pure move; endpoint
  names gain the `files.` prefix and the one `url_for()` caller follows.
- The printer control and status routes move into blueprint `printer` (`web/routes/printer.py`,
  T-06.1-01): G-code console and its while-printing guard, home, control, auto-level, MQTT
  reconnect, Z-offset, bed leveling, settings summary, runtime state, alerts and the
  OctoPrint-compatible `/api/printer` and `/api/job`. Pure move; endpoint names gain the
  `printer.` prefix (no `url_for()` caller used them).
- Route handlers no longer do synchronous MQTT work themselves (T-06.1-02, ARCH-02): the one-shot
  printer queries (bed leveling grid via M420 V, storage file list, the M115/M503/... reports,
  the settings summary) and the Z-offset helpers move verbatim into `web/printer_ops.py`, the
  service layer the handlers call; every short-lived MQTT client there is disconnected in a
  `finally`. `tests/test_service_layer_boundary.py` keeps `mqtt_open` and friends out of
  `web/__init__.py` and `web/routes/`. Timings and responses are unchanged.
- The console log and debug routes move into blueprint `debug` (`web/routes/debug.py`,
  T-06.1-01); `create_blueprint()` adds the `/api/debug/*` routes only with
  `ANKERCTL_DEV_MODE=true`, read when `web` is imported, as before. The log buffers move into
  `web/logbuffers.py`, `_internal_error` into `web/util.py`. Pure move; endpoint names gain the
  `debug.` prefix (no `url_for()` caller used them).
- `web/auth.py` (T-06.1-01) holds request authentication as blueprint `auth`: the API key,
  browser sessions and the key-failure lockout, the internal video tokens and the camera token,
  websocket authentication, the Host and Origin checks, the printer guards and the security
  headers. The blueprint has no routes; it registers the same app-wide hooks, which
  `web/__init__.py` orders exactly as before (origin check, API key, printer guards, Host check;
  pinned by the route inventory). Pure move.
- `web/runtime.py` (T-06.1-01, ARCH-03) holds the shared runtime state that services and routes
  need: the Flask app (bound by `web/__init__.py`), per-printer service names and accessors
  (`borrow_mqtt`, `get_video_service`, `set_printer_light_state`, ...), printer selection and the
  ffmpeg lookup. It imports nothing from `web/__init__.py`, so the MQTT, PPPP, video, file
  transfer, timelapse and Home Assistant services no longer import the `web` package for the
  app or these helpers (their import cycles and lazy `import web` work-arounds are gone).
  Pure move: behaviour, log messages and timings are unchanged.
- A route inventory test (T-06.1-01) pins every URL rule (path, endpoint, methods, websocket
  flag) and the order of the app-wide request hooks in `tests/data/route_inventory.json`, plus
  the routes dev mode adds, so splitting `web/__init__.py` into blueprints cannot drop or
  reorder a route or a security check unnoticed.
- ruff is a blocking gate (T-06.5-07): with no findings left, `make lint` (`ruff check .` and
  `ruff format --check .`) replaces the ratchet in CI (job **Lint (ruff)**), and
  `scripts/ruff_ratchet.py`, its test and `ruff-baseline.json` are removed.
- The last ruff findings are resolved (T-06.5-07): exceptions re-raised inside `except` blocks
  chain their cause (`raise ... from exc`, B904; messages are unchanged, tracebacks now say "direct
  cause"), long strings are split, `is` replaces `==` for type checks, the example scripts set
  request timeouts and catch specific exceptions. Deliberate patterns carry a reasoned `noqa`:
  SQL built from allowlisted column names with bound values (S608), `0.0.0.0` compared or written
  into a packet rather than bound (S104), argument-list subprocess calls (S603), printer-side
  `/tmp/udisk/` paths (S108), checked URLs (S310). Tests may use `0.0.0.0`, md5 and subprocess
  freely (per-file ignores). Ruff baseline 98 → 0 findings.
- ruff's simplification rules are clean (T-06.5-07): `contextlib.suppress` instead of
  `try`/`except`/`pass` (SIM105), conditional expressions (SIM108), merged `if` and `with`
  statements (SIM102, SIM117), `with` for temporary files (SIM115). File objects that must outlive
  their block (open attachments for the Apprise upload, the packet dump file) keep a reasoned
  `noqa`. Ruff baseline 179 → 98 findings.
- Imports sit at the top of each module and unused names are gone (T-06.5-07): late imports
  were moved above the logger and constant definitions that preceded them (E402), dead
  assignments and unused loop variables removed (F841, RUF059, B007), ambiguous `l` names renamed
  (E741). The service modules imported at the end of `web/__init__.py` (a circular import) and
  the benchmark's `sys.path` set-up keep their order with a reasoned `noqa`. Ruff baseline 280 →
  179 findings.
- ruff's safe autofixes applied (T-06.5-07): import order (I001), `datetime.UTC`, `OSError` for
  its aliases, f-strings without placeholders, unused `noqa` comments and similar. No behaviour
  change. Ruff baseline 441 → 280 findings.
- The hand-written code is formatted with `ruff format` (T-06.5-07): 91 files, formatting only.
  `.git-blame-ignore-revs` lists that commit so `git blame` can skip it (see
  `docs/agents/development.md`). The ruff baseline drops from 589 findings and 85 unformatted
  files to 441 findings and none.
- Generated protocol modules stay out of ruff (T-06.5-06, QUAL-16): `libflagship/amtypes.py`,
  `mqtt.py` and `pppp.py` are excluded from lint and format because `ruff format` would make them
  differ from `make update` output and their findings (mostly F405 from the templates'
  `from .amtypes import *`) belong to the templates. A test now fails when a generated module is
  missing from `[tool.ruff] extend-exclude` or the list names a file that is no longer generated.
- CI enforces a statement-coverage floor (T-06.4-03): a **Coverage floor** job runs
  `make coverage` (coverage 7.18.0, pinned in `requirements-dev.txt`) on Python 3.13 and fails
  below 83%, the total measured when it was set.
- Tests for the protocol and notification paths (T-06.4-01): two PPPP sessions over loopback
  UDP, the MQTT client and service against an in-memory broker with encrypted printer packets,
  Apprise delivery against a local HTTP server, and print history and filament store state
  transitions. The 15 skipped security placeholders became three real tests or were removed
  with the place each behaviour is tested. Statement coverage 81% → 84%.
- `docs/agents/development.md` describes running the suite with coverage; `.gitignore`
  ignores coverage artifacts.
- Test suite hygiene (T-06.4-02): the mock-only SQL-injection test now uses a real store, twelve
  placeholder tests are gone, `web` is reloaded twice per run instead of twelve times, and
  polling waits run on a `fake_clock` fixture or events instead of fixed sleeps. The suite runs
  in 44 s instead of 61 s.
- The web UI's JavaScript is split into ES modules (T-06.1-03): the 7,400-line
  `static/ankersrv.js` becomes `static/js/main.js` (loaded with `<script type="module">`, no
  build step), `static/js/core/` (formatting helpers, flash messages, `AutoWebSocket`, printer
  selection) and one module per tab in `static/js/tabs/`. The code moved unchanged; what ran in
  the old file's DOM-ready callback is each module's `init()`, called by `main.js` on DOM ready.
  The front-end tests import the modules in node instead of cutting functions out of one file,
  and two new tests check that every import resolves and every `init()` runs once.
- One fetch wrapper for the web UI (T-06.1-04, QUAL-08): every request goes through
  `apiFetch()` in `static/js/core/http.js`, which encodes JSON bodies, reads the answer once
  (JSON, text, Blob or unread; `strict` keeps the call sites that treated a non-JSON answer as
  a failure) and returns the error message to show (the server's `error`, else
  `HTTP <status>`). The 61 call sites keep their messages, methods, headers, bodies and
  parsing; a test fails on any other `fetch()` call.

## [1.15.0] - 2026-12-11

**1.15.0, the performance release** (OctoPrint-RPi phase 5). It contains everything in
1.15.0-rc.1 (below) and 1.14.0, plus the footer change in this section.

- PPPP packet handling costs half the CPU, and a stalled transfer no longer sends a burst of
  retransmissions when it recovers (on the Pi 3B: 510 → 250 µs of CPU per 720p packet; a 50 MiB
  backlog drains in 3.7 s instead of 16.3 s, with 51,200 packets on the wire instead of 793,984).
- Print history pages take constant time (schema version 3, migrated automatically; 64 → 6.3 ms
  for page 3 of 5,000 rows on the Pi), and settings requests no longer read the configuration.
- One camera transcode per stream for every viewer; timelapse assembly with x264 `veryfast` on
  2 threads, configurable.
- The page waits out a reconnect back-off (`Retry-After`), and a failed slicer upload releases
  its memory at once.

Released on the Pi 3B benchmarks and the 1.14.0 print day: the maintainer waived the printer-on
staging run for this release, so the printer-on comparison with 1.14.0 (camera CPU, timelapse
assembly, SD writes) is still to be measured.

### Changed

- **The web footer shows the release.** It reads "ankerctl v1.15.0 — Copyright ©2026 —
  DoubleGate" (the version spelled as the release tag: a release candidate shows as
  `v1.15.0-rc.1`), with "ankerctl" linking to this repository, above the credit to the original
  Ankermgmt team. The version lives in `cli/version.py` as well as `pyproject.toml`, because the
  Docker image and the native bundles do not ship `pyproject.toml`; a test fails if the two
  disagree.

## [1.15.0-rc.1] - 2026-12-09

First release candidate of 1.15.0, the performance release (OctoPrint-RPi phase 5), on top of
1.14.0-rc.1. Measured on the reference Raspberry Pi 3B against 1.14.0-rc.1: PPPP packet handling
about 2x cheaper (a 50 MiB backlog drains 4.4x faster), history pages 8 to 10x faster at 5,000
rows and no longer growing with the history, and no configuration file read per web request.
A pre-release: 1.15.0 follows 1.14.0.

### Changed

- **One camera transcode per stream, shared by every viewer** (T-05.4-02). `/api/camera/stream`
  used to start its own ffmpeg H.264 -> MJPEG transcode for each client (Home Assistant, Frigate
  and a browser cost three on a Pi). Viewers of the same camera and settings now share one, which
  stops 5 s after the last viewer leaves; a slow viewer skips frames instead of falling behind.
- **Timelapse videos on a Pi** (T-05.4-03): assembled with x264's `veryfast` preset on 2 threads
  with a 600 s timeout (was `medium` on every core with 120 s, which a long print could exceed on
  a Pi 3B). New `TIMELAPSE_FFMPEG_PRESET`, `TIMELAPSE_FFMPEG_THREADS` and
  `TIMELAPSE_ASSEMBLY_TIMEOUT_SEC` override them.
- **No timer wake-ups for stopped services** (T-05.4-01): they sleep until started instead of
  waking ten times a second each; the PPPP loop cannot spin a core if its socket stops blocking.
- **Faster print history** (T-05.3-01, T-05.3-02). A history page checks each archive with one
  `lstat()` instead of four `realpath()` calls and two `exists()`, and reads one printer's rows in
  order from a new `(printer_index, id)` index (schema version 3) instead of sorting every matching
  row; `idx_task_id`, redundant with the task/printer index, is dropped. Pruning finds the cut-off
  with one index seek, and a print start skips its prune while another one runs. Measured with
  `benchmarks/bench_history.py`: a page 1.2 -> 0.30 ms at 500 rows and 2.4 -> 0.32 ms at 5,000
  (no longer growing with the history), a no-op prune 10.6 -> 6.8 ms at 5,000 rows. Writes per
  print grow slightly (33 -> 37 KiB of WAL).
- **Lighter web requests** (T-05.2-01..04). The configuration is parsed once per change of
  `default.json` and copied out per caller, so steady-state requests no longer read it (were 1-2
  reads each); config-reading routes are 1.3-1.55x faster (`benchmarks/bench_web_requests.py`).
  Console-log and alert polls take only the new entries: an idle poll of a full 2,000-line log
  50 -> 1 µs. ffmpeg is looked up once instead of on every page load and camera request (a missing
  ffmpeg is looked up again after a minute). CLI commands no longer import Flask (about 44 ms).
  In the browser, background tabs stop polling the Pi (about one request a second each) and
  refresh as soon as they are shown again; the temperature chart redraws only for new samples.
  While the printer connection waits out a reconnect back-off, the page polls printer state only
  when the server's `Retry-After` says to (a 5-minute back-off cost about 60 polls); the
  Reconnect button polls again at once.
- **PPPP packet handling costs half the CPU** (T-05.1-01, T-05.1-02). Sending no longer
  re-parses every outgoing packet, and packets are formatted for the log only when DEBUG is
  on. Idle channels skip their lock and clock on every poll. Channel queues use a deque and a
  heap instead of `list.pop(0)` and re-sorting. Measured with `benchmarks/bench_pppp_hotpath.py`
  on a workstation: a simulated 720p stream 35.9 -> 17.7 µs of CPU per packet, `send` 12.9 ->
  5.1 µs, `recv` 8.7 -> 4.8 µs, idle poll 8.1 -> 2.8 µs, draining a 50 MiB backlog 489 -> 201 ms.

### Fixed

- **A restore can no longer hang.** Restoring a backup into a database another connection is
  reading (rollback-journal mode) made SQLite's backup retry forever, holding the backup lock
  so that later exports, restores and manual saves waited too. The copy now gives up after the
  same 10 s as the lock check before it, with "database is locked", and leaves the database
  as it was.
- **A redirected Apprise notification is not reported as sent.** Redirects are not followed
  (SSRF hardening, 1.12.0), but the HTTP library counts a 3xx as success: such notifications
  were reported as delivered, and a redirected attachment was attached as its redirect page.
  Both now fail with "redirect not followed".
- A directory whose name matches a history entry's archive no longer counts as a reprintable
  archive; only a regular file does.
- **A failed slicer upload releases its memory at once** (T-05.2-05). When the printer could
  not be reached, the upload route kept the error, and through it the whole uploaded file, until
  the next garbage-collection pass (measured on a Pi: ~45 MB after a 45 MiB upload). The error is
  now answered outside the exception handler; a 20 MB test upload leaves 0.4 MB behind instead of
  21 MB.
- **No retransmission burst after a stall.** When packets were overdue by several intervals,
  one poll resent each of them repeatedly (about 20 times after a 10 s stall), because a resent
  packet was rescheduled from its old deadline. Each due packet now goes out once per poll and
  is due again one interval later.

## [1.14.0] - 2026-12-11

**1.14.0, the modernization release** (OctoPrint-RPi phase 4). It contains everything in
1.14.0-rc.1 (below) and 1.13.3, plus the two fixes in this section.

- **Breaking: Python 3.13 or newer is required** (was 3.10). CI tests 3.13, 3.14 and 3.15, and
  an armv7 job installs the locked dependencies on the Raspberry Pi's architecture.
- Every dependency is pinned with hashes in `requirements.lock`; paho-mqtt 2.2.0 with its
  version 2 callback API; front-end libraries on stable releases; the container builds on
  `python:3.13` over Debian 13 and runs hardened.
- Security: a kept secret stays with its destination (changing the Apprise, Home Assistant MQTT
  or Home Assistant URL target needs the secret again), and internal video tokens are single-use.
- Audit findings BUG-19 (unsafe media file names) and BUG-21 (history and filament stores on an
  unwritable disk) fixed, with the sprint 2.9 follow-ups.

Validated on the reference Raspberry Pi 3B (Raspberry Pi OS trixie, Python 3.13.5): a soak from
2026-12-08 with no errors and no restarts, and a print day on 2026-12-11 (live status, camera,
light, snapshot, 20 and 50 MiB slicer uploads, upload and print, history, timelapse). No code
change came out of the print day; the one blocker it found was in the deployment's firewall
rule (OctoPrint-RPi).

### Fixed

- **A restore can no longer hang.** Restoring a backup into a database another connection is
  reading (rollback-journal mode) made SQLite's backup retry forever, holding the backup lock
  so that later exports, restores and manual saves waited too. The copy now gives up after the
  same 10 s as the lock check before it, with "database is locked", and leaves the database
  as it was.
- **A redirected Apprise notification is not reported as sent.** Redirects are not followed
  (SSRF hardening, 1.12.0), but the HTTP library counts a 3xx as success: such notifications
  were reported as delivered, and a redirected attachment was attached as its redirect page.
  Both now fail with "redirect not followed".

## [1.14.0-rc.1] - 2026-12-08

First release candidate of 1.14.0, the modernization release (OctoPrint-RPi phase 4): Python
3.13 or newer, every dependency locked and tested on the Raspberry Pi's armv7, front-end
libraries on stable releases, a hardened container, and the audit findings BUG-19 and BUG-21.
It contains everything in 1.13.3. A pre-release: staged on the reference Pi before 1.14.0.

### Security

- **A kept secret stays with its destination.** Changing the Apprise server, the Home
  Assistant MQTT host or port, or the Home Assistant URL now needs the matching secret entered
  again; before, posting the masked value kept the stored secret and sent it to the new host.
- **Internal video tokens are single-use.** The token internal ffmpeg readers send to `/video`
  is visible in their command line; each reader now gets its own token, spent by its one
  connection and expiring after 60 s, instead of one token for the life of ankerctl. Each
  snapshot attempt gets a fresh one, and the log redactor replaces any
  `X-Ankerctl-Internal-Video` header value.

### Changed

- This line now contains 1.12.0 and 1.13.0 (merged from `main`). The merge keeps the ruff
  ratchet clean (new files formatted, reasoned `noqa` for deliberate patterns, baseline 612 to
  609) and pins `docker/login-action` 4.8.0 by commit SHA. A test that upstream's label fix
  had added under an existing name, hiding the original (and its catalog check), is removed.
- paho-mqtt 2.2.0 with its callback API version 2 for the printer and Home Assistant MQTT
  clients (the version 1 API is deprecated); connection failures now name the MQTT reason
  (for example "Not authorized") instead of a bare number.
- **Breaking: Python 3.13 or newer is required** (was 3.10). CI tests 3.13, 3.14 and 3.15;
  `ankerctl.py` refuses older interpreters with a clear message. Upgrade path: Debian 13
  (trixie), Ubuntu 25.04 and Fedora 41 ship 3.13; elsewhere install it with uv or pyenv. The
  Docker image now builds and runs on `python:3.13` over Debian 13 (was 3.11 over Debian 11
  for the build stage), with ffmpeg 7.1.
- Dependencies: pip 26.3, pycryptodomex 3.24.2, click 8.5.1, platformdirs 4.14.9 (needs
  3.11+, the reason it was held back), setuptools 84.2.1, pytest 9.2.0. `user-agents` is
  removed: nothing used it any more.
- CI (sprint 4.2): an **armv7** job installs `requirements.lock` with prebuilt wheels only
  (piwheels, then PyPI) in `python:3.13-slim-trixie` under QEMU and runs the tests, on pushes,
  pull requests and weekly, so a missing wheel for the Raspberry Pi shows up before deployment.
  ruff is configured in `pyproject.toml` and enforced by a ratchet (`scripts/ruff_ratchet.py`,
  `ruff-baseline.json`): no new findings and no newly unformatted files, while the existing ones
  may only go down. Every GitHub Action is pinned to a commit SHA (version in a comment), and
  Dependabot also watches the Docker base images. Dependabot cannot regenerate
  `requirements.lock`: after its pip updates, run `make lock`.
- Container (sprint 4.3): a `.dockerignore` allowlist keeps everything but the copied sources out
  of the build context (a local `.env` with secrets included); base images are pinned by digest;
  the build applies Debian security updates and installs `requirements.lock` into a virtualenv,
  shipping neither pip nor setuptools; the entrypoint also gives the config volume to the
  `ankerctl` user (a bind mount owned by another UID could not be written); both compose files
  build `ankerctl:local` from the checkout (they named upstream's image) and run with
  `no-new-privileges` and only `DAC_READ_SEARCH`/`CHOWN`/`SETUID`/`SETGID`; CI scans the image with Trivy and
  fails on any fixable HIGH or CRITICAL vulnerability.
- `requirements.lock` pins every runtime package, transitive ones included (uv, universal,
  Python 3.13+). CI, the Docker image and the release bundles install from it, and CI fails when
  it no longer matches `requirements.txt` (`make lock` regenerates it, `make lock-check`
  verifies). CI and the release workflow now take pytest's pin from `requirements-dev.txt`
  (they had a stale 8.4.2) and no longer upgrade pip unpinned.
- Dependencies: `tinyec` and `crcmod` are gone (both unmaintained, and neither has prebuilt
  wheels for 64-bit ARM). The login ECDH now uses pycryptodomex's `ECC` and `key_agreement`,
  and the PPPP CRC-16/XMODEM the standard library's `binascii.crc_hqx`; golden vectors recorded
  from the old implementations keep both byte-identical (`tests/test_crypto_vectors.py`).
- Front-end libraries: Bootstrap 5.3.0-alpha3 → 5.3.9 (stable), Bootstrap Icons 1.10.5 →
  1.13.2, Chart.js 4.4.4 → 4.6.3, cash-dom 8.1.4 → 8.1.5, JMuxer 2.0.5 → 2.1.4 (the cash and
  JMuxer versions were identified by checksum). `static/vendor/MANIFEST.json` records each
  package's npm tarball, registry integrity value, licence and the sha256 of every committed
  file; `tests/test_vendor_manifest.py` enforces it. The layout is unchanged; body text in the
  dark theme is brighter (Bootstrap's final 5.3 colours, contrast about 12.7:1 instead of 8:1).
- Development: the code generator is pinned in `requirements-codegen.txt` (transwarp at tag
  0.12.0 from GitHub, the same commit as the `transwarp/` submodule, plus Mako and lxml,
  which transwarp needs but does not declare). `make install-tools` installs it. Do not
  install `transwarp` from PyPI: that name belongs to an unrelated project.

### Fixed

- **A restart cancelled by a stop never reads as stopped before its cleanup.** A service
  restarting itself now goes from stopping straight to starting, so `await_stopped()` (used by
  service replacement and restart-all) cannot return before the Home Assistant bridge kept for
  the restart is released. (The same window, one loop iteration wide, exists in 1.13.2.)
- **Odd print names no longer break timelapses** (BUG-19). Capture, snapshot and video names
  now take the last path component across `/` and `\`, drop `..` (such videos could not be
  downloaded or deleted) and stay within 120 bytes of UTF-8 (long CJK names hit
  `ENAMETOOLONG`); the G-code archive name is capped the same way. The video list is newest
  first by modification time, not by name.
- **A database that cannot be opened no longer stops ankerctl** (BUG-21). With a read-only or
  full disk, print history and filament profiles now run in memory, with an error in the log,
  instead of stopping the MQTT service or the web server at startup; the files on disk are
  left untouched.
- **Requests without an MQTT service answer 503, not 500** (BUG-21), `/ws/ctrl` ignores JSON
  that is not an object instead of crashing, and the camera integration offers per-source
  stream URLs again when an external camera is configured (it read a key that never exists).
- **SQLite connections are always closed.** A store opened over a corrupt file left its
  failed connection to the garbage collector (now closed right after the files are
  quarantined, so the preserved `-wal` file is untouched), `init_schema()` reopened over a
  live connection, and a second `webserver()` call replaced the filament store without
  closing it. If that reopen fails, the working connection stays in use, and a connection
  the corruption path already closed is never put back (the store then reports itself
  closed). Python 3.13 reports such leaks as `ResourceWarning`; the test suite now runs with
  no warnings at all.
- **The Python version check compares whole versions.** It compared major and minor
  separately, so a future 4.0 would have been rejected as older than 3.13.

## [1.13.3] - 2026-12-08

From the reference Pi running 1.13.2 overnight with the printer switched off.

### Fixed

- **Two sockets leaked on every MQTT reconnect.** paho-mqtt closes a client's TLS socket and
  its loopback wake-up socket pair only when the client is garbage-collected, and the
  callbacks hold the client in a reference cycle, so each dropped client waited for the
  cyclic collector, which an idle ankerctl rarely runs. With the printer off the watchdog
  reconnects about every 6.5 minutes: 39 leaked sockets after 18 reconnects, some 440 a day
  against the 1024 open-file limit, so ankerctl would have run out of files after about two
  days. The MQTT service now closes the client's sockets when it disconnects
  (`AnkerMQTTBaseClient.close()`).
- **Status requests during a reconnect back-off answer at once.** While the watchdog waits
  60 s to 5 min before reconnecting to a silent printer, each status poll from the web page
  waited the full 5 s for a connection that could not come back in time, then answered 503
  with a WARNING, every 10 s. Such a request now answers 503 immediately with a `Retry-After`
  header, logged at DEBUG (the access log still shows it); other 503s keep their warning.
- **A stop during a restart is cleaned up before the service reads as stopped.** A service
  restarting itself went through the Stopped state, so a stop arriving in that moment let
  `await_stopped()` return before the Home Assistant bridge kept for the restart was released.
  A self-restart now goes from Stopping straight to Starting. (1.13.2's notes said this
  cleanup always finished first; this closes the one window where it did not.)

### Notes

- With `-q` (the systemd unit), the watchdog's later reconnects are logged at INFO and so do
  not appear in the journal: a quiet console during a long back-off is expected, not a hang.
  The Home tab's Reconnect button ends the back-off at once.

## [1.13.2] - 2026-12-08

Fixes a regression 1.13.1 made visible on the reference Pi: once the MQTT watchdog entered its
back-off with the printer switched off, the web page reconnected its live socket about once a
second for the whole back-off, each time with the warning "Service started while waiting for
it to stop".

### Fixed

- **A service restart waits disconnected.** When a service asks for a restart with a delay
  (the MQTT watchdog's "reconnecting in 60 s"), the delay was spent before the stop, still on
  the dead connection, and the new connection followed at once. It now disconnects at once and
  waits the delay before reconnecting, and it is not "ready" meanwhile.
- **Live streams survive a service's own restart.** A stream such as the page's `/ws/mqtt`
  socket ended whenever its service left the Running state, so every watchdog restart closed
  the page's socket. Streams now continue through a restart and end only when the service is
  really stopped.
- **No false "Service started while waiting for it to stop".** A new borrower during a restart
  waited for a stop that was never meant to last; it now waits for the service to be ready
  again. With the stale ready flag, that borrower's stream also started and ended at once, which
  is what made the page reconnect every second.

- A restart cancelled during its delay (by a stop or shutdown) now releases what the worker
  kept for it: the MQTT service keeps the Home Assistant bridge connected across its own
  restart, and that bridge is now stopped too. A stop or the Reconnect button also forgets any
  pending back-off, so the next start is immediate.

The 1.13.1 entry below said its back-off change also removed that warning; it did not. This
release does.

## [1.13.1] - 2026-12-08

Patch release from the reference Pi's console with the printer switched off.

### Fixed

- **A switched-off printer is no longer retried every 90 s forever.** The MQTT watchdog backs
  off after three silent periods (60 s, doubling to 5 min), but every watchdog restart made the
  web page's live socket reconnect, and each reconnect cancelled the back-off again. A new
  viewer now cancels it at most once every 10 minutes per printer; the Reconnect button still
  does so at once. After the restart that starts the back-off, further silent restarts are
  logged at INFO instead of WARNING. This also removes the "Service started while waiting for
  it to stop" warning those cancellations caused.
- **Z-offset refresh answers at once when the printer is silent** (503, "the printer is not
  responding") instead of a 504 after the full timeout.
- **Expired cloud preview images are a cached 404, not a 502 on every page load.** AnkerMake's
  preview links expire (HTTP 403); a 403, 404 or 410 is now remembered while ankerctl runs, so
  the history page stops fetching them again (the browser still asks, and gets the answer
  from memory, because a stored file can later get a fresh preview link under the same URL).
- **A failed configuration save leaves no temporary file.** If writing or syncing the
  temporary copy of `default.json` failed (a full disk, for example), the copy, holding the
  configuration and its keys, stayed in the config directory; it is now removed.
- A test name was defined twice in `tests/test_static_data_guards.py`, so the original
  auto-leveling label test (with its catalog check) never ran.

## [1.13.0] - 2026-12-08

Cloud safety net: back up and restore the configuration (including the printer keys the
AnkerMake cloud issued), and set ankerctl up with no cloud account at all. It also carries
everything in upstream's 1.13.0.

### Added

- **`ankerctl config export --output <file> [--encrypt]`** backs up the configuration (with the
  printer keys the AnkerMake cloud issued), the print history and the filament profiles to one
  archive, created with mode 0600. The databases are copied with SQLite's online backup API, so
  an export while printing is consistent. `--encrypt` uses AES-256-GCM with a scrypt-derived
  key; the passphrase is prompted for or read from `ANKERCTL_BACKUP_PASSPHRASE`.
- **`ankerctl config import --input <file> [--yes]`** restores such an archive with no cloud
  call. It refuses to replace an existing configuration without confirmation and keeps the
  replaced config and databases as `backups/pre-import-<time>.zip` in the config directory.
- **Backup and Restore in Setup -> Account**, backed by `POST /api/ankerctl/config/export` and
  `POST /api/ankerctl/config/import` (authenticated, same-origin only). The web export is always
  encrypted and is refused until an API key is set, since the archive holds the printer keys.
  Restoring over an existing configuration needs an explicit tick and keeps the old one in
  `backups/`. Neither endpoint echoes key values or the passphrase.
- **`ankerctl config manual`** creates the configuration from the printer's serial number, MQTT
  key, PPPP DUID and key, LAN IP and (optionally) account user ID and email, with no cloud
  call. Every field is format-checked; secrets are prompted for with hidden input. After
  bigminer's `config manual` (fork commit `3546ef9`), reimplemented.
- **Setup -> Account -> Offline / manual**: the same manual configuration in the web UI, next to
  the cloud login and the slicer import (`POST /api/ankerctl/config/manual`, authenticated).
  Invalid fields are named without echoing the value; replacing a config needs a tick and
  keeps the old one in `backups/`.
- **Working without a cloud account.** A configuration without a cloud login (`config manual`)
  runs every LAN feature; the cloud-only ones say "requires the AnkerMake cloud" instead of
  failing: the outdated-config refresh, and the cloud login and login-file import when the
  cloud cannot be reached. The Setup tab and `config show` mark the missing account, and
  MQTT and live video log which account value is missing.

- **OctoPrint-compatible `GET /api/printer` and `GET /api/job`** (state, temperatures, job
  progress) for print-farm dashboards; authenticated like the rest of `/api/`. `/api/printer`
  answers 409 while the printer is silent (upstream 91330ed by Django1982).
- **Five AnkerMake PLA+ filament profiles**, added once to existing filament stores (upstream
  #115 by mateusz).

### Security

- **DNS rebinding protection without an API key.** With no key set, requests whose `Host` is a
  public name are refused; IP addresses and local names (`.local`, `.lan`, `.fritz.box`,
  `.ts.net`, ...) keep working, and `ANKERCTL_ALLOWED_HOSTS` lists further names. Setting an
  API key, as every deployment reachable by other devices should, makes this moot (upstream
  dfc5816 by Django1982).

### Fixed

- **A restore never replaces a busy database.** A database locked by another connection was
  treated as damaged and replaced underneath it, losing that connection's commits; the restore
  now waits up to 10 s for the lock and otherwise stops with "busy, nothing was changed". The
  copy into a live database no longer waits forever on a lock.
- **The pre-import safety copy is complete or refused.** A database SQLite cannot read but
  with a write-ahead log is refused (the main file alone would miss the newest commits), and
  its WAL is read first and put back if SQLite removed it. A web import keeps its lock until
  the databases are re-opened, so a second import cannot interleave.
- A cloud login or config import no longer resets the timelapse, Home Assistant, filament
  service (including per-printer All-Metal Hotend) and camera settings; only the account and
  printers are replaced. Before, only the upload rate and notifications were kept.

## [1.12.0] - 2026-12-08

Security release. It carries the same fixes as upstream's 1.12.0
([Django1982 1.12.0](https://github.com/Django1982/ankermake-m5-protocol/releases/tag/v1.12.0)),
plus this fork's own work listed below; see SECURITY.md for supported versions.

### Security

Fixes for 17 issues from an audit of this fork, reported privately to the upstream maintainer
first (GHSA-x4qf-467w-vfcp). Each has regression tests that fail on 1.11.2.

- **Script injection (critical).** All five HTML characters are escaped, inline handlers are
  gone, filament fields are validated server-side, the CSP drops `'unsafe-inline'` scripts and
  sets `object-src`, `base-uri`, `frame-ancestors` and `form-action`, and proxied preview images
  are sniffed, size-capped and sandboxed.
- **Cross-site writes and WebSocket hijacking from same-site hosts.** Writes and WebSocket
  handshakes need a matching `Origin` (scheme included); WebSockets authenticate before the
  upgrade.
- **Outbound requests.** One validator for preview images, cameras, Home Assistant and Apprise:
  public addresses only for untrusted URLs, redirects re-checked, no link-local or reserved
  targets (any IPv4 notation), `-protocol_whitelist` for ffmpeg, no redirects for Home Assistant
  and Apprise, local attachments only from the temporary directory.
- **Timelapse output directory** confined to the captures directory.
- **Unauthenticated reads.** With an API key set, `/api/` reads need it, except `/api/health` and
  `/api/version`; a signed-out browser gets a page without data.
- **Request bodies.** Login-file uploads are size-checked before parsing.
- **Windows launcher.** Strict install-directory validation, UNC server names included.
- **API key exposure.** Logs (tracebacks too) and the console view are redacted; camera URLs
  shown to users use a placeholder; internal ffmpeg readers use a per-process header token; Home
  Assistant's camera uses a new camera-only token (`ANKERCTL_CAMERA_TOKEN`), and older camera
  entries are replaced once.
- **Sessions and keys.** `ANKERCTL_TRUST_PROXY` (ProxyFix, one hop) with a `Secure` cookie by
  default; boolean parsing for the cookie settings; API-URL keys authorize one request and mint
  no session; 10 wrong keys a minute per client lock that client out (never a signed-in browser,
  and not at all when clients cannot be told apart); a domain-separated key fingerprint; a
  sign-in starts a fresh session.
- **Requests.** The service reload needs a one-time token; authentication runs before
  printer-state checks; the server-side "open in editor" action is local-only.
- **Printer safety.** The mid-print motion guard parses G-code (zero padding, no separator, line
  numbers, comments) and also blocks `M112` and `M502`.
- **Notifications and Home Assistant.** Templates substitute plain `{name}` fields only;
  settings responses mask the HA MQTT password, HA token and Apprise key; optional TLS for the
  HA MQTT broker.
- **Files and errors.** Secret files are 0600 from creation and config saves are atomic per
  thread; the offline broker's keys are private; `docker-import.sh` verifies TLS and cleans up;
  500 responses carry a reference id instead of exception text; the debug log viewer serves only
  `.log` files; a CRITICAL log record no longer kills request threads; an invalid
  `FLASK_PERMANENT_SESSION_LIFETIME` falls back to the default.
- **Containers.** The Docker image sets `FLASK_HOST` as an environment default, so it can be
  overridden; the Home Assistant add-on shows secrets as password fields.

### Added

- `SECURITY.md`: report vulnerabilities privately through GitHub private vulnerability reporting
  (now enabled on this repository); supported versions and safe-operation notes.
- README: a "This fork: status and roadmap" section (latest release, branches, the active
  upstream, the paired OctoPrint-RPi deployment and the release roadmap).
- **`ANKERCTL_ENV_OVERRIDES_CONFIG=1`** lets a set timelapse, Home Assistant MQTT or
  filament-service environment variable win over the value already stored in
  `default.json`. Off by default; the default changes in v2.0.0.
- `PPPP_LOCAL_PORT_RANGE` (`LOW-HIGH`, e.g. `32109-32140`): optional dedicated local UDP port
  range for PPPP LAN sessions, probes and discovery, so a firewall can allow just that range.
  Unset keeps OS-assigned ports. See README "Networking and firewalls".
- **Printer ETA and layer count for more slicer profiles.** When an upload has no
  `; estimated printing time` comment, the `;TIME:` marker now comes from `M73 P0 R<minutes>`,
  and `;LAYER_COUNT:<n>` is added from a header `; total layer number: <n>` when the file has
  none before its first `G28`. Files that already carry `;TIME:` are left untouched, and the
  scan still streams the file block by block (idea from andreasqwerty's
  `ensmartis-hash/ankermake-m5-protocol-windows-v3` fork).

### Changed

- ankerctl now logs a warning, once per variable, when such an environment variable is set
  but ignored because the config file holds a different value. Previously the variable was
  silently ignored.
- `.gitignore` keeps ankerctl's runtime secrets and data out of commits should a config
  directory land in the working tree: `default.json`, `api_key.json` and their `.tmp-*` /
  `.corrupt-*` copies, key files, databases (including quarantined ones), `config export`
  archives and the G-code archive, plus deployment state (env files, Wi-Fi profiles,
  Tailscale and SSH identities, encrypted archives, bundles). Eight empty scratch images
  under `.tmp/` are no longer tracked.

### Fixed

- **The Home Assistant add-on installs this fork's image.** `hassio-addon/config.yaml` pointed
  at `ghcr.io/django1982/ankermake-m5-protocol-ha`, so the add-on ran upstream's build without
  this fork's fixes; it now uses `ghcr.io/doublegate/ankermake-m5-protocol-ha` (published for
  amd64, arm64 and armv7). The add-on Dockerfile's default base image likewise points here
  (CI already passed the right one).
- **Requests that need MQTT no longer hang when the MQTT service cannot start** (for example,
  the AnkerMake broker is unreachable). They answer 503 after 5 seconds instead of holding a
  server thread until the broker returns. An upload with "print" is refused with a message
  telling the slicer to upload without printing and start the print on the printer; uploads
  without "print" are unaffected. Failed service starts back off (1, 2, 4, 8, then 15 s)
  instead of retrying every second. Background callers wait as before
  ([Django1982#133](https://github.com/Django1982/ankermake-m5-protocol/issues/133)).
- **A bad numeric environment variable no longer crashes ankerctl.** An empty or malformed
  value such as `TIMELAPSE_INTERVAL_SEC=` or `HA_MQTT_PORT=abc` used to raise `ValueError`
  when the configuration loaded (and, for the swap-wizard timing variables, when the web
  module was imported). All integer and float environment reads now go through one guarded
  helper that logs a warning and uses the default.
- **Adding or removing a printer no longer needs a restart.** Reloading after a Setup
  login or import skipped service registration whenever any service already existed, so a
  new printer got no MQTT, PPPP or video service and a removed one kept failing with
  "printer number out of range". The reload now always reconciles the services with the
  configured printers and falls back to printer 0 when the active index no longer exists.
- Filament swap wizard: the nozzle heater is now switched off on every failed, timed-out or
  cancelled unload/load stage, and two concurrent "Continue" clicks can no longer start two
  load/purge workers.
- Camera: the MJPEG preview buffer is bounded even when a frame never ends, stopped ffmpeg
  processes are reaped and their pipes closed, an external stream whose body is never read no
  longer orphans ffmpeg, and failed snapshots and notification tests no longer leave temp files.
- `GET /api/snapshot` no longer writes to disk unless called with `?save=1` (the UI's Snapshot
  button does). Home Assistant polling it as a camera still could otherwise delete every archived
  print frame collection within minutes; manual snapshots now also have their own retention count.
- A failed PPPP connect attempt no longer leaks its UDP socket (and `--pppp-dump` file); the
  bed-leveling read closes its MQTT connection; the PPPP packet dump file is closed on teardown.
- Timeouts, retry holdoffs, PPPP retransmits, MQTT waits and the PPPP status probe now use a
  monotonic clock, so an NTP step on an RTC-less Pi no longer stalls or skips them. Print durations
  are never negative and tolerate offset-aware timestamps; timelapse and snapshot times carry a UTC
  offset, and a repeated local time at DST fall-back no longer overwrites an earlier archive.
- Cloud region detection gives each host 5 s to accept a connection instead of the OS SYN timeout
  (about two minutes when a host drops packets). A non-JSON or malformed cloud API reply raises
  the API's own error, and empty MQTT/PPPP payloads are rejected or passed through instead of
  crashing the crypto helpers.
- Home Assistant: layer 0 is reported, the GCode-header layer count is used for the total, and
  printer commands issued while MQTT reconnects fail with a clean "not connected" error.
- CLI: `config login` reports an unknown login error instead of crashing with
  `UnboundLocalError`, and `config decode`/`config import` exit with status 1 when no login file
  can be found instead of raising `AttributeError`.
- **Home Assistant entities no longer flap to `unavailable` while a printer is idle.** The
  silent-printer MQTT watchdog restart now keeps the HA bridge connected and tears it down
  only on a real stop or a failed reconnect (Django1982 PR #124 by Ron Schaeffer).
- **The Home Assistant `MQTT connected` and `PPPP connected` sensors report real link state.**
  `mqtt_connected` turns on with the first message from the printer (it was set while the
  broker link was still coming up and dropped), state updated before the HA broker connects
  is published on connect, and the PPPP service now reports `pppp_connected` (Django1982
  PR #128 by Ron Schaeffer).
- **No more phantom "print finished" during pre-print.** The M5 reports progress 0 to 100
  while heating, homing and levelling, then starts the real print at 0. A finish signalled
  only by progress 100 is now confirmed after 300 s unless progress drops back (an explicit
  finish still completes at once), and a pending or pre-print start survives an MQTT
  reconnect for up to 15 minutes (Django1982 PR #126 by Ron Schaeffer).
- **Offline Docker stack:** the Mosquitto health check now speaks TLS (`--cafile`; it always
  failed before, so `ankerctl` never started), and the broker names are pinned to the local
  broker with `extra_hosts` (Django1982 PR #114 by mateusz).
- The auto-leveling progress label on the Setup tab is in English ("Point", not "Punkt")
  (Django1982 PR #114 by mateusz).
- The Instructions tab shows the right host and port when the web UI is opened through an
  IPv6 address (`[::1]:4470` was split into `[` and `:1]:4470`).
- **Failed requests say why.** Error banners showed `HTTP Error 401: ` with nothing after
  the colon when the UI was served over HTTP/2 (for example behind Caddy), because HTTP/2 has
  no reason phrase. The login form, settings saves, service restarts, the debug tab, the
  bed-level reader and the printer switcher now show the server's error message, or the
  status code when there is none.
- **The Home tab's nozzle limit matches the printer.** It was 260°C for every printer: the
  template looked for "M5C" in the model, which holds the hardware code (`V8110`), and it
  ignored the All-Metal Hotend setting. The limit now comes from the server (300°C on an M5C
  or with All-Metal Hotend, otherwise 260°C), follows the setting when it is saved, and the
  same 300°C ceiling applies server-side to M5C filament preheats. Home Assistant reports the
  device model as M5 or M5C instead of always M5.
- **The mid-print G-code guard reads a line as Marlin does.** A `(` comment ends at the first
  `)` (or the line's end), and `;` or `*` end the line only outside one, so `((x) G28` and
  `(; x) G28` can no longer hide a blocked command; a comment is dropped without a gap
  (`G(x)28` is `G28`), spaces after the letter are skipped (`G 28`), and whatever follows the
  number (a subcode such as `G28.1`, a bare `G28.`) no longer hides the base command.
- **`GET /api/snapshot?save=1` is origin-checked like a write.** It archives a frame and prunes
  old ones, so a same-site host's `<img>` could trigger it with the operator's cookie; it now
  needs the same origin (or an `X-Api-Key` header), like other writes.
- **Tracebacks in the console log are redacted.** The console formatter formatted exceptions
  again instead of reusing the redacted text, so a secret inside a traceback could reach
  `/api/console/logs`; it now reuses it and redacts the whole entry.
- **Operator-configured URLs may use IPv6 loopback** (`http://[::1]:8123`), as IPv4 loopback
  already could; Python counts `::1` as reserved too. Untrusted URLs still refuse loopback.
- **G-code uploads no longer risk quadratic regex time.** Two patterns that scan uploaded
  G-code could backtrack quadratically on crafted lines (CodeQL); they are now linear
  (upstream b0b6d9b by Django1982).
- Tests: the history tests hold the store lock like production code, and the wall-clock test
  no longer depends on timing (upstream d55e8a2 by Django1982).
- **Truncated or malformed PPPP and MQTT packets are rejected cleanly.** The protocol parsers
  accepted some short input (a truncated XZYH payload, missing padding) and failed on other
  short input with `IndexError`, `struct.error` or `OSError`; they now raise `ValueError`,
  which the receive loops log and skip. Valid packets encode and decode exactly as before.
  Fixed-size string fields with non-ASCII text are now packed to their exact byte size.

### Dependencies

- paho-mqtt 2.2.0, pycryptodomex 3.24.2, click 8.5.1, platformdirs 4.12.4, pip 26.3,
  setuptools 84.2.1, docker/login-action 4.8.0 (the same pins as upstream 1.12.0).

## [1.11.2] - 2026-11-28

Patch release. It removes the three critical root causes found by a multi-viewpoint audit of
this fork, all also present upstream: an upload path that could exhaust a Raspberry Pi 3B's
memory, database "recovery" that deleted valid data, and a shared UDP port that let PPPP
sockets steal each other's packets. No configuration changes are needed.

### Fixed

 - **Uploads no longer exhaust memory.** A 50 MiB slicer upload used to peak at about 7.4x
   its size (~370 MiB) and spend ~14 s in a quadratic chunking loop before the first byte
   reached the printer. Uploads are now read once from Werkzeug's spooled temporary file into
   a single buffer with the `;TIME:` marker spliced in, the G-code helpers scan ~256 KiB
   blocks instead of decoding the whole file into a list of lines, chunks are produced lazily,
   and the local archive writes the buffer without copying it. Measured with
   `benchmarks/bench_upload_path.py` (Python 3.11, workstation): peak memory 7.41x -> 1.03x
   and total time 16.6 s -> 2.5 s at 50 MiB; 7.40x -> 1.16x and 0.51 s -> 0.52 s at 10 MiB.
   (BUG-02, PERF-01, PERF-02, OPS-02)
 - **G-code bytes are preserved.** `patch_gcode_time` re-encoded the whole file and replaced
   any invalid UTF-8 with U+FFFD; it now inserts the `;TIME:` line and leaves every other byte
   untouched.
 - **The archive no longer fills the SD card.** Archiving an upload is refused when less than
   64 MiB would remain free, and a failed write no longer leaves a truncated file. (The upload
   itself still goes to the printer.)
 - **History and filament data survive transient database errors.** At start-up both stores
   treated any `sqlite3.DatabaseError` as corruption and deleted the database with its
   `-wal`/`-shm`. `OperationalError` ("database is locked", read-only, disk full, I/O error) is
   a subclass, so a momentary lock erased every print-history entry and filament profile.
   Transient errors are now re-raised untouched; only genuine corruption (`SQLITE_CORRUPT`,
   `SQLITE_NOTADB`) is handled, and the old files are moved to
   `<name>.corrupt-<timestamp>` instead of deleted, with the path logged. (OPS-01)
 - **Filament store thread safety.** `FilamentStore._connect()` now holds its lock for the
   whole transaction, as `PrintHistory._connect()` does. (BUG-06)
 - **PPPP sockets no longer steal each other's packets.** Every LAN session and discovery
   socket used to bind local UDP `32108` with `SO_REUSEADDR`, so the newest socket received the
   others' unicast replies: uploads failed while another printer recorded a timelapse, and LAN
   search broke during video. Each session and probe now uses its own OS-assigned port, and a
   directed LAN session ignores packets from any other printer. Adopted from upstream
   Django1982 PR #110 by @P0k3sm0t, with its regression tests. (BUG-01, FORK-09)

 - Web UI: logging in with `?apikey=` (or by importing/fetching a config) now sets a
   persistent session cookie lasting 365 days, renewed on each request. Previously it was a
   browser-session cookie, so after the browser was closed every write, including the Setup
   page's AnkerMake config fetch, failed with `HTTP Error 401`. Override the lifetime with
   `FLASK_PERMANENT_SESSION_LIFETIME` (seconds).
 - Print history: `PrintHistory._connect()` now holds the store's lock for the whole
   transaction. The SQLite connection is shared across threads, and a caller that skipped the
   lock while the background `history-prune` thread was writing hit
   `cannot start a transaction within a transaction`. This was the intermittent
   `tests/test_print_history.py` failure on Python 3.10/3.11.

### Security

 - Web UI sessions are now bound to the API key in force: the session stores an
   HMAC-SHA256 fingerprint of the key (keyed by the Flask secret, never the key itself), and
   changing `ANKERCTL_API_KEY` logs out every browser that authenticated with the old key.
   Sessions created before this change carry no fingerprint and must re-authenticate once
   with `?apikey=`.

### Changed

 - **Firewall guidance.** With per-session ports, a rule for destination port `32108` no
   longer matches. Stateful firewalls pass replies to directed requests; for discovery
   broadcasts, allow incoming UDP from each printer's address
   (`ufw allow in proto udp from <printer-ip> to any`). See "Networking and firewalls" in the
   README.
 - **Release workflow.** A tag now runs the test suite first, and nothing is published unless
   it passes; the Home Assistant add-on version bump checks out the repository's default branch
   instead of a hard-coded `master`, which does not exist on this fork. (OPS-13, partial)
 - Dependency updates from upstream (`requirements.txt`, GitHub Actions).

### Changed — fork maintenance

This fork (`doublegate/ankermake-m5-protocol`) adopted the Django1982 tree as its baseline
on 2026-09-12, replacing its previous `anselor` ancestry. No functional change to `ankerctl`
or `libflagship`; the suite was verified green at the adoption point (519 passed, 15 skipped).

 - Rewrote `README.md` around the upstream documentation: restructured task-first, with
   grouped capability tables and collapsible sections, full fork lineage, and attribution to
   Daniel Heinen ([@Django1982](https://github.com/Django1982)) for the functionality it
   documents.
 - Retargeted this fork's own identity links — `repository.yaml`, `hassio-addon/config.yaml`,
   `hassio-addon/README.md`, `static/footer.html`, `static/tabs/instructions.html`, and the
   issue template. Citations of upstream issues and PRs were deliberately left pointing
   upstream.
 - Added `login.json` / `*.login.json` to `.gitignore`. The account file the import flow
   reads was not covered, and its `user_id` authenticates to the MQTT broker.
 - Corrected `AGENTS.md`, which claimed the repository had no automated test suite, and
   recorded the fork's lineage, remotes, and codegen/credential pitfalls.
 - Consolidated `CLAUDE.md` and `GEMINI.md` into `AGENTS.md`, which is now the single source
   of agent guidance; the other two are symlinks to it and can no longer drift apart. Universal
   engineering rules are imported from a shared core rather than restated. Replaced the
   "Directory Structure" section, which consisted only of a pointer to `.claude/agent-memory/
   INDEX.md` — a gitignored path absent from every clone — with an actual annotated table.
 - Extended `.gitignore` with build output (`/build/`, `/dist/`, `*.egg-info/`), virtualenvs
   and `.tmp/`. Deliberately **not** `*.spec`: `packaging/pyinstaller/ankerctl.spec` is tracked
   and a blanket rule would silently break `make bundle-linux`.
 - Removed a stray empty second `## [Unreleased]` heading from this file. Two such headings
   make the `#unreleased` anchor ambiguous and invite entries being added to the buried one,
   where nobody would see them.
 - Moved `1.0.1` (2026-04-14) and `1.0.0` (2026-04-13) into reverse-chronological order below `1.10.0` so `1.11.1` sits at the top of the released versions.

## [1.11.1] - 2026-08-21

### Dependencies
 - `pip` 26.1.2 → 26.2.1
 - `platformdirs` 4.10.0 → 4.11.3
 - `setuptools` 83.0.0 → 84.0.0
 - `tqdm` 4.68.3 → 4.70.0
 - `docker/login-action` 4.4.0 → 4.5.1
 - `actions/setup-python` 6 → 7

## [1.11.0] - 2026-07-17

### Added
 - Fan speed (part-cooling) shown on the Home page print status card, sourced from MQTT command 1005 and exposed through Home Assistant discovery
 - Per-printer "All-Metal Hotend" setting (Setup → Printer) that raises the nozzle temperature ceiling from the stock 260°C to 300°C; bed ceiling is 100°C either way

### Fixed
 - Nozzle/bed temperature bounds corrected to the real AnkerMake M5 spec — previous limits were untested placeholder guesses
 - GCode upload could fail or hang indefinitely while the camera/video stream was active, requiring four rounds of live-hardware retesting to fully resolve: connect timeout too short under real load, an unbounded hang in the file-transfer handshake, the printer never being told a released video session had ended (so it held its one session slot until its own internal timeout), and an intermittent single-packet drop on the first handshake packet after a fast reconnect
 - Filament type/vendor metadata reverted to "unknown" shortly after print start on a transient MQTT reconnect (e.g. brief WiFi hiccup) — it has no telemetry source to self-heal from, unlike other print-state fields
 - Z-offset input had no bounds check at all; now clamped to ±2mm
 - Print history clear/auto-prune could delete the database record and archived GCode file of an actively printing job
 - A single malformed Home Assistant `mqtt_port` value could permanently hang the entire MQTT service
 - HA MJPEG camera duplicate-prevention check could never fire, registering a duplicate entity on every reconnect
 - Saved bed-leveling grids had no per-printer scoping; "load last" could silently show another printer's mesh
 - Race condition in the shared service-restart path could leave any background service (video, PPPP, timelapse, ...) permanently stopped after overlapping restart requests
 - Filament profile nozzle temperature had no upper bound in 3 of 4 code paths
 - API key leaked via ffmpeg process arguments on every timelapse snapshot capture

### Security
 - Removed setup-path exemption that let a pre-configured API key bypass auth on setup endpoints
 - `auth_token`/`dsk_key`/`mqtt_key` no longer logged unredacted at DEBUG level
 - `login.json` import now caps upload size instead of accepting arbitrarily large files
 - Config writes are now atomic — a crash mid-write can no longer corrupt `default.json`

## [1.10.10] - 2026-06-09

### Fixed
 - PPPP sockets now bind to fixed local UDP port `32108` (`PPPP_LAN_PORT`) before the first `sendto`, so that printer replies are delivered to a predictable port. This makes `ankerctl` work behind a stateful firewall (e.g. ufw with default-deny-incoming) where ephemeral local ports were silently dropping the printer's `PunchPkt` and discovery replies. A single ufw rule (`sudo ufw allow in proto udp to any port 32108`) now suffices for LAN mode. WAN/cloud sessions remain ephemeral. (issue [#77](https://github.com/Django1982/ankermake-m5-protocol/issues/77); see [`documentation/issue77_code_fix.md`](documentation/issue77_code_fix.md) for the full design)
 - `_configure_udp_socket()` gained an optional `local_port` parameter with an `EADDRINUSE` guard that raises a clear `RuntimeError` when a second `ankerctl` instance holds port `32108`.
 - H.264 video stream stalled after 5-15 seconds when using the web UI camera feed. Root cause: a 10 ms per-iteration floor added to the service framework in 1.10.8 capped PPPPService at 100 DRW ACK/s — well below what 720p streaming requires (~150-200/s), causing the printer's send window to fill and video to freeze. PPPPService now opts out of the floor via `_min_iteration_sec = 0.0` and drains all buffered UDP packets per iteration (up to 4096) to match pre-1.10.8 ACK throughput. ([#89](https://github.com/Django1982/ankermake-m5-protocol/pull/89))
 - MQTT back-off counter was reset on each reconnect instead of persisting across reconnect cycles, causing the back-off to never advance past the first step when the printer stayed offline for extended periods. ([#85](https://github.com/Django1982/ankermake-m5-protocol/pull/85))
 - Reconnect button now appears in the web UI after 90 seconds of MQTT silence; uses `fetch()` instead of the removed `$.post` dependency.

## [1.10.9] - 2026-05-02

### Added
 - `--mqtt-ca-cert` CLI flag and `ANKERCTL_MQTT_CA_CERT` env var for custom CA certificate pinning — allows connecting to a self-signed MQTT broker (e.g. local Mosquitto) without disabling all TLS verification via `-k`
 - Offline operation stack: `docker-compose_offline.yaml` with self-hosted Mosquitto broker as drop-in replacement for Anker's cloud MQTT; includes cert setup script and `documentation/offline-feasibility.md`

### Fixed
 - Webserver did not forward the custom MQTT CA cert path to the MQTT service (CI regression introduced in previous commit)

### Changed
 - HA addon `config.yaml` version is now bumped automatically by CI on each release — no more manual version drift

## [1.10.8] - 2026-04-25

### Fixed
 - HA MQTT: service no longer stays disconnected after a printer-MQTT reconnect — `worker_start()` now calls `ha.start()` so the HA broker connection is re-established whenever the printer MQTT session restarts
 - HA MQTT: `start()` is now a no-op when a client is already running, preventing accidental double-start from external callers

## [1.10.7] - 2026-04-24

### Fixed
 - HA MQTT: service no longer permanently disabled when the broker is unreachable at container startup — `OSError` from `connect_async` now falls through to `loop_start()` so paho's background thread retries automatically
 - HA MQTT: `reload_config()` now calls `start()` when the service is enabled but the client is not running (was `pass`), so a manual settings save can recover a dead HA connection
 - HA MQTT: removed redundant `start()` call in `MqttQueue.worker_init()` that caused a double-connect with the same `client_id`, kicking the first connection in a reconnect loop

## [1.10.6] - 2026-04-20

### Fixed
 - HA addon: fix config persistence on restart by symlinking `/home/ankerctl/.config/ankerctl` to `/data/.config/ankerctl`, keeping `default.json` and related SQLite state under the Supervisor-managed persistent volume

## [1.10.5] - 2026-04-20

### Fixed
 - HA Supervised addon: add `full_access: true` so AppArmor does not block PPPP UDP LAN discovery — without it the printer IP is never found and camera/video/file-transfer do not work

## [1.10.4] - 2026-04-20

### Fixed
 - HA Supervisor addon CI: BUILD_FROM image name is now lowercased before passing to Docker (GitHub repository name has uppercase owner which Docker rejects)

## [1.10.3] - 2026-04-20

### Fixed
 - HA Supervisor addon CI: BUILD_FROM image name is now lowercased before passing to Docker (GitHub repository name has uppercase owner which Docker rejects)

## [1.10.2] - 2026-04-20

### Fixed
 - HA Supervised addon: server no longer binds to 127.0.0.1 — Docker CMD now explicitly passes `--host 0.0.0.0`
 - HA Supervised addon: dedicated HA image (`ankermake-m5-protocol-ha`) is now built and published by CI, ensuring `run.sh` runs as entrypoint and addon options (FLASK_HOST etc.) are applied correctly

## [1.10.1] - 2026-04-18

### Fixed
 - HA Supervisor addon now installs correctly: Docker image tags are no longer prefixed with `v` (was `v1.10.0`, now `1.10.0`), matching what Supervisor expects
 - `hassio-addon/config.yaml` version bumped to `1.10.1` to pick up the fixed image tag

## [1.10.0] - 2026-04-18

### Added
 - Home Assistant Supervisor addon packaging (`hassio-addon/`) and repository metadata
 - MJPEG camera stream endpoint for printer cameras, including Home Assistant / Frigate integration support
 - Automatic Home Assistant MJPEG camera registration
 - Multi-printer filter for print history

### Changed
 - Home Assistant MQTT connection is now non-blocking and automatically reconnecting
 - Snapshot and stream startup path now activates the video session immediately to reduce cold-start delay
 - Filament page motion speeds were tuned for the current legacy filament flow

### Security
 - Internal ffmpeg camera access now passes the API key via `X-Api-Key` header instead of URL query parameters, reducing process-list exposure
 - `/api/camera/stream` now clamps `fps` to a maximum of `30`
 - Negative `printer_index` values are rejected explicitly

### Fixed
 - Snapshot and MJPEG stream access now recover correctly from cold-start conditions
 - MJPEG stream sends headers immediately and prewarms the generator to avoid startup stalls
 - VideoQueue enable/disable decisions are now synchronized correctly, fixing viewer lifecycle races
 - Viewer-count underflow is logged instead of being silently hidden
 - Follow-up test and behavior fixes for video, auth, snapshot, and history flows
 - Removed the unused `MjpegHub` service that was never wired into the runtime

## [1.0.1] - 2026-04-14

### Fixed
 - Dead message overwrite in filament swap start (legacy path message was silently discarded)
 - Duplicate state update call in filament swap unload phase (first call was never visible)
 - Degree symbol inconsistency in filament swap status messages (`C` → `°C`)
 - ffmpeg stderr no longer leaks embedded URL credentials in camera capture error responses

## [1.0.0] - 2026-04-13

### Added
 - External camera feed support (RTSP, HTTP, MJPEG) configurable in Setup tab
 - Snapshot gallery with timelapse integration — manual snapshots archived per print
 - Guided automatic filament swap flow: homes, raises Z, parks, heats, unloads, prompts, loads, purges, cools
 - Per-printer timelapse settings
 - Timelapse pause / resume / stop controls for running captures
 - Snapshot collection browser with individual file download and delete
 - Local G-Code archiving with reprint support from History
 - G-Code thumbnails in History, thumb drive, and printer storage lists
 - Selective delete of individual History entries
 - Filament state indicator on Home page
 - Print-complete alerts via notification path
 - Setup page with Windows launcher `.bat` download
 - Slicer login cache auto-import (OrcaSlicer / EufyMake Studio / PrusaSlicer)
 - Collapsible Home page console viewer
 - Camera frame API endpoint for live JPEG capture (`/api/camera/frame`)
 - Print-state lock on G-Code page (file lists do not refresh while printing)
 - Apprise notification integration with full web UI configuration
 - Email/password login flow as alternative to `login.json` import with CAPTCHA support
 - Home Assistant MQTT Discovery integration
 - Print history with SQLite backend, reprint support, and thumbnail previews
 - Bed level map heatmap with before/after comparison in Setup tab

### Security
 - SSRF closed: External camera URLs validated against an allowlist (`http`, `https`, `rtsp`, `rtmp`) before being passed to ffmpeg
 - Auth gap closed: `GET /api/settings/camera` now requires authentication
 - Injection fix: Newlines and null bytes rejected in Windows launcher `install_dir`
 - XSS fix: Auto-leveling progress value escaped before DOM insertion (CodeQL #21)
 - Stack trace exposure fix: Exception object no longer flows into login error response (CodeQL #25)
 - ReDoS fix: HTML tag stripping regex quantifier bounded to prevent polynomial backtracking (CodeQL #24)
 - `GET /api/settings/mqtt` and `GET /api/notifications/settings` now require auth
 - `/ws/ctrl` WebSocket enforces API key auth inline
 - Timelapse endpoints have path traversal protection

### Fixed
 - Race condition: `_viewer_count` in VideoQueue protected by threading lock
 - Resource leak: Partial MP4 deleted on ffmpeg assembly failure
 - Thread safety: Capture thread join timeout increased to exceed ffmpeg snapshot timeout
 - Ghost temperature flicker: MQTT parser correctly preserves `0°C` cooldown targets
 - PPPP status correctly shows yellow when using stale fallback IP
 - History not saving when prints start in close succession
 - PPPP live video stalls and recovery log noise
 - Stop button freeze and active-print cancel reliability
 - Homing buttons now match official app MQTT payloads
 - MQTT disconnected false-positive on second printer
 - Timelapse delete now removes matching snapshot collection
 - `multiprocessing.Queue` replaced with `queue.Queue` in service framework
 - HomeAssistantService heartbeat thread leak on MQTT reconnect
 - `/ws/ctrl` handler now catches all connection and parse errors gracefully

## [0.9.0] - 2023-04-17

 - First version with github actions for building docker image. (thanks to @cisien)
 - Add python version checking code, to prevent confusing errors if python version is too old.

## [0.8.0] - 2023-04-06

 - First version with built-in webserver! (thanks to @lazemss for the idea and proof-of-concept)
 - Webserver implements a few OctoPrint endpoints, allowing printing directly from PrusaSlicer.
 - Added static web contents, including step-by-step guide for setting up PrusaSlicer.

## [0.7.0] - 2023-04-04

 - First version with camera streaming support!
 - Fixed many bugs in the file upload code, including ability to send files larger than 512K.
 - Fixed file transfers on Windows platforms.

## [0.6.0] - 2023-04-03

 - First version that can send print jobs to the printer over pppp!
 - Completely reworked pppp api implementation.
 - Added support for upgrading config files automatically, when possible.
 - Major code refactoring and improvements.

## [0.5.0] - 2023-03-26

 - Officially licensed as GPLv3.
 - Improved documentation.
 - Much improved documentation (thanks to @austinrdennis).
 - Added `mqtt gcode` command, making it possible to send custom gcode to the printer!
 - Added `mqtt rename-printer` command.
 - Added `pppp lan-search` command.
 - Added `http calc-check-code` command.
 - Added `http calc-sec-code` command.

## [0.4.0] - 2023-03-22

 - First version with the command line tool: `ankerctl.py`.
 - Added `mqtt monitor` command.
 - Added `config import` command.
 - Added `config show` command.
 - Many fixes and improvements from @spuder.

## [0.3.0] - 2023-03-12

 - Examples moved to `examples/`.
 - Added example program that imports `login.json` from Ankermake Slicer.

## [0.3.0] - 2023-03-09

 - First version with a demo program, showing how to parse pppp packets.

## [0.1.0] - 2023-03-07

 - Early code for libflagship, and first version with a README.
