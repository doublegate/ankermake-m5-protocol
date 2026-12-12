# ankerctl on a Linux host (systemd)

Templates for running ankerctl as a service on a Linux host such as a Raspberry Pi, without
Docker (T-07.1-03, audit FEAT-13 and OPS-18):

| File | Install as | Purpose |
|---|---|---|
| [`ankerctl.service`](ankerctl.service) | `/etc/systemd/system/ankerctl.service` | the service: gunicorn, graceful stop, memory and CPU limits, sandboxing |
| [`ankerctl.logrotate`](ankerctl.logrotate) | `/etc/logrotate.d/ankerctl` | optional: logrotate instead of ankerctl's own rotation (see *Logs*) |
| [`../../.env.example`](../../.env.example) | `/etc/ankerctl.env`, mode 0600 | every environment variable, generated from `cli/env_registry.py` |

## Install

The unit assumes a checkout in `/opt/ankerctl` and a system user `ankerctl` with the home
directory `/var/lib/ankerctl`; change the paths and the user in the unit to match yours.

```sh
sudo useradd --system --home-dir /var/lib/ankerctl --create-home --shell /usr/sbin/nologin ankerctl
sudo git clone https://github.com/doublegate/ankermake-m5-protocol /opt/ankerctl
sudo python3 -m venv /opt/ankerctl/.venv
sudo /opt/ankerctl/.venv/bin/pip install -r /opt/ankerctl/requirements.lock
sudo install -m 0600 -o root -g root /opt/ankerctl/.env.example /etc/ankerctl.env
sudoedit /etc/ankerctl.env        # ANKERCTL_API_KEY at least; see below
sudo install -m 0644 /opt/ankerctl/packaging/linux/ankerctl.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now ankerctl
```

ankerctl refuses to start until the `ANKERCTL_API_KEY` placeholder in `/etc/ankerctl.env` is
replaced. Behind a reverse proxy on the same host (Caddy, nginx) also set `FLASK_HOST=127.0.0.1`
and `ANKERCTL_TRUST_PROXY=true`; the variables are described in
[`docs/agents/configuration.md`](../../docs/agents/configuration.md). Then import the printer
configuration through the web page or `ankerctl.py config import` (as the `ankerctl` user).

## Web server

`webserver run --server gunicorn` serves the app with gunicorn: one process with one worker and
a pool of `ANKERCTL_WEB_THREADS` (default 32) request threads. Every open websocket and camera
stream holds one thread; a browser tab holds five. Flask's development server
(`--server werkzeug`) stays available for development. The comparison and the reasons are in
[ADR 0001](../../docs/agents/adr/0001-production-web-server.md).

## Stopping

`systemctl stop` sends SIGTERM to gunicorn (`KillMode=mixed`: the main process only). Its worker
stops the services, PPPP last, within 10 s (the printer's PPPP session is closed instead of being
left to time out, MQTT and Home Assistant disconnect), closes open websockets and exits.
`TimeoutStopSec=30` leaves room for that; systemd's SIGKILL is only for a process that hangs.
SIGINT (Ctrl-C) stops ankerctl the same way, with either server.

## Limits

Sized from the phase 5 measurements on the reference Raspberry Pi 3B (1 GB RAM, four cores):

| Measured | Value |
|---|---|
| ankerctl, idle or streaming the camera | 44 to 53 MB RSS |
| ankerctl during a 50 MiB upload | up to 99 MB |
| timelapse assembly ffmpeg, beside ankerctl | up to 275 MB |
| gunicorn's master process (workstation, PSS) | about 13 MB |
| ankerctl CPU, one camera viewer while printing | about 54 % of one core |

- `MemoryHigh=448M`: above the measured simultaneous peak (about 390 MB); beyond it the kernel
  reclaims and throttles the service instead of killing it.
- `MemoryMax=640M`: the hard stop for a runaway; leaves the OS, the proxy and the VPN about 230 MB.
- `CPUQuota=300%`: three of the four cores at most, so SSH and the proxy stay responsive during a
  timelapse assembly (the only multi-core load).
- `TasksMax=256`: far above the threads ankerctl uses; it bounds a thread leak.

The memory limits cover ffmpeg children too. Raspberry Pi OS boots with the memory controller off
(`cgroup_disable=memory`), and systemd then ignores `MemoryHigh` and `MemoryMax`. Append
`cgroup_enable=memory cgroup_memory=1` to the single line in `/boot/firmware/cmdline.txt` and
reboot; `/sys/fs/cgroup/cgroup.controllers` then lists `memory`, and
`systemctl show ankerctl -p MemoryHigh -p MemoryMax` shows the limits in force.

## Logs

By default ankerctl logs to stderr, which systemd keeps in the journal (`journalctl -u ankerctl`).
With `ANKERCTL_LOG_DIR=/var/log/ankerctl` it also writes files there (the unit creates the
directory) and rotates each one itself at `ANKERCTL_LOG_MAX_MB` (10 MB), keeping
`ANKERCTL_LOG_BACKUPS` (four) old files; gunicorn's master and worker share the files and each follows the other's rotation. To let logrotate do it instead (by age, compressed), set
`ANKERCTL_LOG_MAX_MB=0` and install `ankerctl.logrotate` as `/etc/logrotate.d/ankerctl`; do not
run both, or each file is rotated twice. On an SD card leave `ANKERCTL_LOG_DIR` unset.

## Disk space

The G-code archive, the timelapse videos and frames, the logs and the databases share the SD
card, and a full card breaks the databases. Below `ANKERCTL_MIN_FREE_MB` (64 MB) free, ankerctl
stops archiving uploads and writing timelapse frames, videos and saved snapshots, and logs it
once. Byte quotas are off by default (an upgrade deletes nothing); on a Pi set, for example,
`PRINT_HISTORY_MAX_ARCHIVE_MB=2048` and `TIMELAPSE_MAX_STORAGE_MB=4096` in `/etc/ankerctl.env`
to remove the oldest archived G-code and timelapses beyond that.

## Backups

Back up the configuration directory (`/var/lib/ankerctl/.config/ankerctl`) with
`ankerctl.py config export --output <file> --encrypt` (as the `ankerctl` user) rather than
copying it while the service runs: the history and filament databases are SQLite in WAL mode, and
a plain copy can catch them mid-write; the export uses SQLite's online backup.
