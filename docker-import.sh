#!/bin/sh

set -e

if [ $# -eq 0 ]; then
    CONTAINER="ankerctl"
elif [ $# -eq 1 ]; then
    CONTAINER="$1"
else
    echo "usage: $0 [container-name]"
    echo ""
    echo "  Attempt to auto-import eufyMake Studio / AnkerMake Slicer credentials"
    echo "  ('login.json') into the specified docker container."
    echo ""
    echo "  Container name default to 'ankerctl' if unspecified."
    exit 1
fi

if [ "$(docker container inspect -f "{{.State.Status}}" "${CONTAINER}")" != "running" ]; then
    echo ""
    echo ">> Container ${CONTAINER} is not running. Please start container before running this script! <<"
    exit 1
fi


WINEPREFIX=${WINEPREFIX:-$HOME/.wine}

for root in "${APPDATA}" "${HOME}"; do
    for prefix in "Library/Application Support" "$WINEPREFIX/drive_c/users/${USER}/AppData/Local" "$WINEPREFIX/drive_c/users/${USER}/AppData/Roaming"; do
        for suffix in "eufyMake Studio Profile/cache/offline/user_info" "AnkerMake/AnkerMake_64bit_fp/login.json" "Ankermake/AnkerMake_64bit_fp/login.json"; do
            name="$root/$prefix/$suffix";
            if [ -f "${name}" ]; then
                echo "** Importing ${name} credentials **";
                # A unique path inside the container, removed afterwards: the file is credential
                # material. The copied file is the one imported (user_info included), and TLS is
                # verified (no -k) (SEC-16).
                dest="/tmp/ankerctl-import-$$"
                # Streamed in and written by ankerctl itself (mode 0600), so no chown is needed:
                # the image starts as ankerctl and the compose files drop every capability, so
                # neither root in the container nor `docker cp`'s ownership can be relied on (OPS-12).
                docker exec -i -u ankerctl "${CONTAINER}" sh -c 'umask 077 && cat > "$1"' _ "${dest}" < "${name}"
                if docker exec -u ankerctl "${CONTAINER}" /app/ankerctl.py config import "${dest}"; then
                    docker exec -u ankerctl "${CONTAINER}" rm -f "${dest}"
                    echo "Configuration imported successfully. Restarting container..."
                    docker restart "${CONTAINER}"
                    exit $?
                else
                    docker exec -u ankerctl "${CONTAINER}" rm -f "${dest}"
                    echo "Configuration import failed :("
                fi
            else
                echo "** No ${name} credentials detected **";
            fi
        done
    done
done
