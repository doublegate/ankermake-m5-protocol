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

The archive holds the printer's MQTT and PPPP keys. Files are written 0600 and no secret value
is ever logged or put into an error message.
"""

import contextlib
import hashlib
import io
import json
import os
import sqlite3
import struct
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from Cryptodome.Cipher import AES
from Cryptodome.Protocol.KDF import scrypt
from Cryptodome.Random import get_random_bytes

FORMAT_NAME = "ankerctl-backup"
FORMAT_VERSION = 1
CONFIG_MEMBER = "default.json"
DATABASE_MEMBERS = ("history.db", "filament.db")
MANIFEST_MEMBER = "manifest.json"

MAGIC = b"ANKCTLBK"
ENVELOPE_VERSION = 1
_HEADER = struct.Struct(">8sBBBB16s12s")
_TAG_BYTES = 16
SCRYPT_LOG2_N = 15  # N = 32768, r = 8: 32 MiB and well under a second on a Raspberry Pi 3B
SCRYPT_R = 8
SCRYPT_P = 1
MIN_PASSPHRASE_LENGTH = 12
PASSPHRASE_ENVVAR = "ANKERCTL_BACKUP_PASSPHRASE"

MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
MAX_UNPACKED_BYTES = 64 * 1024 * 1024  # all members together, after decompression
MAX_KDF_MEMORY_BYTES = 64 * 1024 * 1024


class BackupError(Exception):
    """A backup could not be written or read. Messages never contain secret values."""


def _snapshot_database(src_path, dst_path):
    """Copy a live SQLite database consistently with the online backup API."""
    src = sqlite3.connect(src_path, timeout=10)
    try:
        dst = sqlite3.connect(dst_path)
        try:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")
            dst.commit()
        finally:
            dst.close()
    finally:
        src.close()


def build_archive(config_root):
    """Return the plain (unencrypted) archive of ``config_root`` as bytes."""
    config_root = Path(config_root)
    config_path = config_root / CONFIG_MEMBER
    if not config_path.is_file():
        raise BackupError("No configuration to export: run 'config login', 'config import' or 'config manual' first")

    members = {CONFIG_MEMBER: config_path.read_bytes()}
    with tempfile.TemporaryDirectory(prefix=".backup-", dir=config_root) as tmp:
        for name in DATABASE_MEMBERS:
            if not (config_root / name).is_file():
                continue
            snapshot = Path(tmp) / name
            try:
                _snapshot_database(config_root / name, snapshot)
            except sqlite3.Error as err:
                raise BackupError(f"Could not read {name}: {err}") from err
            members[name] = snapshot.read_bytes()

    manifest = {
        "format": FORMAT_NAME,
        "version": FORMAT_VERSION,
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "files": {name: hashlib.sha256(data).hexdigest() for name, data in members.items()},
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(MANIFEST_MEMBER, json.dumps(manifest, indent=2) + "\n")
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _check_passphrase(passphrase):
    if not isinstance(passphrase, str) or len(passphrase) < MIN_PASSPHRASE_LENGTH:
        raise BackupError(f"The passphrase must be at least {MIN_PASSPHRASE_LENGTH} characters")


def _derive_key(passphrase, salt, log2_n, r, p):
    return scrypt(passphrase.encode("utf-8"), salt, 32, N=1 << log2_n, r=r, p=p)


def _kdf_parameters_ok(log2_n, r, p):
    """Accept scrypt N in [2^14, 2^16], r <= 8, p == 1 and at most 64 MiB of scrypt memory."""
    return (14 <= log2_n <= 16 and 1 <= r <= 8 and p == 1
            and 128 * r * (1 << log2_n) * p <= MAX_KDF_MEMORY_BYTES)


def encrypt(data, passphrase):
    """Wrap ``data`` in the passphrase-encrypted envelope."""
    _check_passphrase(passphrase)
    salt = get_random_bytes(16)
    nonce = get_random_bytes(12)
    header = _HEADER.pack(MAGIC, ENVELOPE_VERSION, SCRYPT_LOG2_N, SCRYPT_R, SCRYPT_P, salt, nonce)
    cipher = AES.new(_derive_key(passphrase, salt, SCRYPT_LOG2_N, SCRYPT_R, SCRYPT_P), AES.MODE_GCM, nonce=nonce)
    cipher.update(header)
    ciphertext, tag = cipher.encrypt_and_digest(data)
    return header + ciphertext + tag


def is_encrypted(blob):
    return blob[:len(MAGIC)] == MAGIC


def decrypt(blob, passphrase):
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
    header = blob[:_HEADER.size]
    ciphertext = blob[_HEADER.size:-_TAG_BYTES]
    tag = blob[-_TAG_BYTES:]
    cipher = AES.new(_derive_key(passphrase, salt, log2_n, r, p), AES.MODE_GCM, nonce=nonce)
    cipher.update(header)
    try:
        return cipher.decrypt_and_verify(ciphertext, tag)
    except ValueError:
        raise BackupError("Wrong passphrase, or the backup is damaged") from None


def _package(config_root, passphrase):
    plain = build_archive(config_root)
    with zipfile.ZipFile(io.BytesIO(plain)) as zf:
        files = sorted(n for n in zf.namelist() if n != MANIFEST_MEMBER)
    data = encrypt(plain, passphrase) if passphrase is not None else plain
    if len(data) > MAX_ARCHIVE_BYTES:
        raise BackupError(f"The backup is larger than {MAX_ARCHIVE_BYTES // (1024 * 1024)} MB")
    return data, files


def export_bytes(config_root, passphrase=None):
    """Return the archive, encrypted when a passphrase is given."""
    return _package(config_root, passphrase)[0]


def write_private_file(path, data):
    """Create ``path`` 0600 from the first byte, atomically; refuse to replace an existing file."""
    path = Path(path)
    if path.exists():
        raise BackupError(f"{path} already exists; choose another file name")
    # NamedTemporaryFile creates the file 0600 (mkstemp), so the keys are never world-readable.
    with tempfile.NamedTemporaryFile("wb", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
    try:
        # link() fails if the name appeared meanwhile, unlike replace().
        os.link(tmp.name, path)
    except FileExistsError:
        raise BackupError(f"{path} already exists; choose another file name") from None
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tmp.name)


def export_backup(config_root, output_path, passphrase=None):
    """Write the archive to ``output_path``; return a summary without secret values."""
    data, files = _package(config_root, passphrase)
    write_private_file(output_path, data)
    return {"files": files, "encrypted": passphrase is not None, "bytes": len(data)}


class ConfirmationRequired(BackupError):
    """Restoring would replace an existing configuration and the caller has not confirmed."""


PREVIOUS_BACKUP_DIR = "backups"


def read_archive(blob, passphrase=None):
    """Validate an archive and return its members as {name: bytes}.

    Accepts the plain ZIP or the encrypted envelope. Only the known member names are read,
    each against the manifest's SHA-256, so nothing is ever extracted to a path from the file.
    """
    if len(blob) > MAX_ARCHIVE_BYTES:
        raise BackupError(f"The backup is larger than {MAX_ARCHIVE_BYTES // (1024 * 1024)} MB")
    if is_encrypted(blob):
        blob = decrypt(blob, passphrase)
    allowed = {MANIFEST_MEMBER, CONFIG_MEMBER, *DATABASE_MEMBERS}
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            infos = zf.infolist()
            names = [info.filename for info in infos]
            # Exact names only: no directories, absolute paths, "..", duplicates or extras.
            if (len(infos) > len(allowed) or len(set(names)) != len(names)
                    or not set(names) <= allowed or MANIFEST_MEMBER not in names):
                raise BackupError("Not an ankerctl backup (unexpected contents)")
            # Declared sizes first (cheap), then the bytes actually inflated, since a crafted
            # header can understate them.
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
    except (zipfile.BadZipFile, zipfile.LargeZipFile, EOFError, OSError) as err:
        raise BackupError(f"Not an ankerctl backup ({type(err).__name__})") from None

    try:
        manifest = json.loads(members.pop(MANIFEST_MEMBER))
        files = manifest["files"]
        if manifest["format"] != FORMAT_NAME or not isinstance(files, dict):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise BackupError("Not an ankerctl backup (invalid manifest)") from None
    if manifest["version"] != FORMAT_VERSION:
        raise BackupError(f"Unsupported backup format version {manifest['version']}")
    if set(files) != set(members) or CONFIG_MEMBER not in members:
        raise BackupError("The backup is incomplete")
    for name, data in members.items():
        if hashlib.sha256(data).hexdigest() != files[name]:
            raise BackupError(f"{name} in the backup is damaged (checksum mismatch)")
    return members


def _parse_config(config, data):
    from cli.model import Config
    try:
        cfg = json.loads(data, object_hook=config._load_json)
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, OSError):
        cfg = None
    if not isinstance(cfg, Config) or not isinstance(cfg.printers, list):
        raise BackupError("The configuration in the backup is not valid")
    return cfg


def _check_database(path, name):
    try:
        conn = sqlite3.connect(path)
        try:
            ok = conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        finally:
            conn.close()
    except sqlite3.Error:
        ok = False
    if not ok:
        raise BackupError(f"{name} in the backup is not a valid SQLite database")


def _restore_database(snapshot, live):
    """Copy ``snapshot`` into ``live`` with the backup API, so open connections see the result."""
    src = sqlite3.connect(snapshot)
    try:
        dst = sqlite3.connect(live, timeout=10)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def save_previous_state(config_root):
    """Save the current config and databases as ``backups/pre-import-<time>.zip`` (0600).

    Called before anything replaces an existing configuration; returns the archive's path.
    """
    backups = Path(config_root) / PREVIOUS_BACKUP_DIR
    backups.mkdir(mode=0o700, exist_ok=True)
    os.chmod(backups, 0o700)
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    previous = backups / f"pre-import-{stamp}.zip"
    n = 1
    while previous.exists():
        previous = backups / f"pre-import-{stamp}-{n}.zip"
        n += 1
    write_private_file(previous, build_archive(config_root))
    return previous


def restore(config, blob, passphrase=None, overwrite=False):
    """Restore an archive into ``config`` (an AnkerConfigManager) with no cloud call.

    Refuses to replace an existing configuration unless ``overwrite`` is true; the replaced
    state (config and databases) is first saved as a plain 0600 archive under ``backups/``.
    Databases missing from the archive are left as they are. Returns a summary without
    secret values.
    """
    members = read_archive(blob, passphrase)
    cfg = _parse_config(config, members[CONFIG_MEMBER])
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

        previous = save_previous_state(root) if exists else None

        for name, snapshot in snapshots.items():
            try:
                _restore_database(snapshot, root / name)
            except sqlite3.Error as err:
                raise BackupError(f"Could not restore {name}: {err}") from err

    config.save("default", cfg)
    return {
        "files": sorted(members),
        "printers": len(cfg.printers),
        "previous_backup": previous,
    }
