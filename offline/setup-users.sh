#!/usr/bin/env bash
# Broker accounts for the offline stack (OPS-19): ankerctl's and the container health check's.
#
#   bash offline/setup-users.sh
#
# Generates a random password for each account into offline/mosquitto/secrets/<name>.password
# (0600; never printed) and adds its hash to offline/mosquitto/config/passwd. An account that
# already has a password file is left alone. The printer's account is added separately, from
# what the printer itself sends (documentation/local-mqtt-broker.md, "Printer account").
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
TOOL="$HERE/../scripts/mqtt_broker_tool.py"
PASSWD="$HERE/mosquitto/config/passwd"
SECRETS="$HERE/mosquitto/secrets"

umask 077
mkdir -p "$SECRETS"
chmod 700 "$SECRETS"

for account in ankerctl healthcheck; do
    if [ -f "$SECRETS/$account.password" ]; then
        echo "$account: password file exists, left as it is"
        continue
    fi
    python3 "$TOOL" passwd "$PASSWD" "$account" --generate "$SECRETS/$account.password"
done

# The ankerctl container runs as UID 1000 (the image's ankerctl user; set ANKERCTL_UID when the
# image was built with another UID) and must read its own password file, which stays 0600.
ANKERCTL_UID=${ANKERCTL_UID:-1000}
if [ "$(stat -c %u "$SECRETS/ankerctl.password")" != "$ANKERCTL_UID" ]; then
    if ! chown "$ANKERCTL_UID" "$SECRETS/ankerctl.password" 2>/dev/null; then
        echo "NOTE: the ankerctl container (UID $ANKERCTL_UID) must be able to read its password. Run:"
        echo "      sudo chown $ANKERCTL_UID \"$SECRETS/ankerctl.password\""
    fi
fi

# Mosquitto in the container (UID/GID 1883) reads the password file through its group; the
# health check runs as root.
chmod 640 "$PASSWD"
if ! chgrp 1883 "$PASSWD" 2>/dev/null; then
    echo "NOTE: Mosquitto (GID 1883 in the container) must be able to read the password file. Run:"
    echo "      sudo chgrp 1883 \"$PASSWD\""
fi
echo "Done. Accounts in $PASSWD: $(cut -d: -f1 "$PASSWD" | tr '\n' ' ')"
