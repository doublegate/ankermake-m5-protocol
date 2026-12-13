#!/usr/bin/env bash
# Local CA and broker certificate for the local MQTT broker (offline stack, OPS-19).
#
#   bash offline/setup-certs.sh [--dir DIR] [--san DNS:name|IP:addr]... [--days N]   first run
#   bash offline/setup-certs.sh --renew [--dir DIR] [--san ...]                        new broker cert
#   bash offline/setup-certs.sh --check [--dir DIR] [--warn-days N]                    expiry check
#
# Writes into DIR (default offline/mosquitto/certs):
#   ca-key.pem      CA private key, 0600 (keep it offline once the broker cert exists)
#   ca-cert.pem     CA certificate, 0644: ankerctl trusts this (ANKERCTL_MQTT_LOCAL_CA_CERT)
#   server-key.pem  broker private key, 0640 (group 1883 = the Mosquitto container user)
#   server-cert.pem broker certificate, 0644
#
# The broker certificate names Anker's MQTT hosts, which the printer resolves to this broker,
# plus localhost, 127.0.0.1 and ::1, which ankerctl connects to with hostname verification on.
# Add names with --san (repeatable), e.g. --san DNS:broker.example --san IP:192.0.2.10.
# For checking a printer's firmware only: --without-anker-names leaves Anker's names out (does the printer
# check the name?) and --days 0 makes a certificate that has already expired (the dates?).
#
# Lifetimes: CA 10 years, broker certificate 825 days. --renew issues a new broker certificate
# from the existing CA (ankerctl keeps trusting it; nothing to change there), --check exits 1
# when it expires within --warn-days (default 30).
#
# What the printer checks is not known yet (sprint 8.1): one M5 firmware (V8111) accepted a
# certificate from a local CA; whether others verify the issuer, the name or the dates is open.
# The generated files are gitignored: back them up somewhere safe.
set -euo pipefail

CERT_DIR="$(dirname "$0")/mosquitto/certs"
MODE=create
SERVER_DAYS=825
CA_DAYS=3650
WARN_DAYS=30
EXTRA_SANS=()
# Anker's MQTT brokers (cli/mqtt.py servertable): the names the printer looks up.
ANKER_NAMES=(make-mqtt.ankermake.com make-mqtt-eu.ankermake.com)

while [ $# -gt 0 ]; do
    case "$1" in
        --dir) CERT_DIR="$2"; shift 2 ;;
        --san)
            case "$2" in
                DNS:?*|IP:?*) EXTRA_SANS+=("$2") ;;
                *) echo "--san takes DNS:<name> or IP:<address>, not '$2'" >&2; exit 2 ;;
            esac
            shift 2 ;;
        --days) SERVER_DAYS="$2"; shift 2 ;;
        --warn-days) WARN_DAYS="$2"; shift 2 ;;
        --without-anker-names) ANKER_NAMES=(); shift ;;
        --renew) MODE=renew; shift ;;
        --check) MODE=check; shift ;;
        -h|--help) sed -n '2,26p' "$0"; exit 0 ;;
        *) echo "unknown option: $1 (see --help)" >&2; exit 2 ;;
    esac
done

case "$SERVER_DAYS$WARN_DAYS" in *[!0-9]*) echo "--days/--warn-days take whole days" >&2; exit 2 ;; esac

mkdir -p "$CERT_DIR"
cd "$CERT_DIR"
umask 077

if [ "$MODE" = check ]; then
    if [ ! -f server-cert.pem ]; then
        echo "No broker certificate in $CERT_DIR" >&2
        exit 1
    fi
    echo "Broker certificate: $(openssl x509 -in server-cert.pem -noout -enddate)"
    if ! openssl x509 -in server-cert.pem -noout -checkend $((WARN_DAYS * 86400)) >/dev/null; then
        echo "It expires within $WARN_DAYS days: run $0 --renew" >&2
        exit 1
    fi
    exit 0
fi

if [ "$MODE" = create ] && [ -f server-cert.pem ]; then
    echo "Certificates already exist in $CERT_DIR: use --renew for a new broker certificate," \
        "or delete them to start a new CA."
    exit 0
fi

if [ ! -f ca-key.pem ]; then
    if [ "$MODE" = renew ]; then
        echo "--renew needs the existing CA (ca-key.pem, ca-cert.pem) in $CERT_DIR" >&2
        exit 1
    fi
    echo "Generating the local CA..."
    openssl req -x509 -newkey rsa:3072 -sha256 -nodes -keyout ca-key.pem -out ca-cert.pem \
        -days "$CA_DAYS" -subj '/CN=ankerctl local MQTT CA/O=ankerctl-offline' \
        -addext 'basicConstraints = critical, CA:TRUE, pathlen:0' \
        -addext 'keyUsage = critical, keyCertSign, cRLSign'
fi

SANS=()
for name in ${ANKER_NAMES[@]+"${ANKER_NAMES[@]}"} localhost; do SANS+=("DNS:$name"); done
SANS+=("IP:127.0.0.1" "IP:::1")
SANS+=(${EXTRA_SANS[@]+"${EXTRA_SANS[@]}"})
SAN_LIST=$(IFS=,; echo "${SANS[*]}")

echo "Generating the broker certificate (${SERVER_DAYS} days)..."
# RSA 2048: what Anker's own broker certificate uses, so the printer's TLS stack handles it.
openssl req -newkey rsa:2048 -sha256 -nodes -keyout server-key.new -out server-csr.pem \
    -subj "/CN=${ANKER_NAMES[0]:-localhost}/O=ankerctl-offline"
cat > server-ext.cnf <<EOF
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth
subjectAltName = ${SAN_LIST}
authorityKeyIdentifier = keyid
EOF
openssl x509 -req -sha256 -in server-csr.pem -CA ca-cert.pem -CAkey ca-key.pem -CAcreateserial \
    -out server-cert.new -days "$SERVER_DAYS" -extfile server-ext.cnf
rm -f server-csr.pem server-ext.cnf

# Private keys are never world-readable (SEC-16, OPS-19). Mosquitto in the container runs as
# UID/GID 1883 and reads the broker key through its group.
mv -f server-key.new server-key.pem
mv -f server-cert.new server-cert.pem
chmod 600 ca-key.pem
chmod 640 server-key.pem
chmod 644 server-cert.pem ca-cert.pem
if ! chgrp 1883 server-key.pem 2>/dev/null; then
    echo "NOTE: Mosquitto (GID 1883 in the container) must be able to read the broker key. Run:"
    echo "      sudo chgrp 1883 \"$CERT_DIR/server-key.pem\""
fi

echo ""
echo "Done. Broker certificate $(openssl x509 -in server-cert.pem -noout -enddate)"
echo "Names: ${SAN_LIST}"
if [ "$MODE" = renew ]; then
    echo "Restart Mosquitto to load it (docker compose -f docker-compose_offline.yaml restart mosquitto-anker)."
fi
