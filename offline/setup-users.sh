#!/usr/bin/env bash
# Broker accounts for the offline stack (OPS-19): ankerctl's and the container health check's.
#
#   bash offline/setup-users.sh
#
# Generates a random password for each account into offline/mosquitto/secrets/<name>.password
# (0600; never printed) and adds its hash to offline/mosquitto/config/passwd. An account that
# already has a password file is left alone. The printer's account is added separately, from
# what the printer itself sends (documentation/local-mqtt-broker.md, "Printer account").
#
# Then writes offline/mosquitto/config/acl.generated (0600) from the printer accounts in the
# password file (T-08.2-09): each eufy_fdm_<serial> account may use its own printer's topics
# only, ankerctl's account every printer's. Run this again after adding or replacing a printer
# account, then restart Mosquitto.
#
# Both files stay yours, mode 0600: the Mosquitto container copies them to its own user at
# start (offline/mosquitto/entrypoint.sh), so no sudo is needed for them.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
TOOL="$HERE/../scripts/mqtt_broker_tool.py"
PASSWD="$HERE/mosquitto/config/passwd"
SECRETS="$HERE/mosquitto/secrets"
ACL="$HERE/mosquitto/config/acl.generated"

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

# Private to the operator: the container's entrypoint hands a copy to Mosquitto's user.
chmod 600 "$PASSWD"
python3 "$TOOL" acl "$PASSWD" "$ACL"
echo "Done. Accounts in $PASSWD: $(cut -d: -f1 "$PASSWD" | tr '\n' ' ')"
