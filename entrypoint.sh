#!/bin/sh
set -eu

if [ "$(id -u)" -eq 0 ]; then
    # Volumes and bind mounts can arrive owned by another UID; ankerctl must be able to write
    # its config (keys, tokens, databases), captures and logs. Root needs CAP_CHOWN, and
    # CAP_DAC_READ_SEARCH to reach paths under /home/ankerctl (mode 0700) at all: without it the
    # config directory is invisible here, which is reported instead of silently skipped.
    for path in /home/ankerctl/.config/ankerctl /captures /logs; do
        if [ -d "$path" ]; then
            echo "Fixing ownership under $path for ankerctl..."
            chown -R ankerctl:ankerctl "$path" ||
                echo "WARNING: could not give $path to ankerctl; ankerctl may be unable to write there" >&2
        elif [ "${path#/home/ankerctl/}" != "$path" ] && ! ls /home/ankerctl >/dev/null 2>&1; then
            echo "WARNING: cannot inspect $path (add the DAC_READ_SEARCH capability); ownership not checked" >&2
        fi
    done

    exec gosu ankerctl "$@"
fi

exec "$@"
