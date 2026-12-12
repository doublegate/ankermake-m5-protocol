# Installation (Docker)

## login.json pre-requisites for Linux Install

### eufyMake Studio installed on another Machine

1. Install [eufyMake Studio](https://www.eufymake.com/software) on a supported Operating System.  Make sure you open it and login via the “Account” dropdown in the top toolbar.

2. Retreive the ```login.json``` file (Windows: ```user_info```) from the supported operating system:

  Windows Default Location:
  ```sh
  %APPDATA%\Roaming\eufyMake Studio Profile\cache\offline\user_info
  ```
   
  MacOS Default Location:
  ```sh
  $HOME/Library/Application\ Support/AnkerMake/AnkerMake_64bit_fp/login.json
   ```

3. Take said ```login.json``` file and store it in a location your docker instance will be able to access it from.

4. Now follow the Docker Compose Instructions below.

### Native Linux

1. Install [eufyMake Studio](https://www.eufymake.com/software) on Linux via emulation such as Wine.  Make sure you open it and login via the “Account” dropdown in the top toolbar.
   
2. Retreive the ```login.json``` file (Windows: ```user_info```) ```~/.wine/drive_c/users/$USER/AppData/Roaming/eufyMake Studio Profile/cache/offline/user_info```

3. Take said ```login.json``` file and store it in a location your docker instance will be able to access it from.

4. Now follow the Docker Compose Instructions below.

## Docker Compose Instructions

To build the image from this checkout and start `ankerctl` using docker compose, run:

```sh
docker compose up --build
```

The image starts as the unprivileged `ankerctl` user (UID/GID 1000 unless built otherwise), and
the compose files add `no-new-privileges` and drop every Linux capability: ankerctl never runs as
root and holds no capabilities. The image is built from base images pinned by digest, applies
Debian security updates at build time, and installs exactly `requirements.lock` (hash-checked) into a
virtualenv; CI scans it with Trivy and fails on any fixable HIGH or CRITICAL vulnerability, and
smoke-tests it (`scripts/container_smoke.sh`).

The bind address comes from `FLASK_HOST` (the image sets `0.0.0.0`; set `FLASK_HOST=127.0.0.1`
behind a reverse proxy). When ankerctl listens beyond loopback without an API key it logs a
warning at startup: anything that can reach the port can then control the printer. Set
`ANKERCTL_API_KEY` (below). ankerctl 2.0 will change these defaults.

### Upgrading from 1.16 or earlier: volume ownership

Up to 1.16.0 the container started as root and gave its volumes to `ankerctl` on every start.
Since 1.17.0 it starts as `ankerctl` directly:

- **Named volumes from the compose files, or volumes an older image already started on**: nothing
  to do. They already belong to `ankerctl`.
- **A bind mount or volume owned by another UID** (for example created by root on the host): the
  container stops at startup with `ERROR: not writable by ankerctl` and these two ways out:
  1. give the directory to the container's UID once on the host: `sudo chown -R 1000:1000 <dir>`
     (or your `UID`/`GID` build arguments); or
  2. start the container as root once. With compose, add to the service:

     ```yaml
     user: "0:0"
     cap_add:
         - CHOWN
         - DAC_READ_SEARCH
         - SETUID
         - SETGID
     ```

     The entrypoint then gives the volumes to `ankerctl` (only entries it does not own yet) and
     runs ankerctl as `ankerctl`. Remove the lines again afterwards. `docker run --user 0` does
     the same with Docker's default capabilities.

`docker-import.sh` works with the unprivileged container: it streams the login file in as
`ankerctl` (mode 0600), imports it with TLS verification and deletes it again.

### Customizing UID/GID

The Docker container runs as a non-root user `ankerctl` (UID/GID 1000 by default).
If your host user has different IDs, customize them in `docker-compose.yaml`:

```yaml
build:
    context: .
    args:
        UID: 1001   # your host UID (run: id -u)
        GID: 1001   # your host GID (run: id -g)
```

Or build directly:

```sh
docker compose build --build-arg UID=$(id -u) --build-arg GID=$(id -g)
```

### Enabling API Key Authentication

By default, the web server is open (no authentication). To enable API key authentication, set the `ANKERCTL_API_KEY` environment variable in `docker-compose.yaml`:

```yaml
environment:
    - FLASK_HOST=127.0.0.1
    - FLASK_PORT=4470
    - ANKERCTL_API_KEY=your-secret-key-here
```

When set, all API endpoints require authentication via one of:

- **Slicer:** Set the API key as `X-Api-Key` header (OctoPrint-compatible)
- **Browser:** Append `?apikey=your-secret-key-here` to the URL once — a session cookie will be set automatically

## Firewall (ufw / Linux host)

The Docker compose stack uses `network_mode: host`, so the container shares the host's network namespace and the host firewall applies. If you run `ufw` (or any stateful firewall) with the default-deny-incoming policy, the printer's PPPP responses are dropped silently and discovery hangs.

Allow the LAN PPPP port:

```sh
sudo ufw allow in proto udp to any port 32108
```

This single rule covers both LAN discovery (broadcast) and the LAN session — both sockets bind locally to UDP `32108` since the fix for [issue #77](https://github.com/Django1982/ankermake-m5-protocol/issues/77). For the full background see the **Networking and firewalls** section in the main [README](../README.md#networking-and-firewalls).
