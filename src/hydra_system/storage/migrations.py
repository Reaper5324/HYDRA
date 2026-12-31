"""Versioned SQLite schema migrations."""

from __future__ import annotations

import sqlite3

from hydra_system.domain.errors import DatabaseVersionError

LATEST_SCHEMA_VERSION = 6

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

_MIGRATION_2 = (
    """
    CREATE TABLE agent_turns (
        id TEXT PRIMARY KEY,
        task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
        state_version INTEGER NOT NULL CHECK (state_version >= 1),
        round INTEGER NOT NULL CHECK (round >= 1),
        role TEXT NOT NULL CHECK (role IN ('planner', 'builder', 'reviewer')),
        provider TEXT NOT NULL CHECK (length(trim(provider)) > 0),
        model TEXT NOT NULL CHECK (length(trim(model)) > 0),
        started_at TEXT NOT NULL,
        ended_at TEXT,
        status TEXT NOT NULL CHECK (status IN (
            'running', 'completed', 'failed', 'interrupted', 'cancelled'
        )),
        input_ref TEXT NOT NULL,
        output_ref TEXT,
        output_state_version INTEGER,
        output_text TEXT,
        usage_json TEXT,
        error_code TEXT,
        review_decision TEXT CHECK (
            review_decision IS NULL OR review_decision IN ('accept', 'revise')
        ),
        UNIQUE (task_id, round, role),
        FOREIGN KEY (task_id, state_version)
            REFERENCES state_versions(task_id, version),
        FOREIGN KEY (task_id, output_state_version)
            REFERENCES state_versions(task_id, version)
    )
    """,
    "CREATE INDEX idx_agent_turns_task_order ON agent_turns(task_id, round, role)",
)

_MIGRATION_3 = (
    """
    CREATE TABLE tool_requests (
        id TEXT PRIMARY KEY,
        task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
        turn_id TEXT REFERENCES agent_turns(id) ON DELETE SET NULL,
        tool_name TEXT NOT NULL,
        arguments_json TEXT NOT NULL,
        argument_hash TEXT NOT NULL,
        risk TEXT NOT NULL CHECK (risk IN ('read', 'write', 'network', 'destructive')),
        status TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'rejected', 'completed', 'failed')),
        created_at TEXT NOT NULL,
        expires_at TEXT,
        result_json TEXT
    )
    """,
    """
    CREATE TABLE approvals (
        id TEXT PRIMARY KEY,
        tool_request_id TEXT NOT NULL REFERENCES tool_requests(id) ON DELETE CASCADE,
        decision TEXT NOT NULL CHECK (decision IN ('approved', 'rejected')),
        decided_at TEXT NOT NULL,
        operator_note TEXT,
        UNIQUE (tool_request_id)
    )
    """,
    "CREATE INDEX idx_tool_requests_task_status ON tool_requests(task_id, status, created_at)",
)

_MIGRATION_4 = (
    "ALTER TABLE approvals ADD COLUMN request_hash TEXT NOT NULL DEFAULT ''",
)

_MIGRATION_5 = (
    "ALTER TABLE tasks ADD COLUMN allow_shell INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE tasks ADD COLUMN allow_network INTEGER NOT NULL DEFAULT 0",
)

_MIGRATION_6 = (
    "ALTER TABLE tasks ADD COLUMN hosted_provider_consent INTEGER NOT NULL DEFAULT 0",
)

_MIGRATIONS: dict[int, tuple[str, ...]] = {
    1: _MIGRATION_1,
    2: _MIGRATION_2,
    3: _MIGRATION_3,
    4: _MIGRATION_4,
    5: _MIGRATION_5,
    6: _MIGRATION_6,
}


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
