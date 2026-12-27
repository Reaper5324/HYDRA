"""Offline checks for persisted sequential agent execution."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hydra_system.domain.agents import (
    AgentRole,
    GenerationRequest,
    GenerationResult,
    ReviewDecision,
    TurnStatus,
)
from hydra_system.domain.tasks import AuditEvent, TaskStatus
from hydra_system.orchestration.runner import AgentRunner
from hydra_system.providers.protocol import ProviderGenerationError
from hydra_system.services.task_service import TaskService
from hydra_system.storage.database import Database
from hydra_system.storage.encoding import decode_json_object

FIXED_TIME = datetime(2026, 12, 27, 10, 30, tzinfo=UTC)


class SimulatedProcessExit(BaseException):
    """Leave a committed running turn behind as if the process had exited."""


class ScriptedProvider:
    provider_name = "test-provider"
    model_name = "scripted-model"

    def __init__(
        self,
        *,
        decisions: tuple[ReviewDecision, ...] = (ReviewDecision.ACCEPT,),
        fail_role: AgentRole | None = None,
        crash_role: AgentRole | None = None,
        cancel_role: AgentRole | None = None,
        proposal_role: AgentRole | None = None,
        database: Database | None = None,
    ) -> None:
        self.decisions = iter(decisions)
        self.fail_role = fail_role
        self.crash_role = crash_role
        self.cancel_role = cancel_role
        self.proposal_role = proposal_role
        self.database = database
        self.requests: list[GenerationRequest] = []

    def generate(self, request: GenerationRequest) -> GenerationResult:
        self.requests.append(request)
        if request.role is self.crash_role:
            raise SimulatedProcessExit
        if request.role is self.fail_role:
            raise ProviderGenerationError("provider failure must not leak")
        if request.role is self.cancel_role:
            assert self.database is not None
            TaskService(self.database).cancel_task(request.task_id)
        return GenerationResult(
            role=request.role,
            provider=self.provider_name,
            model=self.model_name,
            text=f"{request.role.value} result",
            tool_proposals=(
                ({"name": "write_file", "arguments": {"path": "not-executed"}},)
                if request.role is self.proposal_role
                else ()
            ),
            review_decision=(
                next(self.decisions)
                if request.role is AgentRole.REVIEWER
                else None
            ),
        )

    def health_check(self) -> bool:
        return True

    def list_models(self) -> list[str]:
        return [self.model_name]


def _task_service(database: Database) -> TaskService:
    ids = iter(("task-id", "creation-event"))
    return TaskService(database, id_factory=lambda: next(ids), clock=lambda: FIXED_TIME)


def test_runner_commits_each_role_in_order_with_latest_snapshot(
    database: Database, tmp_path: Path
) -> None:
    task = _task_service(database).create_task("Objective", tmp_path)
    provider = ScriptedProvider()
    result = AgentRunner(database, provider, clock=lambda: FIXED_TIME).run(task.id)

    assert result.status is TaskStatus.COMPLETED
    assert [(turn.round, turn.role, turn.status) for turn in result.turns] == [
        (1, AgentRole.PLANNER, TurnStatus.COMPLETED),
        (1, AgentRole.BUILDER, TurnStatus.COMPLETED),
        (1, AgentRole.REVIEWER, TurnStatus.COMPLETED),
    ]
    assert [request.state_version for request in provider.requests] == [1, 2, 3]
    assert "untrusted" in provider.requests[0].system_prompt
    builder_snapshot = decode_json_object(provider.requests[1].snapshot_json)
    builder_rounds = builder_snapshot.get("rounds")
    assert isinstance(builder_rounds, dict)
    first_round = builder_rounds.get("1")
    assert isinstance(first_round, dict)
    planner_result = first_round.get("planner")
    assert isinstance(planner_result, dict)
    assert planner_result.get("text") == "planner result"
    reviewer_snapshot = decode_json_object(provider.requests[2].snapshot_json)
    reviewer_rounds = reviewer_snapshot.get("rounds")
    assert isinstance(reviewer_rounds, dict)
    reviewer_round = reviewer_rounds.get("1")
    assert isinstance(reviewer_round, dict)
    builder_result = reviewer_round.get("builder")
    assert isinstance(builder_result, dict)
    assert builder_result.get("text") == "builder result"
    assert [turn.output_state_version for turn in result.turns] == [2, 3, 4]
    assert [turn.input_ref for turn in result.turns] == [
        "state://task-id/1",
        "state://task-id/2",
        "state://task-id/3",
    ]
    assert [turn.output_ref for turn in result.turns] == [
        "state://task-id/2",
        "state://task-id/3",
        "state://task-id/4",
    ]
    with database.connection() as connection:
        assert int(connection.execute("SELECT count(*) FROM state_versions").fetchone()[0]) == 4
        assert int(connection.execute("SELECT count(*) FROM agent_turns").fetchone()[0]) == 3


def test_review_revision_starts_a_new_ordered_round(database: Database, tmp_path: Path) -> None:
    task = _task_service(database).create_task("Objective", tmp_path)
    provider = ScriptedProvider(
        decisions=(ReviewDecision.REVISE, ReviewDecision.ACCEPT)
    )

    result = AgentRunner(database, provider).run(task.id, max_review_rounds=2)

    assert result.status is TaskStatus.COMPLETED
    assert [(turn.round, turn.role) for turn in result.turns] == [
        (1, AgentRole.PLANNER),
        (1, AgentRole.BUILDER),
        (1, AgentRole.REVIEWER),
        (2, AgentRole.PLANNER),
        (2, AgentRole.BUILDER),
        (2, AgentRole.REVIEWER),
    ]
    assert result.turns[2].review_decision is ReviewDecision.REVISE
    assert result.turns[3].state_version == result.turns[2].output_state_version


def test_round_limit_requires_operator_review_instead_of_claiming_success(
    database: Database, tmp_path: Path
) -> None:
    task = _task_service(database).create_task("Objective", tmp_path)
    provider = ScriptedProvider(
        decisions=(ReviewDecision.REVISE, ReviewDecision.REVISE)
    )

    result = AgentRunner(database, provider).run(task.id, max_review_rounds=2)

    assert result.status is TaskStatus.NEEDS_OPERATOR_REVIEW
    assert len(result.turns) == 6
    assert result.turns[-1].review_decision is ReviewDecision.REVISE


def test_provider_exception_is_persisted_without_leaking_exception_text(
    database: Database, tmp_path: Path
) -> None:
    task = _task_service(database).create_task("Objective", tmp_path)
    provider = ScriptedProvider(fail_role=AgentRole.PLANNER)

    runner = AgentRunner(database, provider)
    result = runner.run(task.id)

    assert result.status is TaskStatus.FAILED
    assert result.error_code == "provider_error"
    assert "must not leak" not in result.message
    assert result.turns[0].status is TurnStatus.FAILED
    assert result.turns[0].error_code == "provider_error"
    assert result.turns[0].output_state_version is None


def test_explicit_resume_after_failure_starts_new_round_without_replaying(
    database: Database, tmp_path: Path
) -> None:
    task = _task_service(database).create_task("Objective", tmp_path)
    provider = ScriptedProvider(fail_role=AgentRole.PLANNER)
    runner = AgentRunner(database, provider)

    failed = runner.run(task.id, max_review_rounds=2)
    provider.fail_role = None
    resumed = runner.resume(task.id, max_review_rounds=2)

    assert failed.status is TaskStatus.FAILED
    assert resumed.status is TaskStatus.COMPLETED
    assert [(turn.round, turn.role, turn.status) for turn in resumed.turns] == [
        (1, AgentRole.PLANNER, TurnStatus.FAILED),
        (2, AgentRole.PLANNER, TurnStatus.COMPLETED),
        (2, AgentRole.BUILDER, TurnStatus.COMPLETED),
        (2, AgentRole.REVIEWER, TurnStatus.COMPLETED),
    ]
    assert [request.role for request in provider.requests] == [
        AgentRole.PLANNER,
        AgentRole.PLANNER,
        AgentRole.BUILDER,
        AgentRole.REVIEWER,
    ]


def test_running_turn_is_marked_interrupted_and_not_replayed_on_resume(
    database: Database, tmp_path: Path
) -> None:
    task = _task_service(database).create_task("Objective", tmp_path)
    provider = ScriptedProvider(crash_role=AgentRole.BUILDER)
    runner = AgentRunner(database, provider)

    with pytest.raises(SimulatedProcessExit):
        runner.run(task.id)

    result = runner.resume(task.id)

    assert result.status is TaskStatus.NEEDS_OPERATOR_REVIEW
    assert [(turn.role, turn.status) for turn in result.turns] == [
        (AgentRole.PLANNER, TurnStatus.COMPLETED),
        (AgentRole.BUILDER, TurnStatus.INTERRUPTED),
    ]
    assert [request.role for request in provider.requests] == [
        AgentRole.PLANNER,
        AgentRole.BUILDER,
    ]
    assert result.turns[0].output_state_version == 2
    assert result.turns[1].error_code == "process_interrupted"


def test_external_cancellation_does_not_commit_provider_result(
    database: Database, tmp_path: Path
) -> None:
    task = _task_service(database).create_task("Objective", tmp_path)
    provider = ScriptedProvider(cancel_role=AgentRole.PLANNER, database=database)

    result = AgentRunner(database, provider).run(task.id)

    assert result.status is TaskStatus.CANCELLED
    assert result.turns[0].status is TurnStatus.CANCELLED
    with database.connection() as connection:
        assert int(connection.execute("SELECT count(*) FROM state_versions").fetchone()[0]) == 1


def test_tool_proposals_fail_closed_and_are_never_executed(
    database: Database, tmp_path: Path
) -> None:
    task = _task_service(database).create_task("Objective", tmp_path)
    provider = ScriptedProvider(proposal_role=AgentRole.PLANNER)

    result = AgentRunner(database, provider).run(task.id)

    assert result.status is TaskStatus.FAILED
    assert result.error_code == "unsupported_tool_proposals"
    assert len(provider.requests) == 1
    with database.connection() as connection:
        assert int(connection.execute("SELECT count(*) FROM state_versions").fetchone()[0]) == 1


def test_turn_state_and_audit_commit_roll_back_together(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = _task_service(database).create_task("Objective", tmp_path)
    runner = AgentRunner(database, ScriptedProvider())
    append_event = runner._events.append

    def append_then_fail(
        connection: sqlite3.Connection,
        *,
        task_id: str,
        event_type: str,
        payload: dict[str, object],
        timestamp: datetime,
        event_id: str | None = None,
    ) -> AuditEvent:
        event = append_event(
            connection,
            task_id=task_id,
            event_type=event_type,
            payload=payload,
            timestamp=timestamp,
            event_id=event_id,
        )
        if event_type == "agent_turn.completed":
            raise RuntimeError("injected commit failure")
        return event

    monkeypatch.setattr(runner._events, "append", append_then_fail)

    with pytest.raises(RuntimeError, match="injected commit failure"):
        runner.run(task.id)

    with database.connection() as connection:
        assert int(connection.execute("SELECT count(*) FROM state_versions").fetchone()[0]) == 1
        assert int(connection.execute(
            "SELECT count(*) FROM audit_events WHERE event_type = 'agent_turn.completed'"
        ).fetchone()[0]) == 0
        row = connection.execute("SELECT status FROM agent_turns").fetchone()
        assert row is not None and row["status"] == TurnStatus.RUNNING.value

    recovered = runner.resume(task.id)
    assert recovered.status is TaskStatus.NEEDS_OPERATOR_REVIEW
    assert recovered.turns[0].status is TurnStatus.INTERRUPTED
