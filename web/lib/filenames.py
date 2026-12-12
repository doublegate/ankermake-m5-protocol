"""One sanitizer for names that become file or directory names (BUG-19).

Print-job names come from slicers and the printer: they may be Windows paths, contain "..",
or be long runs of 3- and 4-byte UTF-8 characters. Used as-is in timelapse and snapshot names
they produced files the download and delete routes refuse (".."), host paths in names
(backslashes are not separators on Linux), and ENAMETOOLONG (the 255-byte limit is in bytes).
"""

import re

# Room left for the "<printer scope>_" prefix, "_<timestamp>" and an extension within the
# 255-byte name limit of common Linux file systems.
MAX_NAME_BYTES = 120


def safe_name(name: object, default: str = "print", max_bytes: int = MAX_NAME_BYTES) -> str:
    """A file-name-safe form of ``name``: its last path component (either separator), letters
    and digits of any script plus "-_.", no "..", no leading or trailing dot, at most
    ``max_bytes`` bytes of UTF-8 (never cut inside a character)."""
    base = re.split(r"[\\/]", str(name or ""))[-1].strip()
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in base)
    safe = re.sub(r"\.{2,}", ".", safe).strip(".")
    encoded = safe.encode("utf-8")
    if len(encoded) > max_bytes:
        safe = encoded[:max_bytes].decode("utf-8", "ignore").rstrip(".")
    return safe or default
