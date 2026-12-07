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
- **PPPP packet handling costs half the CPU** (T-05.1-01, T-05.1-02). Sending no longer
  re-parses every outgoing packet, and packets are formatted for the log only when DEBUG is
  on. Idle channels skip their lock and clock on every poll. Channel queues use a deque and a
  heap instead of `list.pop(0)` and re-sorting. Measured with `benchmarks/bench_pppp_hotpath.py`
  on a workstation: a simulated 720p stream 35.9 -> 17.7 µs of CPU per packet, `send` 12.9 ->
  5.1 µs, `recv` 8.7 -> 4.8 µs, idle poll 8.1 -> 2.8 µs, draining a 50 MiB backlog 489 -> 201 ms.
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
- ankerctl now logs a warning, once per variable, when such an environment variable is set
  but ignored because the config file holds a different value. Previously the variable was
  silently ignored.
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
- `.gitignore` keeps ankerctl's runtime secrets and data out of commits should a config
  directory land in the working tree: `default.json`, `api_key.json` and their `.tmp-*` /
  `.corrupt-*` copies, key files, databases (including quarantined ones), `config export`
  archives and the G-code archive, plus deployment state (env files, Wi-Fi profiles,
  Tailscale and SSH identities, encrypted archives, bundles). Eight empty scratch images
  under `.tmp/` are no longer tracked.

### Fixed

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
- **SQLite connections are always closed.** A store opened over a corrupt file left its
  failed connection to the garbage collector (now closed right after the files are
  quarantined, so the preserved `-wal` file is untouched), `init_schema()` reopened over a
  live connection, and a second `webserver()` call replaced the filament store without
  closing it. If that reopen fails, the working connection stays in use, and a connection
  the corruption path already closed is never put back (the store then reports itself
  closed). Python 3.13 reports such leaks as `ResourceWarning`; the test suite now runs with
  no warnings at all.
- **The Home Assistant add-on installs this fork's image.** `hassio-addon/config.yaml` pointed
  at `ghcr.io/django1982/ankermake-m5-protocol-ha`, so the add-on ran upstream's build without
  this fork's fixes; it now uses `ghcr.io/doublegate/ankermake-m5-protocol-ha` (published for
  amd64, arm64 and armv7). The add-on Dockerfile's default base image likewise points here
  (CI already passed the right one).
- **The Python version check compares whole versions.** It compared major and minor
  separately, so a future 4.0 would have been rejected as older than 3.13.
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
- **Truncated or malformed PPPP and MQTT packets are rejected cleanly.** The protocol parsers
  accepted some short input (a truncated XZYH payload, missing padding) and failed on other
  short input with `IndexError`, `struct.error` or `OSError`; they now raise `ValueError`,
  which the receive loops log and skip. Valid packets encode and decode exactly as before.
  Fixed-size string fields with non-ASCII text are now packed to their exact byte size.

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
