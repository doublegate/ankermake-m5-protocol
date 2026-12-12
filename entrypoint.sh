#!/bin/sh
set -eu

# The image starts as the ankerctl user (Dockerfile `USER ankerctl`). Started as root instead
# (`--user 0`, compose `user: "0:0"`, the Home Assistant add-on), this is the fallback for volumes
# and bind mounts owned by another UID: it gives them to ankerctl, then drops to it with gosu.
DATA_DIRS="/home/ankerctl/.config/ankerctl /captures /logs"

if [ "$(id -u)" -eq 0 ]; then
    # Root needs CAP_CHOWN, and CAP_DAC_READ_SEARCH to reach paths under /home/ankerctl (mode
    # 0700) at all: without it the config directory is invisible here, which is reported instead
    # of silently skipped. Only entries not already owned by ankerctl are changed, so a restart
    # writes no metadata when nothing is wrong.
    for path in $DATA_DIRS; do
        if [ -d "$path" ]; then
            if [ -n "$(find "$path" \( ! -user ankerctl -o ! -group ankerctl \) -print -quit 2>/dev/null)" ]; then
                echo "Fixing ownership under $path for ankerctl..."
                find "$path" \( ! -user ankerctl -o ! -group ankerctl \) -exec chown -h ankerctl:ankerctl {} + ||
                    echo "WARNING: could not give $path to ankerctl; ankerctl may be unable to write there" >&2
            fi
        elif [ "${path#/home/ankerctl/}" != "$path" ] && ! ls /home/ankerctl >/dev/null 2>&1; then
            echo "WARNING: cannot inspect $path (add the DAC_READ_SEARCH capability); ownership not checked" >&2
        fi
    done

    exec gosu ankerctl "$@"
fi

# Started as ankerctl: a volume it cannot write is reported with the way out, instead of
# failing later on the first write of a key, token or database.
unwritable=""
for path in $DATA_DIRS; do
    if [ -d "$path" ]; then
        if ! [ -w "$path" ]; then
            unwritable="$unwritable $path"
        elif [ -n "$(find "$path" ! -user "$(id -u)" -print -quit 2>/dev/null)" ]; then
            echo "WARNING: $path holds files owned by another user; ankerctl may be unable to update them" >&2
        fi
    fi
done
if [ -n "$unwritable" ]; then
    uid="$(id -u)"
    gid="$(id -g)"
    echo "ERROR: not writable by ankerctl (UID $uid):$unwritable" >&2
    echo "  These volumes belong to another user, e.g. bind mounts or volumes from an older setup." >&2
    echo "  Either give them to UID $uid once on the host:  chown -R $uid:$gid <host directory>" >&2
    echo "  or start the container as root once (docker run --user 0, or compose user: \"0:0\" with" >&2
    echo "  the CHOWN, DAC_READ_SEARCH, SETUID and SETGID capabilities): the entrypoint then fixes" >&2
    echo "  the ownership and runs ankerctl as UID $uid. See documentation/install-from-docker.md." >&2
    exit 1
fi

exec "$@"
