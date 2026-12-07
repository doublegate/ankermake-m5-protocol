#!/bin/sh
set -eu

if [ "$(id -u)" -eq 0 ]; then
    # Volumes and bind mounts can arrive owned by another UID; ankerctl must be able to write
    # its config (keys, tokens, databases), captures and logs.
    for path in /home/ankerctl/.config/ankerctl /captures /logs; do
        if [ -d "$path" ]; then
            echo "Fixing ownership under $path for ankerctl..."
            chown -R ankerctl:ankerctl "$path"
        fi
    done

    exec gosu ankerctl "$@"
fi

exec "$@"
