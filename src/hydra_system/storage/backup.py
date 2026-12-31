"""SQLite backup and restore operations kept outside the live database directory."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from hydra_system.paths import data_directory, database_path
from hydra_system.storage.database import Database
from hydra_system.storage.migrations import LATEST_SCHEMA_VERSION


def backup_directory() -> Path:
    return data_directory() / "backups"


def _unique_backup_path(directory: Path, now: datetime) -> Path:
    stem = f"hydra-{now.strftime('%Y%m%dT%H%M%S%fZ')}"
    candidate = directory / f"{stem}.sqlite3"
    suffix = 1
    while candidate.exists():
        candidate = directory / f"{stem}-{suffix}.sqlite3"
        suffix += 1
    return candidate


def _validate_sqlite_backup(backup: Path) -> int:
    if not backup.exists():
        raise FileNotFoundError(backup)
    connection = sqlite3.connect(f"file:{backup}?mode=ro", uri=True)
    try:
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if version <= 0:
            raise ValueError("Backup does not contain a HYDRA schema")
        if version > LATEST_SCHEMA_VERSION:
            raise ValueError(
                f"Backup schema version {version} is newer than supported version "
                f"{LATEST_SCHEMA_VERSION}"
            )
        checks = connection.execute("PRAGMA integrity_check").fetchall()
        if checks != [("ok",)]:
            raise ValueError("Backup failed SQLite integrity_check")
        return version
    finally:
        connection.close()


def create_backup(source: Path | None = None, *, directory: Path | None = None) -> Path:
    source_path = source or database_path()
    if not source_path.exists():
        raise FileNotFoundError(source_path)
    destination_dir = directory or backup_directory()
    destination_dir.mkdir(parents=True, exist_ok=True)
    destination = _unique_backup_path(destination_dir, datetime.now(UTC))
    source_connection = sqlite3.connect(source_path)
    target_connection = sqlite3.connect(destination)
    try:
        source_connection.backup(target_connection)
    finally:
        target_connection.close()
        source_connection.close()
    return destination


def list_backups(*, directory: Path | None = None) -> list[Path]:
    target = directory or backup_directory()
    if not target.exists():
        return []
    return sorted(target.glob("hydra-*.sqlite3"), reverse=True)


def latest_backup_age_seconds(*, directory: Path | None = None) -> float | None:
    backups = list_backups(directory=directory)
    if not backups:
        return None
    newest_mtime = backups[0].stat().st_mtime
    return max(0.0, datetime.now(UTC).timestamp() - newest_mtime)


def restore_backup(backup: Path, destination: Path | None = None) -> tuple[Path, int]:
    """Validate backup, preserve a consistent pre-restore copy, and restore atomically."""
    destination_path = destination or database_path()
    _validate_sqlite_backup(backup)
    destination_path.parent.mkdir(parents=True, exist_ok=True)

    # Restore into a temporary sibling file first, then swap only after backup succeeds.
    temp_path = destination_path.with_suffix(destination_path.suffix + ".restore-tmp")
    if temp_path.exists():
        temp_path.unlink()

    if destination_path.exists():
        pre_restore = destination_path.with_suffix(destination_path.suffix + ".pre-restore")
        live_conn = sqlite3.connect(destination_path)
        pre_conn = sqlite3.connect(pre_restore)
        try:
            live_conn.backup(pre_conn)
        finally:
            pre_conn.close()
            live_conn.close()

    source_connection = sqlite3.connect(backup)
    temp_connection = sqlite3.connect(temp_path)
    try:
        source_connection.backup(temp_connection)
    except Exception:
        temp_connection.close()
        source_connection.close()
        temp_path.unlink(missing_ok=True)
        raise
    temp_connection.close()
    source_connection.close()

    # Remove stale WAL/SHM sidecars so the restored database opens cleanly.
    for suffix in ("-wal", "-shm"):
        sidecar = Path(f"{destination_path}{suffix}")
        sidecar.unlink(missing_ok=True)
    temp_path.replace(destination_path)

    Database(destination_path).ensure_schema()
    count_connection = sqlite3.connect(destination_path)
    try:
        count = int(count_connection.execute("SELECT count(*) FROM tasks").fetchone()[0])
    finally:
        count_connection.close()
    return destination_path, count
