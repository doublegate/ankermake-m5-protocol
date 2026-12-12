"""Disk-space limits: the free-space floor and byte quotas (T-07.2-01, OPS-06, FEAT-05).

On a Raspberry Pi everything ankerctl stores (the G-code archive, timelapse frames and
videos, logs, the SQLite databases) shares one SD card. A full card breaks the databases, so
optional media writes stop below a free-space floor (``ANKERCTL_MIN_FREE_MB``) and the
archive and the timelapse folder can be held to a byte quota (``PRINT_HISTORY_MAX_ARCHIVE_MB``,
``TIMELAPSE_MAX_STORAGE_MB``; 0, the default, means no quota, so an upgrade deletes nothing).
"""

import logging
import os
import shutil
import stat
import threading

from cli.env import env_int

MB = 1024 * 1024

# Free space kept on a filesystem before writing an optional file (an archived upload, a
# timelapse frame or video). 64 MB is what the G-code archive kept before it was configurable.
DEFAULT_MIN_FREE_MB = 64


def min_free_bytes() -> int:
    """The free-space floor in bytes (``ANKERCTL_MIN_FREE_MB``, 0 disables it)."""
    return int(env_int("ANKERCTL_MIN_FREE_MB", DEFAULT_MIN_FREE_MB, min_value=0) or 0) * MB


def archive_quota_bytes() -> int:
    """``PRINT_HISTORY_MAX_ARCHIVE_MB`` in bytes; 0 (the default) means no quota."""
    return int(env_int("PRINT_HISTORY_MAX_ARCHIVE_MB", 0, min_value=0) or 0) * MB


def timelapse_quota_bytes() -> int:
    """``TIMELAPSE_MAX_STORAGE_MB`` in bytes; 0 (the default) means no quota."""
    return int(env_int("TIMELAPSE_MAX_STORAGE_MB", 0, min_value=0) or 0) * MB


def free_bytes(path: str | os.PathLike[str]) -> int | None:
    """Free bytes on the filesystem holding ``path``; None when it cannot be measured."""
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return None


def has_room(path: str | os.PathLike[str], needed: int = 0) -> bool:
    """Whether ``needed`` bytes fit on ``path``'s filesystem above the free-space floor.

    A filesystem that cannot be measured counts as having room: the write itself then fails
    or succeeds as it did before the floor existed.
    """
    free = free_bytes(path)
    return free is None or free >= needed + min_free_bytes()


def tree_size(path: str | os.PathLike[str]) -> int:
    """Bytes in the regular files at or under ``path``; symbolic links are not followed."""
    try:
        st = os.lstat(path)
    except OSError:
        return 0
    if stat.S_ISREG(st.st_mode):
        return st.st_size
    if not stat.S_ISDIR(st.st_mode):
        return 0
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                st = os.lstat(os.path.join(root, name))
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                total += st.st_size
    return total


class LowSpaceNotice:
    """Logs a low-space warning once, and again only after space has recovered in between."""

    def __init__(self, log: logging.Logger, what: str) -> None:
        self._log = log
        self._what = what
        self._low = False
        self._lock = threading.Lock()

    def check(self, path: str | os.PathLike[str], needed: int = 0) -> bool:
        """``has_room(path, needed)``, logging the first refusal and the recovery."""
        room = has_room(path, needed)
        with self._lock:
            if room == (not self._low):
                return room
            self._low = not room
        if room:
            self._log.info("%s: free space recovered; writing again", self._what)
        else:
            self._log.warning(
                "%s: not writing, less than %d MB would stay free on that filesystem (ANKERCTL_MIN_FREE_MB)",
                self._what,
                min_free_bytes() // MB,
            )
        return room
