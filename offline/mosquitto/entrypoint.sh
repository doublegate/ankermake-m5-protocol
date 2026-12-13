#!/bin/sh
# Entrypoint of the offline stack's Mosquitto container (docker-compose_offline.yaml; T-08.2-09).
#
# Mosquitto (2.0.16 and later) warns when its password file or ACL is readable by others, or is
# not owned by the user and group it runs as (1883:1883 in the eclipse-mosquitto image), and
# says future versions will refuse such files. On the host both files belong to whoever ran
# offline/setup-users.sh (0600), and the config directory is mounted read-only. So this script,
# running as root in the container before Mosquitto drops to its user, copies them into
# /mosquitto/auth (a tmpfs) owned by that user with mode 0600, and starts Mosquitto, which
# reads them from there (mosquitto.conf: password_file, acl_file). No sudo, chown or chgrp is
# needed on the host, and every restart of the container picks up the current files.
set -eu

SRC=/mosquitto/config
DST=/mosquitto/auth
MOSQUITTO_UID=${MOSQUITTO_UID:-1883}
MOSQUITTO_GID=${MOSQUITTO_GID:-1883}

if [ "$(id -u)" != 0 ]; then
    echo "ERROR: $0 must start as root (it hands the broker accounts to UID $MOSQUITTO_UID)" >&2
    exit 1
fi
if [ ! -f "$SRC/passwd" ]; then
    echo "ERROR: no password file at $SRC/passwd: run offline/setup-users.sh first" >&2
    exit 1
fi
ACL="$SRC/acl.generated"
if [ ! -f "$ACL" ]; then
    # The shipped default admits nothing but the health check: the broker runs, nobody else can
    # use a topic until the per-printer ACL exists.
    echo "WARNING: no $ACL: using the default ACL, which grants no printer topics." \
        "Run offline/setup-users.sh (after adding the printer's account) and restart." >&2
    ACL="$SRC/acl"
fi

umask 077
mkdir -p "$DST"
cp "$SRC/passwd" "$DST/passwd"
cp "$ACL" "$DST/acl"
chown "$MOSQUITTO_UID:$MOSQUITTO_GID" "$DST" "$DST/passwd" "$DST/acl"
chmod 700 "$DST"
chmod 600 "$DST/passwd" "$DST/acl"

exec /docker-entrypoint.sh "$@"
