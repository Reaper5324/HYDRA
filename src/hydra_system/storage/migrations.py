"""Versioned SQLite schema migrations."""

from __future__ import annotations

import sqlite3

from hydra_system.domain.errors import DatabaseVersionError

LATEST_SCHEMA_VERSION = 1

_MIGRATION_1 = (
    """
    CREATE TABLE tasks (
        id TEXT PRIMARY KEY,
        objective TEXT NOT NULL CHECK (length(trim(objective)) > 0),
        workspace_root TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN (
            'created', 'running', 'awaiting_approval', 'needs_operator_review',
            'completed', 'failed', 'cancelled'
        )),
        current_version INTEGER NOT NULL CHECK (current_version >= 1),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE state_versions (
        task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
        version INTEGER NOT NULL CHECK (version >= 1),
        parent_version INTEGER,
        summary TEXT NOT NULL,
        state_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (task_id, version),
        CHECK (
            (version = 1 AND parent_version IS NULL) OR
            (version > 1 AND parent_version = version - 1)
        ),
        FOREIGN KEY (task_id, parent_version)
            REFERENCES state_versions(task_id, version)
            DEFERRABLE INITIALLY DEFERRED
    )
    """,
    """
    CREATE TABLE audit_events (
        id TEXT PRIMARY KEY,
        task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
        sequence INTEGER NOT NULL CHECK (sequence >= 1),
        event_type TEXT NOT NULL CHECK (length(trim(event_type)) > 0),
        timestamp TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        UNIQUE (task_id, sequence)
    )
    """,
    "CREATE INDEX idx_audit_events_task_sequence ON audit_events(task_id, sequence)",
    "CREATE INDEX idx_tasks_updated_at ON tasks(updated_at DESC, id)",
)

_MIGRATIONS: dict[int, tuple[str, ...]] = {1: _MIGRATION_1}


def migrate(connection: sqlite3.Connection) -> int:
    """Apply every pending migration atomically and return the resulting schema version."""
    current_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
    if current_version > LATEST_SCHEMA_VERSION:
        raise DatabaseVersionError(
            f"Database schema version {current_version} is newer than supported version "
            f"{LATEST_SCHEMA_VERSION}; upgrade HYDRA before opening this database."
        )

    for target_version in range(current_version + 1, LATEST_SCHEMA_VERSION + 1):
        statements = _MIGRATIONS.get(target_version)
        if statements is None:
            raise DatabaseVersionError(f"No migration is defined for schema version {target_version}.")
        connection.execute("BEGIN IMMEDIATE")
        try:
            for statement in statements:
                connection.execute(statement)
            connection.execute(f"PRAGMA user_version = {target_version}")
            connection.commit()
        except Exception:
            connection.rollback()
            raise

    return LATEST_SCHEMA_VERSION
