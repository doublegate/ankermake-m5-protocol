#!/bin/sh
# Smoke test of the container images (T-07.3-02, T-07.3-03, T-07.3-06). CI runs it after
# building them; locally:
#
#   docker build -t ankerctl-ci .
#   docker build -t ankerctl-ha-ci --build-arg BUILD_FROM=ankerctl-ci hassio-addon
#   sh scripts/container_smoke.sh ankerctl-ci ankerctl-ha-ci
#
# Checks: the image starts as ankerctl (not root) and answers /api/version; FLASK_HOST decides the
# bind address (127.0.0.1 is not reachable through a published port, the default 0.0.0.0 is);
# the startup warns when it listens beyond loopback without an API key; a volume owned by another
# UID stops a non-root start with instructions, and one root start (the fallback) fixes it; no
# file in the image carries file capabilities; the Home Assistant app image starts as root, runs
# ankerctl as ankerctl with the Supervisor's reduced capability set, and leaves options.json
# to root. DOCKER=podman works too.
set -eu

IMAGE="${1:?usage: $0 IMAGE [HA_IMAGE]}"
HA_IMAGE="${2:-}"
DOCKER="${DOCKER:-docker}"
PREFIX="ankerctl-smoke-$$"
FAILED=0

cleanup() {
    for c in $($DOCKER ps -aq --filter "name=$PREFIX" 2>/dev/null); do
        $DOCKER rm -f "$c" >/dev/null 2>&1 || true
    done
    for v in $($DOCKER volume ls -q --filter "name=$PREFIX" 2>/dev/null); do
        $DOCKER volume rm -f "$v" >/dev/null 2>&1 || true
    done
}
trap cleanup EXIT

pass() { echo "PASS: $*"; }
fail() { echo "FAIL: $*" >&2; FAILED=1; }

free_port() {
    python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])'
}

# Waits until http://127.0.0.1:PORT/api/version answers; prints the body. Fails after ~60 s.
wait_http() {
    port="$1"
    i=0
    while [ $i -lt 60 ]; do
        if body="$(python3 -c 'import sys, urllib.request; print(urllib.request.urlopen(sys.argv[1], timeout=2).read().decode())' "http://127.0.0.1:$port/api/version" 2>/dev/null)"; then
            echo "$body"
            return 0
        fi
        i=$((i + 1))
        sleep 1
    done
    return 1
}

# The user ankerctl's main process runs as: the UID of PID 1 inside the container.
pid1_uid() {
    $DOCKER exec "$1" sh -c 'awk "/^Uid:/{print \$2}" /proc/1/status'
}

# 1. Default start: non-root, answers, warns about 0.0.0.0 without a key.
port="$(free_port)"
c="$PREFIX-default"
$DOCKER run -d --name "$c" -e FLASK_PORT=4470 -p "127.0.0.1:$port:4470" \
    -v "$PREFIX-config:/home/ankerctl/.config/ankerctl" -v "$PREFIX-captures:/captures" \
    -v "$PREFIX-logs:/logs" --cap-drop ALL --security-opt no-new-privileges "$IMAGE" >/dev/null
if wait_http "$port" >/dev/null; then pass "default start answers /api/version"; else fail "default start did not answer"; $DOCKER logs "$c" >&2; fi
uid="$(pid1_uid "$c")"
if [ "$uid" != "0" ]; then pass "ankerctl runs as UID $uid (not root), with no capabilities"; else fail "PID 1 runs as root"; fi
if $DOCKER logs "$c" 2>&1 | grep -q "without an API key"; then pass "warns: 0.0.0.0 without an API key"; else fail "no exposure warning in the log"; fi
if $DOCKER exec "$c" sh -c 'test -w /home/ankerctl/.config/ankerctl && test -w /captures && test -w /logs'; then
    pass "new named volumes are writable by ankerctl"
else
    fail "a new named volume is not writable by ankerctl"
fi
# No file capabilities anywhere (they would fail under a reduced bounding set).
caps="$($DOCKER exec "$c" python3 -c '
import os
hits = []
for root, dirs, files in os.walk("/", onerror=None):
    dirs[:] = [d for d in dirs if os.path.join(root, d) not in ("/proc", "/sys", "/dev")]
    for name in files:
        path = os.path.join(root, name)
        try:
            os.getxattr(path, "security.capability", follow_symlinks=False)
            hits.append(path)
        except OSError:
            pass
print(" ".join(hits))
')"
if [ -z "$caps" ]; then pass "no file capabilities in the image"; else fail "file capabilities on: $caps"; fi
$DOCKER rm -f "$c" >/dev/null

# 2. FLASK_HOST=127.0.0.1 is honoured: the published port reaches nothing (OPS-12).
port="$(free_port)"
c="$PREFIX-loopback"
$DOCKER run -d --name "$c" -e FLASK_HOST=127.0.0.1 -e FLASK_PORT=4470 -p "127.0.0.1:$port:4470" "$IMAGE" >/dev/null
# Wait for the server inside the container, then try from outside.
i=0
until $DOCKER exec "$c" python3 -c 'import urllib.request; urllib.request.urlopen("http://127.0.0.1:4470/api/health", timeout=2)' 2>/dev/null; do
    i=$((i + 1)); [ $i -lt 60 ] || break; sleep 1
done
if python3 -c 'import sys, urllib.request; urllib.request.urlopen(sys.argv[1], timeout=3)' "http://127.0.0.1:$port/api/health" 2>/dev/null; then
    fail "FLASK_HOST=127.0.0.1 still answers through the published port"
elif [ $i -ge 60 ]; then
    fail "FLASK_HOST=127.0.0.1: server did not start"; $DOCKER logs "$c" >&2
else
    pass "FLASK_HOST=127.0.0.1 binds loopback only"
fi
if $DOCKER logs "$c" 2>&1 | grep -q "without an API key"; then fail "loopback start warned about exposure"; else pass "no exposure warning on loopback"; fi
$DOCKER rm -f "$c" >/dev/null

# 3. A config volume owned by another UID: non-root start refuses with instructions; one root
#    start (with the four capabilities) fixes ownership and runs ankerctl unprivileged.
vol="$PREFIX-foreign"
$DOCKER run --rm --user 0 -v "$vol:/v" --entrypoint sh "$IMAGE" -c 'mkdir -p /v/backups && touch /v/backups/old.txt && chown -R 4321:4321 /v' >/dev/null
c="$PREFIX-foreign-user"
if $DOCKER run --name "$c" -v "$vol:/home/ankerctl/.config/ankerctl" "$IMAGE" >/dev/null 2>&1; then
    fail "non-root start succeeded on a foreign-owned volume"
elif $DOCKER logs "$c" 2>&1 | grep -q 'start the container as root once'; then
    pass "non-root start on a foreign-owned volume stops with the migration hint"
else
    fail "non-root start on a foreign-owned volume failed without the hint"; $DOCKER logs "$c" >&2
fi
$DOCKER rm -f "$c" >/dev/null
port="$(free_port)"
c="$PREFIX-foreign-root"
$DOCKER run -d --name "$c" --user 0 --cap-drop ALL --cap-add CHOWN --cap-add DAC_READ_SEARCH \
    --cap-add SETUID --cap-add SETGID --security-opt no-new-privileges -e FLASK_PORT=4470 \
    -p "127.0.0.1:$port:4470" -v "$vol:/home/ankerctl/.config/ankerctl" "$IMAGE" >/dev/null
if wait_http "$port" >/dev/null && [ "$(pid1_uid "$c")" != "0" ]; then
    pass "root fallback fixes the volume and drops to ankerctl"
else
    fail "root fallback did not come up unprivileged"; $DOCKER logs "$c" >&2
fi
$DOCKER rm -f "$c" >/dev/null
c="$PREFIX-foreign-after"
port="$(free_port)"
$DOCKER run -d --name "$c" -e FLASK_PORT=4470 -p "127.0.0.1:$port:4470" -v "$vol:/home/ankerctl/.config/ankerctl" "$IMAGE" >/dev/null
if wait_http "$port" >/dev/null; then pass "after the fallback, the volume works without root"; else fail "volume still unusable after the fallback"; $DOCKER logs "$c" >&2; fi
$DOCKER rm -f "$c" >/dev/null

# 4. The Home Assistant app image, as the Supervisor runs it (host network in reality; a
#    published port here), without NET_RAW, MKNOD, AUDIT_WRITE and SETFCAP.
if [ -n "$HA_IMAGE" ]; then
    port="$(free_port)"
    c="$PREFIX-ha"
    data="$PREFIX-ha-data"
    $DOCKER run --rm --user 0 -v "$data:/data" --entrypoint sh "$HA_IMAGE" -c \
        'printf "{\"flask_port\": 4470, \"flask_host\": \"0.0.0.0\"}" > /data/options.json && chmod 600 /data/options.json' >/dev/null
    $DOCKER run -d --name "$c" -p "127.0.0.1:$port:4470" -v "$data:/data" \
        --cap-drop NET_RAW --cap-drop MKNOD --cap-drop AUDIT_WRITE --cap-drop SETFCAP "$HA_IMAGE" >/dev/null
    if wait_http "$port" >/dev/null; then pass "app image answers with the reduced capability set"; else fail "app image did not answer"; $DOCKER logs "$c" >&2; fi
    uid="$(pid1_uid "$c")"
    if [ "$uid" != "0" ]; then pass "app runs ankerctl as UID $uid"; else fail "app runs ankerctl as root"; fi
    owner="$($DOCKER exec "$c" stat -c %u /data/options.json)"
    if [ "$owner" = "0" ]; then pass "options.json stays root's"; else fail "options.json given to UID $owner"; fi
    if [ "$($DOCKER exec "$c" stat -c %U /data/.config/ankerctl)" = "ankerctl" ]; then
        pass "app data under /data belongs to ankerctl"
    else
        fail "app data under /data not owned by ankerctl"
    fi
    $DOCKER rm -f "$c" >/dev/null
fi

if [ "$FAILED" -ne 0 ]; then
    echo "container smoke test FAILED" >&2
    exit 1
fi
echo "container smoke test passed"
