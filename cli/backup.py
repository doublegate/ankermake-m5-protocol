"""Backup archive of the ankerctl configuration and databases (FEAT-12, OPS-18).

Format, version 1:

* A plain archive is a ZIP file holding ``manifest.json`` (format name, version, creation
  time, SHA-256 of every other member), ``default.json`` (the config, as stored) and, when
  present, ``history.db`` and ``filament.db``. The databases are taken with the SQLite online
  backup API, never by copying the files of a live WAL database, and are converted to
  rollback-journal mode so each one is a single self-contained file.
* An encrypted archive wraps that ZIP:
  ``MAGIC | version (1) | log2(N) (1) | r (1) | p (1) | salt (16) | nonce (12) | ciphertext | tag (16)``.
  The key is scrypt(passphrase, salt, N, r, p) and the cipher AES-256-GCM, with every header
  byte before the ciphertext as associated data, so a changed parameter fails authentication.

A restore validates everything first (manifest checksums, a well-formed config, each database
non-empty, intact and holding its table), stages the databases, saves the replaced state as a
pre-import archive, and then switches. If switching fails, the databases already switched are
put back from that archive and the error names it: a restore is all or nothing.

The archive holds the printer's MQTT and PPPP keys. Files are written 0600 and no secret value
is ever logged or put into an error message.
"""

import contextlib
import errno
import hashlib
import io
import json
import logging
import os
import re
import shutil
import sqlite3
import struct
import tempfile
import time
import uuid
import zipfile
import zlib
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from Cryptodome.Cipher import AES
from Cryptodome.Protocol.KDF import scrypt
from Cryptodome.Random import get_random_bytes

if TYPE_CHECKING:  # cli.config imports this module; at run time restore() gets the manager
    from cli.config import AnkerConfigManager

log = logging.getLogger("cli.backup")

FORMAT_NAME = "ankerctl-backup"
FORMAT_VERSION = 1
CONFIG_MEMBER = "default.json"
DATABASE_MEMBERS = ("history.db", "filament.db")
# The table each database must hold (web/service/history.py, web/service/filament.py).
DATABASE_TABLES = {"history.db": "print_history", "filament.db": "filaments"}
MANIFEST_MEMBER = "manifest.json"
# Small state files of the OctoPrint-compatible layer (ADR 0014). The UUID (Home Assistant's
# unique ID, no secret) goes into every archive. The application-key store and its HMAC secret go
# only into encrypted exports and the local pre-import archive: with the secret, the stored
# records yield every key's webcam token. camera_token.key and flask_secret.key stay out of every
# archive (regenerated on start).
UUID_MEMBER = "octoprint_upnp_uuid"
APP_KEYS_MEMBER = "octoprint_app_keys.json"
APP_KEYS_SECRET_MEMBER = "octoprint_app_keys.secret"  # noqa: S105 -- a file name, not a secret
SECRET_FILE_MEMBERS = (APP_KEYS_MEMBER, APP_KEYS_SECRET_MEMBER)
FILE_MEMBERS = (UUID_MEMBER, *SECRET_FILE_MEMBERS)
MAX_FILE_MEMBER_BYTES = 256 * 1024
# The key store's rules, as web/appkeys.py has them (this module must not import the web package;
# tests/test_backup_octoprint_state.py keeps both in step).
APP_KEY_SCOPES = ("read", "files", "control")
MAX_APP_KEYS = 32
MAX_APP_KEY_NAME = 64

MAGIC = b"ANKCTLBK"
ENVELOPE_VERSION = 1
_HEADER = struct.Struct(">8sBBBB16s12s")
_TAG_BYTES = 16
SCRYPT_LOG2_N = 15  # N = 32768, r = 8: 32 MiB and well under a second on a Raspberry Pi 3B
SCRYPT_R = 8
SCRYPT_P = 1
MIN_PASSPHRASE_LENGTH = 12
PASSPHRASE_ENVVAR = "ANKERCTL_BACKUP_PASSPHRASE"  # noqa: S105 -- the name of an environment variable, not a secret

MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
MAX_UNPACKED_BYTES = 64 * 1024 * 1024  # all members together, after decompression
MAX_KDF_MEMORY_BYTES = 64 * 1024 * 1024

PREVIOUS_BACKUP_DIR = "backups"
MQTT_KEY_LENGTHS = (16, 24, 32)  # AES-128/192/256


class BackupError(Exception):
    """A backup could not be written or read. Messages never contain secret values."""


class ConfirmationRequired(BackupError):
    """Restoring would replace an existing configuration and the caller has not confirmed."""


class TargetExistsError(BackupError):
    """The output file already exists; it is never overwritten."""


# --- export ----------------------------------------------------------------------------------


_LOCK_WAIT_SEC = 10  # how long to wait for another connection's lock before giving up
# Step results of a backup that is waiting for another connection's lock (sqlite3 exports both).
_SQLITE_BUSY_CODES = (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def _keep_wal_copy(wal):
    """A private, fsynced copy of a non-empty WAL next to it (never in memory), or None."""
    try:
        if not wal.is_file() or wal.is_symlink() or wal.stat().st_size == 0:
            return None
    except OSError:
        return None
    fd, name = tempfile.mkstemp(dir=wal.parent, prefix=f".{wal.name}.", suffix=".keep")  # 0600
    try:
        with os.fdopen(fd, "wb") as dst, open(wal, "rb") as src:
            shutil.copyfileobj(src, dst, 1024 * 1024)
            dst.flush()
            os.fsync(dst.fileno())
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(name)
        raise
    return Path(name)


def _put_wal_back(copy, wal):
    """Restore ``wal`` from ``copy`` if it is gone; return the copy's path if it must be kept.

    os.link is atomic, never replaces an existing name and does not follow a symlink there.
    """
    if not os.path.lexists(wal):
        try:
            os.link(copy, wal)
        except OSError:
            return copy  # keep the only complete copy and say where it is
        with contextlib.suppress(OSError):
            dir_fd = os.open(wal.parent, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
    with contextlib.suppress(OSError):
        os.unlink(copy)
    return None


def _is_busy(err):
    """True for a lock or busy error: transient, never a sign of corruption."""
    if getattr(err, "sqlite_errorcode", None) in (5, 6):  # SQLITE_BUSY, SQLITE_LOCKED (3.11+)
        return True
    text = str(err).lower()
    return "locked" in text or "busy" in text


def _busy_error(name):
    return BackupError(f"{name} is busy (another connection holds a lock); nothing was changed, try again")


def _snapshot_database(src_path, dst_path):
    """Copy a live SQLite database consistently with the online backup API."""
    src = sqlite3.connect(src_path, timeout=_LOCK_WAIT_SEC)
    try:
        # The backup API retries a locked source forever; a plain read waits at most
        # _LOCK_WAIT_SEC and raises "database is locked" instead.
        src.execute("SELECT count(*) FROM sqlite_master").fetchone()
        dst = sqlite3.connect(dst_path)
        try:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")
            dst.commit()
        finally:
            dst.close()
    finally:
        src.close()


def _too_large(name):
    return BackupError(f"{name} is too large to back up (limit {MAX_UNPACKED_BYTES // (1024 * 1024)} MB in total)")


def build_archive(
    config_root: str | os.PathLike[str],
    require_config: bool = True,
    best_effort: bool = False,
    include_secrets: bool = False,
) -> bytes:
    """Return the plain (unencrypted) archive of ``config_root`` as bytes.

    ``best_effort`` is for the pre-import safety copy: a database SQLite cannot read (for
    example after a power loss) is archived as its raw bytes with a warning instead of
    aborting, so a broken install can still be restored over. ``include_secrets`` adds the
    OctoPrint application-key store (encrypted exports and the pre-import copy only).
    """
    config_root = Path(config_root)
    config_path = config_root / CONFIG_MEMBER
    members = {}
    if config_path.is_file():
        members[CONFIG_MEMBER] = config_path.read_bytes()
    elif require_config:
        raise BackupError("No configuration to export: run 'config login', 'config import' or 'config manual' first")

    for name in FILE_MEMBERS if include_secrets else (UUID_MEMBER,):
        path = config_root / name
        if path.is_file() and not path.is_symlink() and path.stat().st_size <= MAX_FILE_MEMBER_BYTES:
            members[name] = path.read_bytes()
    # One without the other is useless in an export: both or neither. The pre-import copy keeps
    # whatever exists, so a failed restore puts back exactly what was there.
    if include_secrets and not best_effort and not all(name in members for name in SECRET_FILE_MEMBERS):
        for name in SECRET_FILE_MEMBERS:
            members.pop(name, None)

    total = sum(len(data) for data in members.values())
    with tempfile.TemporaryDirectory(prefix=".backup-", dir=config_root) as tmp:
        for name in DATABASE_MEMBERS:
            path = config_root / name
            if not path.is_file():
                continue
            # Refuse by size before reading anything into memory.
            if total + path.stat().st_size > MAX_UNPACKED_BYTES:
                raise _too_large(name)
            data = _archive_database(config_root, name, Path(tmp) / name, total, best_effort)
            total += len(data)
            if total > MAX_UNPACKED_BYTES:
                raise _too_large(name)
            members[name] = data

    return _write_archive(members, total)


def _archive_database(config_root: Path, name: str, snapshot: Path, total: int, best_effort: bool) -> bytes:
    """The bytes ``build_archive`` stores for database ``name``: a consistent SQLite snapshot,
    or (``best_effort``) the raw file when SQLite cannot read it."""
    path = config_root / name
    wal = Path(f"{path}-wal")
    # Copy first (on disk, never into memory): SQLite may delete the WAL of a file it
    # cannot open, and the WAL holds the newest commits.
    if best_effort:
        _check_wal_spares(config_root, name, wal)
    wal_copy = _keep_wal_copy(wal) if best_effort else None
    keep_copy = False
    try:
        try:
            _snapshot_database(path, snapshot)
            # The snapshot includes uncheckpointed WAL pages, so check its own size too.
            if total + snapshot.stat().st_size > MAX_UNPACKED_BYTES:
                raise _too_large(name)
            return snapshot.read_bytes()
        except sqlite3.Error as err:
            if _is_busy(err):
                raise _busy_error(name) from err
            if not best_effort:
                raise BackupError(f"Could not read {name}: {err}") from err
            if wal_copy is not None:
                # The newest commits are in the WAL; the main file alone would be an
                # incomplete safety copy. Put the WAL back if SQLite removed it.
                kept = _put_wal_back(wal_copy, wal)
                keep_copy = kept is not None
                raise _lost_wal_error(name, kept) from err
            log.warning("%s could not be read by SQLite (%s); keeping its raw bytes in the safety copy", name, err)
            return path.read_bytes()
    finally:
        # Only delete here: after a good snapshot SQLite may have checkpointed and
        # removed the WAL, and putting a stale one back would be harmful.
        if wal_copy is not None and not keep_copy:
            with contextlib.suppress(OSError):
                os.unlink(wal_copy)


def _check_wal_spares(config_root: Path, name: str, wal: Path) -> None:
    for spare in sorted(Path(config_root).glob(f".{name}-wal.*.keep")):
        if os.path.lexists(wal):
            # The live WAL is authoritative; a spare beside it is a leftover from a
            # process that stopped before cleaning up, never something to restore.
            log.warning("Removing stale write-ahead log copy %s (the live %s-wal is present)", spare.name, name)
            with contextlib.suppress(OSError):
                os.unlink(spare)
            continue
        raise BackupError(
            f"A write-ahead log copy of {name} awaits recovery ({spare.name}) and {name}-wal "
            f"is missing: rename the copy to {name}-wal before starting ankerctl, then try again"
        )


def _lost_wal_error(name: str, kept: Path | None) -> BackupError:
    if kept is not None:
        return BackupError(
            f"{name} could not be read and SQLite removed its write-ahead log, which could "
            f"not be put back. Its copy is kept as {kept.name} in the config directory: "
            f"rename it to {name}-wal before starting ankerctl again. Nothing else was changed."
        )
    return BackupError(
        f"{name} could not be read and has a write-ahead log the safety copy cannot "
        "hold; nothing was changed. Stop ankerctl and try again."
    )


def _write_archive(members: dict[str, bytes], total: int) -> bytes:
    manifest = {
        "format": FORMAT_NAME,
        "version": FORMAT_VERSION,
        "created": datetime.now(UTC).isoformat(timespec="seconds"),
        "files": {name: hashlib.sha256(data).hexdigest() for name, data in members.items()},
    }
    manifest_bytes = (json.dumps(manifest, indent=2) + "\n").encode()
    # read_archive counts the manifest against the same limit.
    if total + len(manifest_bytes) > MAX_UNPACKED_BYTES:
        raise _too_large("The backup")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(MANIFEST_MEMBER, manifest_bytes)
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _check_passphrase(passphrase):
    if not isinstance(passphrase, str) or len(passphrase) < MIN_PASSPHRASE_LENGTH:
        raise BackupError(f"The passphrase must be at least {MIN_PASSPHRASE_LENGTH} characters")


def _kdf_parameters_ok(log2_n, r, p):
    """Accept scrypt N in [2^14, 2^16], r <= 8, p == 1 and at most 64 MiB of scrypt memory."""
    return 14 <= log2_n <= 16 and 1 <= r <= 8 and p == 1 and 128 * r * (1 << log2_n) * p <= MAX_KDF_MEMORY_BYTES


def _derive_key(passphrase, salt, log2_n, r, p):
    return scrypt(passphrase.encode("utf-8"), salt, 32, N=1 << log2_n, r=r, p=p)


def encrypt(data: bytes, passphrase: str) -> bytes:
    """Wrap ``data`` in the passphrase-encrypted envelope."""
    _check_passphrase(passphrase)
    salt = get_random_bytes(16)
    nonce = get_random_bytes(12)
    header = _HEADER.pack(MAGIC, ENVELOPE_VERSION, SCRYPT_LOG2_N, SCRYPT_R, SCRYPT_P, salt, nonce)
    cipher = AES.new(_derive_key(passphrase, salt, SCRYPT_LOG2_N, SCRYPT_R, SCRYPT_P), AES.MODE_GCM, nonce=nonce)
    cipher.update(header)
    ciphertext, tag = cipher.encrypt_and_digest(data)
    return header + ciphertext + tag


def is_encrypted(blob: bytes) -> bool:
    return blob[: len(MAGIC)] == MAGIC


def decrypt(blob: bytes, passphrase: str | None) -> bytes:
    """Open an encrypted envelope; raise BackupError on a wrong passphrase or any damage."""
    if len(blob) < _HEADER.size + _TAG_BYTES or not is_encrypted(blob):
        raise BackupError("Not an encrypted ankerctl backup")
    _magic, version, log2_n, r, p, salt, nonce = _HEADER.unpack_from(blob)
    if version != ENVELOPE_VERSION:
        raise BackupError(f"Unsupported backup encryption version {version}")
    # The parameters come from the file: only a narrow range around what the exporter writes
    # is accepted, checked before any key derivation, so a crafted archive cannot demand
    # gigabytes of memory or minutes of CPU on a Raspberry Pi.
    if not _kdf_parameters_ok(log2_n, r, p):
        raise BackupError("Unsupported archive parameters (key derivation)")
    if not isinstance(passphrase, str) or not passphrase:
        raise BackupError("This backup is encrypted: a passphrase is required")
    header = blob[: _HEADER.size]
    ciphertext = blob[_HEADER.size : -_TAG_BYTES]
    tag = blob[-_TAG_BYTES:]
    cipher = AES.new(_derive_key(passphrase, salt, log2_n, r, p), AES.MODE_GCM, nonce=nonce)
    cipher.update(header)
    try:
        return cipher.decrypt_and_verify(ciphertext, tag)
    except ValueError:
        raise BackupError("Wrong passphrase, or the backup is damaged") from None


def _package(config_root, passphrase):
    # Cheapest checks first: the passphrase before any snapshot, the plain size before scrypt.
    if passphrase is not None:
        _check_passphrase(passphrase)
    plain = build_archive(config_root, include_secrets=passphrase is not None)
    if len(plain) > MAX_ARCHIVE_BYTES:
        raise BackupError(f"The backup is larger than {MAX_ARCHIVE_BYTES // (1024 * 1024)} MB")
    with zipfile.ZipFile(io.BytesIO(plain)) as zf:
        files = sorted(n for n in zf.namelist() if n != MANIFEST_MEMBER)
    data = encrypt(plain, passphrase) if passphrase is not None else plain
    if len(data) > MAX_ARCHIVE_BYTES:
        raise BackupError(f"The backup is larger than {MAX_ARCHIVE_BYTES // (1024 * 1024)} MB")
    return data, files


def export_bytes(config_root: str | os.PathLike[str], passphrase: str | None = None) -> bytes:
    """Return the archive, encrypted when a passphrase is given."""
    return _package(config_root, passphrase)[0]


# Hard links are refused by FAT/exFAT and some network file systems.
_NO_HARDLINK_ERRNOS = {errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EXDEV, errno.EMLINK, errno.ENOSYS}


def _write_exclusive(path, data):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags, 0o600)
    except FileExistsError:
        raise TargetExistsError(f"{path} already exists; choose another file name") from None
    except OSError as err:
        raise BackupError(f"Cannot write {path}: {err.strerror or err}") from None
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
    except OSError as err:
        with contextlib.suppress(OSError):
            os.unlink(path)
        raise BackupError(f"Cannot write {path}: {err.strerror or err}") from None


def write_private_file(path: str | os.PathLike[str], data: bytes) -> None:
    """Create ``path`` 0600 from the first byte; refuse to replace an existing file or symlink.

    The data goes to a 0600 temporary file that is hard-linked into place, so the name never
    shows a partial file. Where hard links are unsupported, the file is created with
    O_EXCL | O_NOFOLLOW instead.
    """
    path = Path(path)
    if os.path.lexists(path):
        raise TargetExistsError(f"{path} already exists; choose another file name")
    tmp_name = None
    try:
        try:
            # NamedTemporaryFile creates the file 0600 (mkstemp): the keys are never world-readable.
            with tempfile.NamedTemporaryFile(
                "wb", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False
            ) as tmp:
                tmp_name = tmp.name
                tmp.write(data)
                tmp.flush()
                os.fsync(tmp.fileno())
        except OSError as err:
            raise BackupError(f"Cannot write {path}: {err.strerror or err}") from None
        try:
            # link() fails if the name appeared meanwhile, unlike replace().
            os.link(tmp_name, path)
        except FileExistsError:
            raise TargetExistsError(f"{path} already exists; choose another file name") from None
        except OSError as err:
            if err.errno not in _NO_HARDLINK_ERRNOS:
                raise BackupError(f"Cannot write {path}: {err.strerror or err}") from None
            _write_exclusive(path, data)
    finally:
        # Every path, success or failure: the temporary copy holds the keys.
        if tmp_name is not None:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)


def export_backup(
    config_root: str | os.PathLike[str], output_path: str | os.PathLike[str], passphrase: str | None = None
) -> dict[str, Any]:
    """Write the archive to ``output_path``; return a summary without secret values."""
    data, files = _package(config_root, passphrase)
    write_private_file(output_path, data)
    return {"files": files, "encrypted": passphrase is not None, "bytes": len(data)}


# --- restore ---------------------------------------------------------------------------------


_ZIP_ERRORS = (
    zipfile.BadZipFile,
    zipfile.LargeZipFile,
    zlib.error,
    EOFError,
    OSError,
    RuntimeError,
    NotImplementedError,
    ValueError,
)


def read_archive(
    blob: bytes, passphrase: str | None = None, require_config: bool = True, capped: bool = True
) -> dict[str, bytes]:
    """Validate an archive and return its members as {name: bytes}.

    Accepts the plain ZIP or the encrypted envelope. Only the known member names are read,
    each against the manifest's SHA-256, so nothing is ever extracted to a path from the file.
    Every malformed input raises BackupError. ``capped=False`` skips the upload size cap, for
    the local pre-import archive (still bounded by MAX_UNPACKED_BYTES).
    """
    if capped and len(blob) > MAX_ARCHIVE_BYTES:
        raise BackupError(f"The backup is larger than {MAX_ARCHIVE_BYTES // (1024 * 1024)} MB")
    if is_encrypted(blob):
        blob = decrypt(blob, passphrase)
    members = _unpack_members(blob)
    _check_manifest(members, require_config)
    return members


def _unpack_members(blob: bytes) -> dict[str, bytes]:
    """The archive's members, read by exact known name within MAX_UNPACKED_BYTES."""
    allowed = {MANIFEST_MEMBER, CONFIG_MEMBER, *DATABASE_MEMBERS, *FILE_MEMBERS}
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            infos = zf.infolist()
            names = [info.filename for info in infos]
            # Exact names only: no directories, absolute paths, "..", duplicates or extras.
            if (
                len(infos) > len(allowed)
                or len(set(names)) != len(names)
                or not set(names) <= allowed
                or MANIFEST_MEMBER not in names
            ):
                raise BackupError("Not an ankerctl backup (unexpected contents)")
            # Declared sizes first (cheap). zipfile also stops at the declared size and then
            # fails the CRC, and the running budget bounds what is actually inflated.
            if sum(info.file_size for info in infos) > MAX_UNPACKED_BYTES:
                raise BackupError("The backup is too large when unpacked")
            members = {}
            budget = MAX_UNPACKED_BYTES
            for info in infos:
                with zf.open(info) as fh:
                    data = fh.read(budget + 1)
                if len(data) > budget:
                    raise BackupError("The backup is too large when unpacked")
                budget -= len(data)
                members[info.filename] = data
    except _ZIP_ERRORS as err:
        raise BackupError(f"Not an ankerctl backup or damaged ({type(err).__name__})") from None
    return members


def _check_manifest(members: dict[str, bytes], require_config: bool) -> None:
    """Remove the manifest from ``members`` and check the rest against it."""
    try:
        manifest = json.loads(members.pop(MANIFEST_MEMBER))
        files = manifest["files"]
        version = manifest["version"]
        if manifest["format"] != FORMAT_NAME or not isinstance(files, dict):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise BackupError("Not an ankerctl backup (invalid manifest)") from None
    if version != FORMAT_VERSION:
        raise BackupError("Unsupported backup format version")
    if set(files) != set(members) or (require_config and CONFIG_MEMBER not in members):
        raise BackupError("The backup is incomplete")
    for name, data in members.items():
        if hashlib.sha256(data).hexdigest() != files[name]:
            raise BackupError(f"{name} in the backup is damaged (checksum mismatch)")


def _config_is_well_formed(cfg):
    from cli.model import Config

    if not isinstance(cfg, Config):
        return False
    if cfg.account is not None and not _account_is_well_formed(cfg.account):
        return False
    if not isinstance(cfg.printers, list) or not all(_printer_is_well_formed(p) for p in cfg.printers):
        return False
    for section in ("notifications", "timelapse", "home_assistant", "filament_service", "camera"):
        if not isinstance(getattr(cfg, section), dict):
            return False
    for number in ("upload_rate_mbps", "active_printer_index"):
        value = getattr(cfg, number)
        if isinstance(value, bool) or not isinstance(value, int):
            return False
    return True


def _account_is_well_formed(account):
    from cli.model import Account

    if not isinstance(account, Account) or account.region not in ("us", "eu"):
        return False
    return all(isinstance(getattr(account, f), str) for f in ("auth_token", "user_id", "email", "country"))


def _printer_is_well_formed(printer):
    from cli.model import Printer

    if not isinstance(printer, Printer):
        return False
    if not isinstance(printer.mqtt_key, bytes) or len(printer.mqtt_key) not in MQTT_KEY_LENGTHS:
        return False
    if not (isinstance(printer.sn, str) and printer.sn):
        return False
    if not all(
        isinstance(getattr(printer, f), str) for f in ("name", "model", "ip_addr", "wifi_mac", "p2p_duid", "p2p_key")
    ):
        return False
    return isinstance(printer.api_hosts, list) and isinstance(printer.p2p_hosts, list)


_SECRET_TEXT = re.compile(r"^[A-Za-z0-9_\-]{16,128}$")


def _check_file_members(members: dict[str, bytes]) -> None:
    """Validate the OctoPrint state files before anything is switched (no value in any error)."""
    if UUID_MEMBER in members:
        try:
            uuid.UUID(members[UUID_MEMBER].decode("ascii").strip())
        except (UnicodeDecodeError, ValueError):
            raise BackupError(f"{UUID_MEMBER} in the backup is not a UUID") from None
    present = [name for name in SECRET_FILE_MEMBERS if name in members]
    if present and len(present) != len(SECRET_FILE_MEMBERS):
        raise BackupError("The backup holds only part of the OctoPrint application-key store")
    if not present:
        return
    try:
        store = json.loads(members[APP_KEYS_MEMBER])
        if not isinstance(store, dict) or not isinstance(store.get("keys"), list):
            raise ValueError
        _check_key_records(store["keys"])
    except ValueError:
        raise BackupError(f"{APP_KEYS_MEMBER} in the backup is damaged") from None
    try:
        secret = members[APP_KEYS_SECRET_MEMBER].decode("ascii").strip()
    except UnicodeDecodeError:
        secret = ""
    if not _SECRET_TEXT.match(secret):
        raise BackupError(f"{APP_KEYS_SECRET_MEMBER} in the backup is damaged")


_KEY_ID = re.compile(r"^[0-9a-f]{8}$")
_KEY_HASH = re.compile(r"^[0-9a-f]{64}$")


def _check_key_records(records: list) -> None:
    """Every record must be one the key store itself writes; any other refuses the whole store."""
    if len(records) > MAX_APP_KEYS:
        raise ValueError
    ids, hashes = set(), set()
    for rec in records:
        if not isinstance(rec, dict):
            raise ValueError
        key_id, key_hash, scopes, name = rec.get("id"), rec.get("hash"), rec.get("scopes"), rec.get("name")
        if not (isinstance(key_id, str) and _KEY_ID.match(key_id)):
            raise ValueError
        if not (isinstance(key_hash, str) and _KEY_HASH.match(key_hash)):
            raise ValueError
        # As normalize_scopes() stores them: known scopes, "read" always, in SCOPES order.
        if not isinstance(scopes, list) or tuple(scopes) != tuple(s for s in APP_KEY_SCOPES if s in scopes):
            raise ValueError
        if "read" not in scopes or len(set(scopes)) != len(scopes):
            raise ValueError
        if not isinstance(name, str) or not name.strip() or len(name) > MAX_APP_KEY_NAME or not name.isprintable():
            raise ValueError
        if key_id in ids or key_hash in hashes:
            raise ValueError
        ids.add(key_id)
        hashes.add(key_hash)


def _write_file_member(live: Path, data: bytes) -> None:
    """Put a state file in place, 0600, crash-safely (never through a symlink)."""
    with tempfile.NamedTemporaryFile(dir=live.parent, prefix=f".{live.name}.", suffix=".tmp", delete=False) as tmp:
        tmp_name = tmp.name
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
    try:
        os.replace(tmp_name, live)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def _parse_config(config, data):
    try:
        cfg = json.loads(data, object_hook=config._load_json)
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, OSError):
        cfg = None
    if not _config_is_well_formed(cfg):
        raise BackupError("The configuration in the backup is not valid")
    return cfg


def _sqlite_state(path, table=None):
    """ "ok", "corrupt" (empty, damaged, not SQLite, or without ``table``) or "busy" (locked)."""
    try:
        return "ok" if _sqlite_ok(path, table, raise_busy=True) else "corrupt"
    except sqlite3.OperationalError:
        return "busy"


def _sqlite_ok(path, table=None, raise_busy=False):
    """True if ``path`` is a non-empty, intact SQLite database (holding ``table``)."""
    try:
        if Path(path).stat().st_size == 0:
            return False
        conn = sqlite3.connect(path, timeout=_LOCK_WAIT_SEC)
        try:
            if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                return False
            if table is not None:
                found = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
                ).fetchone()
                return found is not None
            return True
        finally:
            conn.close()
    except sqlite3.Error as err:
        if raise_busy and isinstance(err, sqlite3.OperationalError) and _is_busy(err):
            raise
        return False
    except OSError:
        return False


def _check_database(path, name):
    if not _sqlite_ok(path, DATABASE_TABLES[name]):
        raise BackupError(
            f"{name} in the backup is not a valid ankerctl database "
            f"(empty, damaged, or without the {DATABASE_TABLES[name]} table)"
        )


def _restore_database(snapshot, live):
    """Copy ``snapshot`` into ``live`` with the backup API, so open connections see the result.

    The backup API retries a locked destination forever, so first wait (bounded) for the write
    lock; a writer that keeps it longer than _LOCK_WAIT_SEC makes this raise "database is
    locked" instead of hanging. The copy itself is bounded the same way: a reader of a
    rollback-journal database, or a writer arriving after the check, would otherwise keep
    backup() retrying forever, holding the caller's backup lock.
    """
    deadline = None

    def give_up_when_late(status, _remaining, _total):
        # Called after every step, including each retry of a busy one; raising ends the copy.
        # Only a busy or locked step is abandoned: the call after the last step (SQLITE_DONE)
        # comes once the copy has committed, and raising then would report a restore that
        # happened as one that did not (and its caller would skip rolling it back).
        if status in _SQLITE_BUSY_CODES and time.monotonic() > deadline:
            raise sqlite3.OperationalError("database is locked")

    src = sqlite3.connect(snapshot)
    try:
        dst = sqlite3.connect(live, timeout=_LOCK_WAIT_SEC, isolation_level=None)
        try:
            dst.execute("BEGIN IMMEDIATE")
            dst.execute("ROLLBACK")
            deadline = time.monotonic() + _LOCK_WAIT_SEC  # the copy's own budget
            src.backup(dst, progress=give_up_when_late)
        finally:
            dst.close()
    finally:
        src.close()


def _remove_database_files(live):
    for suffix in ("", "-wal", "-shm", "-journal"):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(f"{live}{suffix}")


def _replace_file(source, live):
    """Put ``source``'s bytes at ``live`` as a new 0600 file, crash-safely.

    The copy is written and fsynced in a temporary file beside ``live`` and renamed over it, so
    the live file is never removed before its replacement is complete. A symlink at ``live`` is
    replaced, never written through. Stale -wal/-shm/-journal files go only afterwards.
    """
    live = Path(live)
    tmp_name = None
    try:
        with tempfile.NamedTemporaryFile(
            "wb", dir=live.parent, prefix=f".{live.name}.", suffix=".tmp", delete=False
        ) as tmp:
            tmp_name = tmp.name
            with open(source, "rb") as src:
                shutil.copyfileobj(src, tmp)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_name, live)
        tmp_name = None
    finally:
        if tmp_name is not None:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
    for suffix in ("-wal", "-shm", "-journal"):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(f"{live}{suffix}")


def _replace_database(snapshot, live):
    """Install a validated snapshot at ``live``.

    Into an existing, readable database through the backup API, so connections the services
    hold see the data. As a file (0600) when ``live`` is missing, a symlink (dangling or not:
    never followed) or something SQLite cannot open.
    """
    live = Path(live)
    if live.is_symlink() or not live.exists():
        _replace_file(snapshot, live)
        return
    state = _sqlite_state(live)
    if state == "busy":
        # Locked is not damaged: swapping the file under the lock holder would lose its commits.
        raise _busy_error(live.name)
    if state == "corrupt":
        _replace_file(snapshot, live)
        return
    try:
        _restore_database(snapshot, live)
    except sqlite3.OperationalError as err:
        if _is_busy(err):
            raise _busy_error(live.name) from err
        raise


def save_previous_state(config_root: str | os.PathLike[str]) -> Path:
    """Save the current config and databases as ``backups/pre-import-<time>.zip`` (0600).

    Called before anything replaces an existing configuration; returns the archive's path.
    An unreadable database is kept as raw bytes (see build_archive), and a name taken by a
    concurrent request gets a numeric suffix.
    """
    # Local, 0600 in a 0700 folder beside the secrets themselves: it keeps the key store too.
    data = build_archive(config_root, require_config=False, best_effort=True, include_secrets=True)
    backups = Path(config_root) / PREVIOUS_BACKUP_DIR
    backups.mkdir(mode=0o700, exist_ok=True)
    os.chmod(backups, 0o700)
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    for n in range(1000):
        previous = backups / (f"pre-import-{stamp}.zip" if n == 0 else f"pre-import-{stamp}-{n}.zip")
        try:
            write_private_file(previous, data)
            return previous
        except TargetExistsError:
            continue
    raise BackupError("Could not choose a name for the pre-import backup")


def _rollback(root, switched, previous, tmp):
    """Undo the databases already switched; return the names that could not be undone.

    Every entry is attempted; one failure does not stop the others.
    """
    if not switched:
        return []
    try:
        old = read_archive(previous.read_bytes(), require_config=False, capped=False) if previous else {}
    except Exception as err:
        log.error("Cannot read the pre-import backup for the rollback: %s", type(err).__name__)
        return list(switched)
    failed = []
    for name in switched:
        live = root / name
        source = Path(tmp) / f"rollback-{name}"
        try:
            if name in FILE_MEMBERS:
                if name in old:
                    _write_file_member(live, old[name])
                else:
                    live.unlink(missing_ok=True)  # it did not exist before this restore
                continue
            if name not in old:
                _remove_database_files(live)  # it did not exist before this restore
                continue
            source.write_bytes(old[name])
            if _sqlite_ok(source):
                _replace_database(source, live)
            else:
                _replace_file(source, live)  # it was unreadable before too: put the same bytes back
        except Exception as err:
            log.error("Rolling back %s failed: %s", name, type(err).__name__)
            failed.append(name)
        finally:
            with contextlib.suppress(OSError):
                source.unlink()
    return failed


def restore(
    config: "AnkerConfigManager",
    blob: bytes,
    passphrase: str | None = None,
    overwrite: bool = False,
    _trusted: bool = False,
) -> dict[str, Any]:
    """Restore an archive into ``config`` (an AnkerConfigManager) with no cloud call.

    Refuses to replace an existing configuration unless ``overwrite`` is true. The replaced
    state (config and databases) is first saved as a plain 0600 archive under ``backups/``.
    Databases missing from the archive are left as they are. All or nothing: if switching
    fails, what was switched is put back and the error names the saved archive. Returns a
    summary without secret values.
    """
    members = read_archive(blob, passphrase)
    cfg = _parse_config(config, members[CONFIG_MEMBER])
    # The key store is authentication data: only an encrypted archive (which only the holder of
    # the passphrase can make) may install it. A plain one could plant keys; its copy is ignored
    # and the existing files stay. ``_trusted`` is for ankerctl's own pre-import archive and is
    # never set by the CLI or the web import.
    skipped = []
    if not (_trusted or is_encrypted(blob)):
        skipped = [name for name in SECRET_FILE_MEMBERS if name in members]
        for name in skipped:
            members.pop(name)
        if skipped:
            log.warning(
                "The backup is not encrypted: the OctoPrint application keys in it were ignored "
                "(they are restored only from an encrypted backup); the existing ones are kept"
            )
    _check_file_members(members)
    root = Path(config.config_root)
    exists = config.config_path("default").exists()
    if exists and not overwrite:
        raise ConfirmationRequired("A configuration already exists; confirm to replace it")

    with tempfile.TemporaryDirectory(prefix=".restore-", dir=root) as tmp:
        snapshots = {}
        for name in DATABASE_MEMBERS:
            if name in members:
                snapshots[name] = Path(tmp) / name
                snapshots[name].write_bytes(members[name])
                _check_database(snapshots[name], name)

        files = {name: members[name] for name in FILE_MEMBERS if name in members}
        replaces_something = exists or any((root / name).exists() for name in (*snapshots, *files))
        previous = save_previous_state(root) if replaces_something else None

        switched = []  # only what was actually replaced
        try:
            for name, snapshot in snapshots.items():
                _replace_database(snapshot, root / name)
                switched.append(name)
            for name, data in files.items():
                switched.append(name)  # before the write: a half-done write is rolled back too
                _write_file_member(root / name, data)
            config.save("default", cfg)
        except Exception as err:
            reason = f"{type(err).__name__}: {err}"
            kept = f" The previous state is saved in {previous}." if previous else ""
            for snapshot in snapshots.values():  # free the space before writing rollback copies
                with contextlib.suppress(OSError):
                    snapshot.unlink()
            failed = _rollback(root, switched, previous, tmp)
            if failed:
                raise BackupError(
                    f"Restore failed ({reason}) and could not be undone for "
                    f"{', '.join(failed)}.{kept} Restore that archive with "
                    "'config import --input'."
                ) from None
            raise BackupError(f"Restore failed ({reason}); nothing was changed.{kept}") from None

    app_keys, notice = _installed_keys_notice(members)
    if notice:
        log.warning(notice)
    return {
        "files": sorted(members),
        "printers": len(cfg.printers),
        "previous_backup": previous,
        "skipped": skipped,
        "app_keys": app_keys,
        "app_keys_notice": notice,
    }


def _installed_keys_notice(members: dict[str, bytes]) -> tuple[list[dict[str, str]], str | None]:
    """The application keys a restore installed (id and name only, never a hash or the secret).

    Importing a backup trusts everything in it, these keys included, so the restore says which
    ones it installed for the user to review.
    """
    if APP_KEYS_MEMBER not in members:
        return [], None
    keys = [{"id": rec["id"], "name": rec["name"]} for rec in json.loads(members[APP_KEYS_MEMBER])["keys"]]
    listed = ", ".join(f"{key['id']} ({key['name']})" for key in keys) or "none"
    plural = "" if len(keys) == 1 else "s"
    return keys, (
        f"Restored {len(keys)} OctoPrint application key{plural} from the backup: {listed}. "
        "Review them in Setup -> OctoPrint apps and revoke any you do not recognise."
    )
