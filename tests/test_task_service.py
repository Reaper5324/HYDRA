"""Task lifecycle, state snapshot, and audit event behavior."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hydra_system.domain.errors import (
    DuplicateEventError,
    InvalidTaskTransitionError,
    InvalidWorkspaceError,
    TaskNotFoundError,
)
from hydra_system.domain.tasks import AuditEvent, TaskStatus
from hydra_system.services.task_service import TaskService
from hydra_system.storage.database import Database
from hydra_system.storage.event_repository import EventRepository

FIXED_TIME = datetime(2026, 12, 27, 10, 30, tzinfo=UTC)


def _service(database: Database, ids: list[str] | None = None) -> TaskService:
    remaining_ids = iter(ids or ["task-1", "event-1", "event-2", "event-3"])
    return TaskService(database, id_factory=lambda: next(remaining_ids), clock=lambda: FIXED_TIME)


def test_create_task_commits_task_state_and_creation_event(
    database: Database, tmp_path: Path
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    task = _service(database).create_task("  Build a sample  ", workspace)

    assert task.id == "task-1"
    assert task.objective == "Build a sample"
    assert task.workspace_root == str(workspace.resolve())
    assert task.status is TaskStatus.CREATED
    assert task.current_version == 1
    assert _service(database).get_current_state(task.id).state == {
        "objective": "Build a sample"
    }
    events = _service(database).list_events(task.id)
    assert [(event.sequence, event.event_type) for event in events] == [(1, "task.created")]


@pytest.mark.parametrize("objective", ["", "   ", "\n\t"])
def test_create_task_rejects_empty_objective(
    database: Database, tmp_path: Path, objective: str
) -> None:
    with pytest.raises(ValueError, match="objective cannot be empty"):
        _service(database).create_task(objective, tmp_path)

    assert _service(database).list_tasks() == []


def test_create_task_rejects_missing_or_file_workspace(database: Database, tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    file_path = tmp_path / "file.txt"
    file_path.write_text("not a directory", encoding="utf-8")

    with pytest.raises(InvalidWorkspaceError):
        _service(database).create_task("Objective", missing)
    with pytest.raises(InvalidWorkspaceError):
        _service(database).create_task("Objective", file_path)


def test_status_transition_is_audited_and_terminal_cancel_is_rejected(
    database: Database, tmp_path: Path
) -> None:
    task = _service(database).create_task("Objective", tmp_path)
    running = _service(database).transition_task(task.id, TaskStatus.RUNNING)
    cancelled = _service(database).cancel_task(task.id)

    assert running.status is TaskStatus.RUNNING
    assert cancelled.status is TaskStatus.CANCELLED
    assert [event.sequence for event in _service(database).list_events(task.id)] == [1, 2, 3]
    with pytest.raises(InvalidTaskTransitionError):
        _service(database).cancel_task(task.id)


def test_status_transition_rolls_back_when_audit_append_fails(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(database)
    task = service.create_task("Objective", tmp_path)
    append_event = service._events.append

    def append_then_fail(
        connection: sqlite3.Connection,
        *,
        task_id: str,
        event_type: str,
        payload: dict[str, object],
        timestamp: datetime,
        event_id: str | None = None,
    ) -> AuditEvent:
        append_event(
            connection,
            task_id=task_id,
            event_type=event_type,
            payload=payload,
            timestamp=timestamp,
            event_id=event_id,
        )
        raise RuntimeError("force audit rollback")

    monkeypatch.setattr(service._events, "append", append_then_fail)

    with pytest.raises(RuntimeError, match="force audit rollback"):
        service.transition_task(task.id, TaskStatus.RUNNING)

    assert service.get_task(task.id).status is TaskStatus.CREATED
    assert [(event.sequence, event.event_type) for event in service.list_events(task.id)] == [
        (1, "task.created")
    ]


def test_task_delete_cascades_history_but_leaves_workspace(database: Database, tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    file_path = workspace / "keep.txt"
    file_path.write_text("keep", encoding="utf-8")
    task = _service(database).create_task("Objective", workspace)

    assert _service(database).delete_task(task.id)
    assert not _service(database).delete_task(task.id)
    assert file_path.read_text(encoding="utf-8") == "keep"
    with pytest.raises(TaskNotFoundError):
        _service(database).get_task(task.id)
    with database.connection() as connection:
        assert connection.execute("SELECT count(*) FROM state_versions").fetchone()[0] == 0
        assert connection.execute("SELECT count(*) FROM audit_events").fetchone()[0] == 0


def test_create_task_rolls_back_when_initial_state_insert_fails(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(database)

    def fail_state_insert(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("force state rollback")

    monkeypatch.setattr(service._states, "insert", fail_state_insert)

    with pytest.raises(RuntimeError, match="force state rollback"):
        service.create_task("Objective", tmp_path)

    assert service.list_tasks() == []
    with database.connection() as connection:
        assert int(connection.execute("SELECT count(*) FROM state_versions").fetchone()[0]) == 0
        assert int(connection.execute("SELECT count(*) FROM audit_events").fetchone()[0]) == 0


def test_event_append_is_idempotent_and_sequence_is_per_task(database: Database) -> None:
    service = _service(database)
    workspace = database.path.parent
    task = service.create_task("Objective", workspace)
    event_repository = EventRepository()

    with database.transaction() as connection:
        first = event_repository.append(
            connection,
            task_id=task.id,
            event_type="example",
            payload={"value": 1},
            timestamp=FIXED_TIME,
            event_id="stable-event",
        )
        duplicate = event_repository.append(
            connection,
            task_id=task.id,
            event_type="example",
            payload={"value": 1},
            timestamp=FIXED_TIME,
            event_id="stable-event",
        )

    assert duplicate == first
    with pytest.raises(DuplicateEventError), database.transaction() as connection:
        event_repository.append(
            connection,
            task_id=task.id,
            event_type="example",
            payload={"value": 2},
            timestamp=FIXED_TIME,
            event_id="stable-event",
        )
    assert [event.sequence for event in service.list_events(task.id)] == [1, 2]


def test_task_list_is_bounded_and_ordered(database: Database, tmp_path: Path) -> None:
    service = _service(database, ["task-a", "event-a", "task-b", "event-b"])
    service.create_task("First", tmp_path)
    service.create_task("Second", tmp_path)

    assert [task.id for task in service.list_tasks(limit=1)] == ["task-a"]
    with pytest.raises(ValueError, match="limit"):
        service.list_tasks(limit=201)
