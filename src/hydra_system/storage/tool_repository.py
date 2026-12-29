"""Persistence for canonical tool requests and one-use approvals."""

from __future__ import annotations

import sqlite3
from datetime import datetime

from hydra_system.storage.encoding import (
    decode_json_object,
    encode_json,
    format_timestamp,
    parse_timestamp,
)
from hydra_system.tools.protocol import RiskClass, ToolRequest, ToolRequestStatus


class ToolRequestRepository:
    def create(self, connection: sqlite3.Connection, request: ToolRequest, created_at: datetime) -> None:
        connection.execute(
            """
            INSERT INTO tool_requests (
                id, task_id, turn_id, tool_name, arguments_json, argument_hash,
                risk, status, created_at, expires_at, result_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                request.id,
                request.task_id,
                request.turn_id,
                request.tool_name,
                encode_json(request.arguments),
                request.argument_hash,
                request.risk.value,
                request.status.value,
                format_timestamp(created_at),
                format_timestamp(request.expires_at) if request.expires_at is not None else None,
                encode_json(request.result_json) if request.result_json is not None else None,
            ),
        )

    def get(self, connection: sqlite3.Connection, request_id: str) -> ToolRequest | None:
        row = connection.execute(
            "SELECT * FROM tool_requests WHERE id = ?", (request_id,)
        ).fetchone()
        if row is None:
            return None
        result_json = row["result_json"]
        return ToolRequest(
            id=str(row["id"]),
            task_id=str(row["task_id"]),
            turn_id=(str(row["turn_id"]) if row["turn_id"] is not None else None),
            tool_name=str(row["tool_name"]),
            arguments=decode_json_object(str(row["arguments_json"])),
            argument_hash=str(row["argument_hash"]),
            risk=RiskClass(str(row["risk"])),
            status=ToolRequestStatus(str(row["status"])),
            created_at=parse_timestamp(str(row["created_at"])),
            expires_at=(
                parse_timestamp(str(row["expires_at"]))
                if row["expires_at"] is not None
                else None
            ),
            result_json=(
                decode_json_object(str(result_json)) if result_json is not None else None
            ),
        )

    def list_for_task(self, connection: sqlite3.Connection, task_id: str) -> list[ToolRequest]:
        rows = connection.execute(
            "SELECT id FROM tool_requests WHERE task_id = ? ORDER BY created_at",
            (task_id,),
        ).fetchall()
        return [
            request
            for row in rows
            if (request := self.get(connection, str(row["id"]))) is not None
        ]

    def set_status(
        self,
        connection: sqlite3.Connection,
        request_id: str,
        status: ToolRequestStatus,
        result_json: dict[str, object] | None = None,
    ) -> None:
        connection.execute(
            """
            UPDATE tool_requests
            SET status = ?, result_json = ?
            WHERE id = ?
            """,
            (
                status.value,
                encode_json(result_json) if result_json is not None else None,
                request_id,
            ),
        )


class ApprovalRepository:
    def decide(
        self,
        connection: sqlite3.Connection,
        approval_id: str,
        request: ToolRequest,
        decision: str,
        decided_at: datetime,
        note: str | None,
    ) -> None:
        connection.execute(
            """
            INSERT INTO approvals (
                id, tool_request_id, request_hash, decision, decided_at, operator_note
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                approval_id,
                request.id,
                request.argument_hash,
                decision,
                format_timestamp(decided_at),
                note,
            ),
        )
        connection.execute(
            "UPDATE tool_requests SET status = ? WHERE id = ?",
            ("approved" if decision == "approved" else "rejected", request.id),
        )

    def get_for_request(
        self, connection: sqlite3.Connection, request_id: str
    ) -> tuple[str, str] | None:
        row = connection.execute(
            """
            SELECT decision, request_hash
            FROM approvals WHERE tool_request_id = ?
            """,
            (request_id,),
        ).fetchone()
        if row is None:
            return None
        return str(row["decision"]), str(row["request_hash"])

    def list_pending(
        self, connection: sqlite3.Connection
    ) -> list[ToolRequest]:
        rows = connection.execute(
            "SELECT id FROM tool_requests WHERE status = 'pending' ORDER BY created_at"
        ).fetchall()
        repository = ToolRequestRepository()
        return [
            request
            for row in rows
            if (request := repository.get(connection, str(row["id"]))) is not None
        ]
