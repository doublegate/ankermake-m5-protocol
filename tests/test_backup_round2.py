"""Restore file safety, rollback robustness and size accounting (round-2 review)."""

import contextlib
import io
import os
import pathlib
import sqlite3
import stat
import zipfile

import pytest

import cli.backup as backup

from test_backup_hardening import FILAMENT_SCHEMA, HISTORY_SCHEMA, _count, _real_db
from test_config_backup import _config, _manager


@pytest.fixture
def src(tmp_path):
    root = tmp_path / "src"
    root.mkdir()
    _manager(root).save("default", _config())
    _real_db(root / "history.db", HISTORY_SCHEMA, rows=3).close()
    _real_db(root / "filament.db", FILAMENT_SCHEMA, rows=1).close()
    return root


@pytest.fixture
def archive(src):
    return backup.build_archive(src)


@pytest.fixture
def target(tmp_path):
    path = tmp_path / "target"
    path.mkdir()
    return _manager(path)


def _old_state(target, history_rows=7, filament_rows=5):
    old = _config()
    old.printers[0].name = "old"
    target.save("default", old)
    _real_db(target.config_root / "history.db", HISTORY_SCHEMA, rows=history_rows).close()
    _real_db(target.config_root / "filament.db", FILAMENT_SCHEMA, rows=filament_rows).close()


def _leftovers(root):
    return [p.name for p in root.iterdir() if p.name.endswith(".tmp") or "restore-tmp" in p.name]


# --- item 3: file replacement -----------------------------------------------------------------


def test_failed_file_replacement_keeps_the_live_file(target, tmp_path, monkeypatch):
    live = target.config_root / "history.db"
    live.write_bytes(b"old bytes " * 100)
    source = tmp_path / "new.db"
    source.write_bytes(b"new bytes " * 100)

    def full_disk(fd):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(backup.os, "fsync", full_disk)
    with pytest.raises(OSError):
        backup._replace_file(source, live)
    assert live.read_bytes() == b"old bytes " * 100
    assert _leftovers(target.config_root) == []


def test_file_replacement_is_private_and_drops_stale_sidecars(target, tmp_path):
    live = target.config_root / "history.db"
    live.write_bytes(b"old")
    (target.config_root / "history.db-wal").write_bytes(b"stale wal")
    source = tmp_path / "new.db"
    source.write_bytes(b"new")
    backup._replace_file(source, live)
    assert live.read_bytes() == b"new"
    assert stat.S_IMODE(live.stat().st_mode) == 0o600
    assert not (target.config_root / "history.db-wal").exists()


@pytest.mark.parametrize("dangling", [False, True])
def test_restore_replaces_a_symlink_instead_of_writing_through_it(archive, target, tmp_path, dangling):
    outside = tmp_path / "outside.db"
    if not dangling:
        _real_db(outside, HISTORY_SCHEMA, rows=9).close()
        before = outside.read_bytes()
    (target.config_root / "history.db").symlink_to(outside)
    backup.restore(target, archive)
    live = target.config_root / "history.db"
    assert not live.is_symlink()
    assert _count(live, "print_history") == 3
    if dangling:
        assert not outside.exists()
    else:
        assert outside.read_bytes() == before


def test_databases_created_by_restore_are_private(archive, target):
    backup.restore(target, archive)
    for name in ("history.db", "filament.db"):
        assert stat.S_IMODE((target.config_root / name).stat().st_mode) == 0o600


# --- item 4: rollback -------------------------------------------------------------------------


def test_rollback_attempts_every_entry_and_names_the_archive(archive, target, monkeypatch):
    _old_state(target)
    real = backup._replace_database

    def failing_history_rollback(source, live):
        if os.path.basename(source) == "rollback-history.db":
            raise sqlite3.OperationalError("database is locked")
        return real(source, live)

    def broken_save(name, value):
        raise TypeError("config could not be serialised")

    monkeypatch.setattr(backup, "_replace_database", failing_history_rollback)
    monkeypatch.setattr(target, "save", broken_save)
    with pytest.raises(backup.BackupError, match="could not be undone") as err:
        backup.restore(target, archive, overwrite=True)
    saved = next((target.config_root / "backups").iterdir())
    assert str(saved) in str(err.value)
    assert "history.db" in str(err.value)
    assert _count(target.config_root / "filament.db", "filaments") == 5  # still rolled back


def test_any_exception_while_switching_rolls_back(archive, target, monkeypatch):
    _old_state(target)

    def broken_save(name, value):
        raise TypeError("config could not be serialised")

    monkeypatch.setattr(target, "save", broken_save)
    with pytest.raises(backup.BackupError, match="nothing was changed"):
        backup.restore(target, archive, overwrite=True)
    assert _count(target.config_root / "history.db", "print_history") == 7
    assert _count(target.config_root / "filament.db", "filaments") == 5


def test_a_database_that_was_never_switched_is_not_rolled_back(archive, target, monkeypatch):
    _old_state(target)
    real = backup._replace_database
    rolled = []

    def locked_filament(source, live):
        name = os.path.basename(source)
        if name.startswith("rollback-"):
            rolled.append(name)
        elif os.path.basename(live) == "filament.db":
            raise sqlite3.OperationalError("database is locked")
        return real(source, live)

    monkeypatch.setattr(backup, "_replace_database", locked_filament)
    with pytest.raises(backup.BackupError, match="nothing was changed"):
        backup.restore(target, archive, overwrite=True)
    assert rolled == ["rollback-history.db"]
    assert _count(target.config_root / "history.db", "print_history") == 7


def test_staged_snapshots_are_freed_before_rollback_files_are_written(archive, target, monkeypatch):
    _old_state(target)
    real = backup._replace_database
    seen = []

    def check(source, live):
        if os.path.basename(source).startswith("rollback-"):
            staged = [p.name for p in pathlib.Path(source).parent.iterdir()]
            seen.append(sorted(n for n in staged if not n.startswith("rollback-")))
        return real(source, live)

    def broken_save(name, value):
        raise TypeError("boom")

    monkeypatch.setattr(backup, "_replace_database", check)
    monkeypatch.setattr(target, "save", broken_save)
    with pytest.raises(backup.BackupError):
        backup.restore(target, archive, overwrite=True)
    assert seen and all(names == [] for names in seen)


def test_rollback_reads_a_local_archive_larger_than_the_upload_cap(archive, target, monkeypatch):
    _old_state(target, history_rows=0)
    conn = sqlite3.connect(target.config_root / "history.db")
    conn.executemany("INSERT INTO print_history (filename) VALUES (?)", [(os.urandom(64).hex(),) for _ in range(3000)])
    conn.commit()
    conn.close()
    monkeypatch.setattr(backup, "MAX_ARCHIVE_BYTES", len(archive) + 1024)  # the upload fits, the safety copy not

    def broken_save(name, value):
        raise TypeError("boom")

    monkeypatch.setattr(target, "save", broken_save)
    with pytest.raises(backup.BackupError, match="nothing was changed"):
        backup.restore(target, archive, overwrite=True)
    assert _count(target.config_root / "history.db", "print_history") == 3000


# --- item 4: size accounting ------------------------------------------------------------------


def test_manifest_counts_toward_the_unpacked_limit(src, monkeypatch):
    with zipfile.ZipFile(io.BytesIO(backup.build_archive(src))) as zf:
        payload = sum(i.file_size for i in zf.infolist() if i.filename != "manifest.json")
    monkeypatch.setattr(backup, "MAX_UNPACKED_BYTES", payload + 10)  # fits only without the manifest
    with pytest.raises(backup.BackupError, match="too large"):
        backup.build_archive(src)


def test_large_wal_snapshot_is_refused_before_reading(src, monkeypatch):
    conn = sqlite3.connect(src / "history.db")
    conn.execute("PRAGMA wal_autocheckpoint=0")
    conn.executemany("INSERT INTO print_history (filename) VALUES (?)", [("x" * 200,) for _ in range(2000)])
    conn.commit()  # stays in the -wal; the main file is still small
    main_size = (src / "history.db").stat().st_size
    monkeypatch.setattr(backup, "MAX_UNPACKED_BYTES", main_size + 64 * 1024)
    real_read = pathlib.Path.read_bytes

    def guarded(self):
        if self.parent.name.startswith(".backup-") and self.name == "history.db":
            pytest.fail("oversized snapshot read into memory")
        return real_read(self)

    monkeypatch.setattr(pathlib.Path, "read_bytes", guarded)
    try:
        with pytest.raises(backup.BackupError, match="too large"):
            backup.build_archive(src)
    finally:
        conn.close()


# --- item 5: temp file cleanup ----------------------------------------------------------------


def test_temp_file_is_removed_when_writing_fails(tmp_path, monkeypatch):
    def full_disk(fd):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(backup.os, "fsync", full_disk)
    with pytest.raises(backup.BackupError):
        backup.write_private_file(tmp_path / "b.zip", b"secret archive")
    assert list(tmp_path.iterdir()) == []


# --- release review (#25): busy is not corrupt; the safety copy must be complete ---------------


def _hold_exclusive(path):
    conn = sqlite3.connect(path, timeout=0, isolation_level=None)
    conn.execute("BEGIN EXCLUSIVE")
    return conn


def test_a_locked_live_database_is_not_replaced_as_corrupt(src, target, tmp_path, monkeypatch):
    """A lock is a transient state: replacing the file under the writer loses its commits."""
    monkeypatch.setattr(backup, "_LOCK_WAIT_SEC", 0.1)
    _old_state(target)
    live = target.config_root / "history.db"
    snapshot = tmp_path / "snap.db"
    _real_db(snapshot, HISTORY_SCHEMA, rows=3).close()
    inode = live.stat().st_ino
    holder = _hold_exclusive(live)
    try:
        with pytest.raises(backup.BackupError, match="busy"):
            backup._replace_database(snapshot, live)
        assert live.stat().st_ino == inode
        holder.execute("INSERT INTO print_history (id) VALUES (99)")
        holder.execute("COMMIT")  # the writer's commit still lands
    finally:
        holder.close()
    assert _count(live, "print_history") == 8


def test_the_safety_copy_refuses_a_locked_database(target, monkeypatch):
    """A rollback-journal database under an exclusive lock cannot be read (WAL readers can)."""
    monkeypatch.setattr(backup, "_LOCK_WAIT_SEC", 0.1)
    _old_state(target)
    live = target.config_root / "history.db"
    conn = sqlite3.connect(live)
    conn.execute("PRAGMA journal_mode=DELETE")
    conn.close()
    holder = _hold_exclusive(live)
    try:
        with pytest.raises(backup.BackupError, match="busy"):
            backup.save_previous_state(target.config_root)
    finally:
        holder.close()
    assert not (target.config_root / backup.PREVIOUS_BACKUP_DIR).exists() or not any(
        (target.config_root / backup.PREVIOUS_BACKUP_DIR).iterdir()
    )


def test_the_safety_copy_reads_a_wal_database_past_a_writer(target):
    _old_state(target)
    holder = _hold_exclusive(target.config_root / "history.db")
    try:
        previous = backup.save_previous_state(target.config_root)
    finally:
        holder.close()
    assert zipfile.ZipFile(previous).read("history.db")


def test_the_safety_copy_refuses_raw_bytes_that_miss_a_live_wal(target):
    _old_state(target)
    live = target.config_root / "history.db"
    live.write_bytes(b"not a database, but recent rows are in the WAL. " * 100)
    pathlib.Path(f"{live}-wal").write_bytes(b"wal frames")
    with pytest.raises(backup.BackupError, match="write-ahead log"):
        backup.save_previous_state(target.config_root)
    assert pathlib.Path(f"{live}-wal").read_bytes() == b"wal frames"  # never lost


def test_the_safety_copy_still_keeps_a_damaged_database_without_a_wal(target):
    _old_state(target)
    live = target.config_root / "history.db"
    live.write_bytes(b"damaged")
    for suffix in ("-wal", "-shm"):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(f"{live}{suffix}")
    previous = backup.save_previous_state(target.config_root)
    with zipfile.ZipFile(previous) as zf:
        assert zf.read("history.db") == b"damaged"


def test_the_safety_copy_never_reads_a_wal_into_memory(target, monkeypatch):
    """A large history WAL must not be loaded into RAM just to protect it (#25 review)."""
    _old_state(target)
    live = target.config_root / "history.db"
    live.write_bytes(b"damaged. " * 600)
    pathlib.Path(f"{live}-wal").write_bytes(b"wal frames" * 100)
    real = pathlib.Path.read_bytes

    def guarded(self):
        if self.name.endswith("-wal"):
            raise AssertionError("read the WAL into memory")
        return real(self)

    monkeypatch.setattr(pathlib.Path, "read_bytes", guarded)
    with pytest.raises(backup.BackupError, match="write-ahead log"):
        backup.save_previous_state(target.config_root)
    monkeypatch.undo()
    assert pathlib.Path(f"{live}-wal").read_bytes() == b"wal frames" * 100


def test_a_failed_wal_put_back_keeps_the_copy_and_names_it(target, monkeypatch):
    """If the WAL cannot be put back, its copy must survive (not vanish with a temp dir)."""
    _old_state(target)
    live = target.config_root / "history.db"
    live.write_bytes(b"damaged. " * 600)
    wal = pathlib.Path(f"{live}-wal")
    wal.write_bytes(b"wal frames")

    def sqlite_drops_the_wal(src, dst):
        if str(src).endswith("history.db"):
            os.unlink(f"{src}-wal")
            raise sqlite3.DatabaseError("file is not a database")
        return real_snapshot(src, dst)

    def no_link(src, dst, *a, **k):
        raise OSError("link refused")

    real_snapshot = backup._snapshot_database
    monkeypatch.setattr(backup, "_snapshot_database", sqlite_drops_the_wal)
    monkeypatch.setattr(backup.os, "link", no_link)
    with pytest.raises(backup.BackupError) as info:
        backup.save_previous_state(target.config_root)
    kept = [p for p in target.config_root.iterdir() if p.name.endswith(".keep")]
    assert not wal.exists()
    assert len(kept) == 1 and kept[0].read_bytes() == b"wal frames"
    assert kept[0].name in str(info.value)
    assert stat.S_IMODE(kept[0].stat().st_mode) == 0o600
    assert "history.db-wal" in str(info.value) and "before starting ankerctl" in str(info.value)


def test_a_dropped_wal_is_put_back_atomically(target, monkeypatch):
    _old_state(target)
    live = target.config_root / "history.db"
    live.write_bytes(b"damaged. " * 600)
    wal = pathlib.Path(f"{live}-wal")
    wal.write_bytes(b"wal frames")
    real_snapshot = backup._snapshot_database

    def sqlite_drops_the_wal(src, dst):
        if str(src).endswith("history.db"):
            os.unlink(f"{src}-wal")
            raise sqlite3.DatabaseError("file is not a database")
        return real_snapshot(src, dst)

    monkeypatch.setattr(backup, "_snapshot_database", sqlite_drops_the_wal)
    with pytest.raises(backup.BackupError, match="write-ahead log"):
        backup.save_previous_state(target.config_root)
    assert wal.read_bytes() == b"wal frames"
    assert stat.S_IMODE(wal.stat().st_mode) == 0o600
    assert not [p for p in target.config_root.iterdir() if p.name.endswith(".keep")]


def test_no_wal_copy_is_left_behind_after_a_normal_safety_copy(target):
    _old_state(target)
    pathlib.Path(f"{target.config_root / 'history.db'}-wal").write_bytes(b"")
    backup.save_previous_state(target.config_root)
    assert not [p for p in target.config_root.iterdir() if p.name.endswith(".keep")]


def test_a_kept_wal_copy_blocks_later_safety_copies_until_recovered(target):
    """While a WAL copy awaits recovery, a new safety copy would miss those commits."""
    _old_state(target)
    keep = target.config_root / ".history.db-wal.abc123.keep"
    keep.write_bytes(b"wal frames")
    with pytest.raises(backup.BackupError) as info:
        backup.save_previous_state(target.config_root)
    assert keep.name in str(info.value) and "history.db-wal" in str(info.value)
    keep.unlink()
    assert backup.save_previous_state(target.config_root).exists()


def test_a_stale_wal_copy_beside_a_live_wal_is_discarded_not_restored(target):
    """A spare left by a process that died after a good copy: the live WAL wins."""
    _old_state(target)
    live_wal = pathlib.Path(f"{target.config_root / 'history.db'}-wal")
    live_wal.write_bytes(b"")  # present (SQLite keeps it); its contents are the live state
    keep = target.config_root / ".history.db-wal.old999.keep"
    keep.write_bytes(b"stale frames")
    assert backup.save_previous_state(target.config_root).exists()
    assert not keep.exists()  # discarded, and never renamed over the live WAL
