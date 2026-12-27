"""Append-only audit event row access."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from uuid import uuid4

from hydra_system.domain.errors import DuplicateEventError
from hydra_system.domain.tasks import AuditEvent
from hydra_system.storage.encoding import (
    decode_json_object,
    encode_json,
    format_timestamp,
    parse_timestamp,
)


class EventRepository:
    """Append and list audit events using a caller-owned transaction."""

    def append(
        self,
        connection: sqlite3.Connection,
        *,
        task_id: str,
        event_type: str,
        payload: dict[str, object],
        timestamp: datetime,
        event_id: str | None = None,
    ) -> AuditEvent:
        if not event_type.strip():
            raise ValueError("event_type cannot be empty")
        canonical_payload = encode_json(payload)
        stable_event_id = event_id or str(uuid4())
        existing = connection.execute(
            "SELECT * FROM audit_events WHERE id = ?", (stable_event_id,)
        ).fetchone()
        if existing is not None:
            same_event = (
                str(existing["task_id"]) == task_id
                and str(existing["event_type"]) == event_type
                and str(existing["payload_json"]) == canonical_payload
                and str(existing["timestamp"]) == format_timestamp(timestamp)
            )
            if same_event:
                return self._to_event(existing)
            raise DuplicateEventError(f"Event ID {stable_event_id} was already used for another event.")

        next_sequence = int(
            connection.execute(
                "SELECT COALESCE(MAX(sequence), 0) + 1 FROM audit_events WHERE task_id = ?",
                (task_id,),
            ).fetchone()[0]
        )
        connection.execute(
            """
            INSERT INTO audit_events (
                id, task_id, sequence, event_type, timestamp, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                stable_event_id,
                task_id,
                next_sequence,
                event_type,
                format_timestamp(timestamp),
                canonical_payload,
            ),
        )
        row = connection.execute(
            "SELECT * FROM audit_events WHERE id = ?", (stable_event_id,)
        ).fetchone()
        if row is None:
            raise RuntimeError("Inserted audit event could not be read back")
        return self._to_event(row)

    def list_for_task(
        self,
        connection: sqlite3.Connection,
        task_id: str,
        *,
        limit: int = 200,
        offset: int = 0,
    ) -> list[AuditEvent]:
        if not 1 <= limit <= 1_000:
            raise ValueError("limit must be between 1 and 1000")
        if offset < 0:
            raise ValueError("offset cannot be negative")
        rows = connection.execute(
            """
            SELECT * FROM audit_events WHERE task_id = ?
            ORDER BY sequence LIMIT ? OFFSET ?
            """,
            (task_id, limit, offset),
        ).fetchall()
        return [self._to_event(row) for row in rows]

    @staticmethod
    def _to_event(row: sqlite3.Row) -> AuditEvent:
        return AuditEvent(
            id=str(row["id"]),
            task_id=str(row["task_id"]),
            sequence=int(row["sequence"]),
            event_type=str(row["event_type"]),
            timestamp=parse_timestamp(str(row["timestamp"])),
            payload=decode_json_object(str(row["payload_json"])),
        )
