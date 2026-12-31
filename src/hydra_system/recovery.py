"""Conservative startup recovery: never replay an unknown consequential action."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from hydra_system.domain.agents import TurnStatus
from hydra_system.domain.tasks import ALLOWED_TASK_TRANSITIONS, TaskStatus
from hydra_system.storage.agent_turn_repository import AgentTurnRepository
from hydra_system.storage.database import Database
from hydra_system.storage.event_repository import EventRepository
from hydra_system.storage.task_repository import TaskRepository
from hydra_system.storage.tool_repository import ToolRequestRepository
from hydra_system.tools.protocol import ToolRequestStatus

_NON_IDEMPOTENT_PREFIXES = ("shell.", "web.", "mcp.")


@dataclass(frozen=True, slots=True)
class RecoveryReport:
    tasks_flagged: tuple[str, ...]
    turns_interrupted: tuple[str, ...]
    tool_requests_flagged: tuple[str, ...]


def recover_tasks(database: Database | None = None) -> RecoveryReport:
    """Reconcile interrupted tasks, in-flight turns, and unknown tool outcomes."""
    database = database or Database()
    database.ensure_schema()
    flagged_tasks: list[str] = []
    interrupted_turns: list[str] = []
    flagged_tools: list[str] = []
    now = datetime.now(UTC)
    tasks = TaskRepository()
    events = EventRepository()
    turns = AgentTurnRepository()
    tool_requests = ToolRequestRepository()

    with database.transaction() as connection:
        rows = connection.execute(
            "SELECT id, status FROM tasks WHERE status IN ('running', 'awaiting_approval')"
        ).fetchall()
        for row in rows:
            task_id = str(row["id"])
            old_status = TaskStatus(str(row["status"]))
            if TaskStatus.NEEDS_OPERATOR_REVIEW not in ALLOWED_TASK_TRANSITIONS[old_status]:
                continue
            for running_turn in turns.list_running(connection, task_id):
                turns.finish(
                    connection,
                    turn_id=running_turn.id,
                    status=TurnStatus.INTERRUPTED,
                    ended_at=now,
                    error_code="process_interrupted",
                )
                events.append(
                    connection,
                    task_id=task_id,
                    event_type="agent_turn.interrupted",
                    payload={
                        "turn_id": running_turn.id,
                        "round": running_turn.round,
                        "role": running_turn.role.value,
                        "reason": "startup_recovery",
                    },
                    timestamp=now,
                )
                interrupted_turns.append(running_turn.id)

            for request in tool_requests.list_for_task(connection, task_id):
                if request.status is ToolRequestStatus.APPROVED and (
                    request.tool_name.startswith(_NON_IDEMPOTENT_PREFIXES)
                ):
                    tool_requests.set_status(
                        connection,
                        request.id,
                        ToolRequestStatus.FAILED,
                        {"error": "outcome_unknown_after_interruption"},
                    )
                    events.append(
                        connection,
                        task_id=task_id,
                        event_type="tool_request.recovery_flagged",
                        payload={
                            "tool_request_id": request.id,
                            "tool_name": request.tool_name,
                            "reason": "outcome_unknown_after_interruption",
                        },
                        timestamp=now,
                    )
                    flagged_tools.append(request.id)

            if tasks.update_status(
                connection,
                task_id=task_id,
                expected_status=old_status,
                new_status=TaskStatus.NEEDS_OPERATOR_REVIEW,
                updated_at=now,
            ):
                events.append(
                    connection,
                    task_id=task_id,
                    event_type="task.recovery_required",
                    payload={"from": old_status.value, "reason": "startup_recovery"},
                    timestamp=now,
                )
                flagged_tasks.append(task_id)

    return RecoveryReport(
        tasks_flagged=tuple(flagged_tasks),
        turns_interrupted=tuple(interrupted_turns),
        tool_requests_flagged=tuple(flagged_tools),
    )


def recover_on_startup(database: Database | None = None) -> list[str]:
    return list(recover_tasks(database).tasks_flagged)
