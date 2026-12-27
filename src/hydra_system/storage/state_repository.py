"""Immutable task state-version row access."""

from __future__ import annotations

import sqlite3

from hydra_system.domain.tasks import StateVersion
from hydra_system.storage.encoding import (
    decode_json_object,
    encode_json,
    format_timestamp,
    parse_timestamp,
)


class StateRepository:
    """Read and write committed task snapshots using a caller-owned connection."""

    def insert(self, connection: sqlite3.Connection, state_version: StateVersion) -> None:
        connection.execute(
            """
            INSERT INTO state_versions (
                task_id, version, parent_version, summary, state_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                state_version.task_id,
                state_version.version,
                state_version.parent_version,
                state_version.summary,
                encode_json(state_version.state),
                format_timestamp(state_version.created_at),
            ),
        )

    def get(self, connection: sqlite3.Connection, task_id: str, version: int) -> StateVersion | None:
        row = connection.execute(
            "SELECT * FROM state_versions WHERE task_id = ? AND version = ?",
            (task_id, version),
        ).fetchone()
        if row is None:
            return None
        return StateVersion(
            task_id=str(row["task_id"]),
            version=int(row["version"]),
            parent_version=(int(row["parent_version"]) if row["parent_version"] is not None else None),
            summary=str(row["summary"]),
            state=decode_json_object(str(row["state_json"])),
            created_at=parse_timestamp(str(row["created_at"])),
        )
