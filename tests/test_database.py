"""Database connection and migration behavior."""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest

from hydra_system.domain.errors import DatabaseVersionError
from hydra_system.storage.database import Database
from hydra_system.storage.migrations import LATEST_SCHEMA_VERSION


def test_fresh_database_migrates_and_enforces_foreign_keys(database: Database) -> None:
    with database.connection() as connection:
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        foreign_keys = int(connection.execute("PRAGMA foreign_keys").fetchone()[0])
        journal_mode = str(connection.execute("PRAGMA journal_mode").fetchone()[0])
        table_names = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }

    assert version == LATEST_SCHEMA_VERSION
    assert foreign_keys == 1
    assert journal_mode.lower() == "wal"
    assert {"tasks", "state_versions", "audit_events", "tool_requests", "approvals"} <= table_names


def test_newer_schema_is_rejected_without_changing_database(tmp_path: Path) -> None:
    path = tmp_path / "future.sqlite3"
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA user_version = 99")
    connection.commit()
    connection.close()
    before = hashlib.sha256(path.read_bytes()).digest()

    with pytest.raises(DatabaseVersionError, match="newer than supported"):
        Database(path).ensure_schema()

    assert hashlib.sha256(path.read_bytes()).digest() == before


def test_migration_applies_schema_to_unversioned_database(tmp_path: Path) -> None:
    path = tmp_path / "unversioned.sqlite3"
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA user_version = 0")
    connection.commit()
    connection.close()

    assert Database(path).ensure_schema() == LATEST_SCHEMA_VERSION
    with sqlite3.connect(path) as connection:
        assert int(connection.execute("PRAGMA user_version").fetchone()[0]) == LATEST_SCHEMA_VERSION


def test_transaction_rolls_back_all_writes(database: Database) -> None:
    with pytest.raises(RuntimeError, match="force rollback"), database.transaction() as connection:
        connection.execute(
            "INSERT INTO tasks "
            "(id, objective, workspace_root, status, current_version, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("rollback", "objective", ".", "created", 1, "t", "t"),
        )
        raise RuntimeError("force rollback")

    with database.connection() as connection:
        count = int(connection.execute("SELECT count(*) FROM tasks").fetchone()[0])
    assert count == 0


def test_database_rejects_unbounded_busy_timeout(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="busy_timeout_ms"):
        Database(tmp_path / "bad.sqlite3", busy_timeout_ms=60_001)
