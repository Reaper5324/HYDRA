"""Persistent access to Planner, Builder, and Reviewer turns."""

from __future__ import annotations

import sqlite3
from datetime import datetime

from hydra_system.domain.agents import (
    AgentRole,
    AgentTurn,
    ReviewDecision,
    TurnStatus,
    UsageRecord,
)
from hydra_system.storage.encoding import (
    decode_json_object,
    encode_json,
    format_timestamp,
    parse_timestamp,
)


class AgentTurnRepository:
    """Read and write turns using a caller-owned database transaction."""

    def insert(self, connection: sqlite3.Connection, turn: AgentTurn) -> None:
        if turn.status is not TurnStatus.RUNNING:
            raise ValueError("new agent turns must have running status")
        connection.execute(
            """
            INSERT INTO agent_turns (
                id, task_id, state_version, round, role, provider, model, started_at,
                ended_at, status, input_ref, output_ref, output_state_version, output_text,
                usage_json, error_code, review_decision
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                turn.id,
                turn.task_id,
                turn.state_version,
                turn.round,
                turn.role.value,
                turn.provider,
                turn.model,
                format_timestamp(turn.started_at),
                None,
                turn.status.value,
                turn.input_ref,
                None,
                None,
                None,
                None,
                None,
                None,
            ),
        )

    def get(
        self, connection: sqlite3.Connection, task_id: str, round_number: int, role: AgentRole
    ) -> AgentTurn | None:
        row = connection.execute(
            """
            SELECT * FROM agent_turns
            WHERE task_id = ? AND round = ? AND role = ?
            """,
            (task_id, round_number, role.value),
        ).fetchone()
        return self._to_turn(row) if row is not None else None

    def list_for_task(self, connection: sqlite3.Connection, task_id: str) -> list[AgentTurn]:
        rows = connection.execute(
            """
            SELECT * FROM agent_turns
            WHERE task_id = ?
            ORDER BY round, CASE role
                WHEN 'planner' THEN 1 WHEN 'builder' THEN 2 ELSE 3 END
            """,
            (task_id,),
        ).fetchall()
        return [self._to_turn(row) for row in rows]

    def list_running(self, connection: sqlite3.Connection, task_id: str) -> list[AgentTurn]:
        rows = connection.execute(
            "SELECT * FROM agent_turns WHERE task_id = ? AND status = 'running'",
            (task_id,),
        ).fetchall()
        return [self._to_turn(row) for row in rows]

    def complete(
        self,
        connection: sqlite3.Connection,
        *,
        turn_id: str,
        ended_at: datetime,
        output_ref: str,
        output_state_version: int,
        output_text: str,
        usage: UsageRecord | None,
        review_decision: ReviewDecision | None,
    ) -> None:
        usage_json = (
            encode_json(
                {
                    "input_tokens": usage.input_tokens,
                    "output_tokens": usage.output_tokens,
                    "total_tokens": usage.total_tokens,
                }
            )
            if usage is not None
            else None
        )
        cursor = connection.execute(
            """
            UPDATE agent_turns SET
                ended_at = ?, status = ?, output_ref = ?, output_state_version = ?,
                output_text = ?, usage_json = ?, error_code = NULL, review_decision = ?
            WHERE id = ? AND status = ?
            """,
            (
                format_timestamp(ended_at),
                TurnStatus.COMPLETED.value,
                output_ref,
                output_state_version,
                output_text,
                usage_json,
                review_decision.value if review_decision is not None else None,
                turn_id,
                TurnStatus.RUNNING.value,
            ),
        )
        if cursor.rowcount != 1:
            raise RuntimeError(f"Agent turn {turn_id} is no longer running")

    def finish(
        self,
        connection: sqlite3.Connection,
        *,
        turn_id: str,
        status: TurnStatus,
        ended_at: datetime,
        error_code: str | None = None,
    ) -> None:
        if status not in {TurnStatus.FAILED, TurnStatus.INTERRUPTED, TurnStatus.CANCELLED}:
            raise ValueError("agent turn must finish with a non-completed terminal status")
        cursor = connection.execute(
            """
            UPDATE agent_turns SET ended_at = ?, status = ?, error_code = ?
            WHERE id = ? AND status = ?
            """,
            (format_timestamp(ended_at), status.value, error_code, turn_id, TurnStatus.RUNNING.value),
        )
        if cursor.rowcount != 1:
            raise RuntimeError(f"Agent turn {turn_id} is no longer running")

    @staticmethod
    def _to_turn(row: sqlite3.Row) -> AgentTurn:
        usage_json = row["usage_json"]
        usage: UsageRecord | None = None
        if usage_json is not None:
            usage_data = decode_json_object(str(usage_json))
            usage = UsageRecord(
                input_tokens=_optional_int(usage_data.get("input_tokens")),
                output_tokens=_optional_int(usage_data.get("output_tokens")),
                total_tokens=_optional_int(usage_data.get("total_tokens")),
            )
        review_decision = row["review_decision"]
        return AgentTurn(
            id=str(row["id"]),
            task_id=str(row["task_id"]),
            state_version=int(row["state_version"]),
            round=int(row["round"]),
            role=AgentRole(str(row["role"])),
            provider=str(row["provider"]),
            model=str(row["model"]),
            started_at=parse_timestamp(str(row["started_at"])),
            ended_at=(
                parse_timestamp(str(row["ended_at"])) if row["ended_at"] is not None else None
            ),
            status=TurnStatus(str(row["status"])),
            input_ref=str(row["input_ref"]),
            output_ref=(str(row["output_ref"]) if row["output_ref"] is not None else None),
            output_state_version=(
                int(row["output_state_version"])
                if row["output_state_version"] is not None
                else None
            ),
            output_text=(str(row["output_text"]) if row["output_text"] is not None else None),
            usage=usage,
            error_code=(str(row["error_code"]) if row["error_code"] is not None else None),
            review_decision=(
                ReviewDecision(str(review_decision)) if review_decision is not None else None
            ),
        )


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("Stored usage values must be integers or null")
    return value
