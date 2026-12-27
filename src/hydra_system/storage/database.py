"""SQLite connection and transaction management."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from hydra_system.domain.errors import DatabaseVersionError
from hydra_system.paths import database_path
from hydra_system.storage.migrations import LATEST_SCHEMA_VERSION, migrate


class Database:
    """Owns HYDRA's local SQLite connection policy."""

    def __init__(self, path: Path | None = None, *, busy_timeout_ms: int = 5_000) -> None:
        if not 1 <= busy_timeout_ms <= 60_000:
            raise ValueError("busy_timeout_ms must be between 1 and 60000")
        self.path = path or database_path()
        self.busy_timeout_ms = busy_timeout_ms

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        """Open a configured connection and always close it on exit."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(
            self.path,
            timeout=self.busy_timeout_ms / 1_000,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute(f"PRAGMA busy_timeout = {self.busy_timeout_ms}")
        connection.execute("PRAGMA synchronous = FULL")
        try:
            yield connection
        finally:
            connection.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Run a write transaction with an early reserved lock."""
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def ensure_schema(self) -> int:
        """Validate the schema version, enable WAL, and apply pending migrations."""
        with self.connection() as connection:
            current_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if current_version > LATEST_SCHEMA_VERSION:
                raise DatabaseVersionError(
                    f"Database schema version {current_version} is newer than supported version "
                    f"{LATEST_SCHEMA_VERSION}; upgrade HYDRA before opening this database."
                )
            connection.execute("PRAGMA journal_mode = WAL")
            return migrate(connection)
