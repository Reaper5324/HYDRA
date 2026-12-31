"""Transactional task lifecycle use cases."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from hydra_system.domain.errors import (
    InvalidTaskTransitionError,
    InvalidWorkspaceError,
    TaskNotFoundError,
)
from hydra_system.domain.tasks import (
    ALLOWED_TASK_TRANSITIONS,
    AuditEvent,
    StateVersion,
    Task,
    TaskStatus,
)
from hydra_system.storage.database import Database
from hydra_system.storage.encoding import encode_json
from hydra_system.storage.event_repository import EventRepository
from hydra_system.storage.state_repository import StateRepository
from hydra_system.storage.task_repository import TaskRepository


class TaskService:
    """Coordinates task, state-version, and event writes in SQLite transactions."""

    def __init__(
        self,
        database: Database | None = None,
        *,
        id_factory: Callable[[], str] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.database = database or Database()
        self.database.ensure_schema()
        self._id_factory = id_factory or (lambda: str(uuid4()))
        self._clock = clock or (lambda: datetime.now(UTC))
        self._tasks = TaskRepository()
        self._states = StateRepository()
        self._events = EventRepository()

    def create_task(
        self,
        objective: str,
        workspace_root: Path,
        *,
        allow_shell: bool = False,
        allow_network: bool = False,
        hosted_provider_consent: bool = False,
    ) -> Task:
        """Create a task, initial state snapshot, and audit event atomically."""
        normalized_objective = objective.strip()
        if not normalized_objective:
            raise ValueError("Task objective cannot be empty")
        try:
            canonical_workspace = workspace_root.expanduser().resolve(strict=True)
        except (FileNotFoundError, OSError) as error:
            raise InvalidWorkspaceError(f"Workspace does not exist: {workspace_root}") from error
        if not canonical_workspace.is_dir():
            raise InvalidWorkspaceError(f"Workspace is not a directory: {canonical_workspace}")

        timestamp = self._clock()
        task_id = self._id_factory()
        task = Task(
            id=task_id,
            objective=normalized_objective,
            workspace_root=str(canonical_workspace),
            status=TaskStatus.CREATED,
            current_version=1,
            created_at=timestamp,
            updated_at=timestamp,
            allow_shell=allow_shell,
            allow_network=allow_network,
            hosted_provider_consent=hosted_provider_consent,
        )
        initial_state = StateVersion(
            task_id=task_id,
            version=1,
            parent_version=None,
            summary="Task created",
            state={"objective": normalized_objective},
            created_at=timestamp,
        )
        # Validate JSON before opening the transaction so failures leave no partial records.
        encode_json(initial_state.state)

        with self.database.transaction() as connection:
            self._tasks.insert(connection, task)
            self._states.insert(connection, initial_state)
            self._events.append(
                connection,
                task_id=task_id,
                event_type="task.created",
                payload={
                    "initial_version": 1,
                    "workspace_root": str(canonical_workspace),
                    "allow_shell": allow_shell,
                    "allow_network": allow_network,
                    "hosted_provider_consent": hosted_provider_consent,
                },
                timestamp=timestamp,
                event_id=self._id_factory(),
            )
        return task

    def get_task(self, task_id: str) -> Task:
        with self.database.connection() as connection:
            task = self._tasks.get(connection, task_id)
        if task is None:
            raise TaskNotFoundError(f"Task not found: {task_id}")
        return task

    def get_current_state(self, task_id: str) -> StateVersion:
        with self.database.connection() as connection:
            task = self._tasks.get(connection, task_id)
            if task is None:
                raise TaskNotFoundError(f"Task not found: {task_id}")
            state = self._states.get(connection, task_id, task.current_version)
        if state is None:
            raise RuntimeError(f"Task {task_id} points to a missing state version")
        return state

    def list_tasks(self, *, limit: int = 50, offset: int = 0) -> list[Task]:
        with self.database.connection() as connection:
            return self._tasks.list(connection, limit=limit, offset=offset)

    def list_events(self, task_id: str, *, limit: int = 200, offset: int = 0) -> list[AuditEvent]:
        with self.database.connection() as connection:
            if self._tasks.get(connection, task_id) is None:
                raise TaskNotFoundError(f"Task not found: {task_id}")
            return self._events.list_for_task(connection, task_id, limit=limit, offset=offset)

    def transition_task(self, task_id: str, new_status: TaskStatus) -> Task:
        """Apply a valid status transition and audit it in one transaction."""
        timestamp = self._clock()
        with self.database.transaction() as connection:
            current_task = self._tasks.get(connection, task_id)
            if current_task is None:
                raise TaskNotFoundError(f"Task not found: {task_id}")
            if new_status not in ALLOWED_TASK_TRANSITIONS[current_task.status]:
                raise InvalidTaskTransitionError(
                    f"Task {task_id} cannot move from {current_task.status.value} "
                    f"to {new_status.value}."
                )
            updated = self._tasks.update_status(
                connection,
                task_id=task_id,
                expected_status=current_task.status,
                new_status=new_status,
                updated_at=timestamp,
            )
            if not updated:
                raise InvalidTaskTransitionError(f"Task {task_id} changed during the transition.")
            self._events.append(
                connection,
                task_id=task_id,
                event_type="task.status_changed",
                payload={"from": current_task.status.value, "to": new_status.value},
                timestamp=timestamp,
            )
            return Task(
                id=current_task.id,
                objective=current_task.objective,
                workspace_root=current_task.workspace_root,
                status=new_status,
                current_version=current_task.current_version,
                created_at=current_task.created_at,
                updated_at=timestamp,
                allow_shell=current_task.allow_shell,
                allow_network=current_task.allow_network,
                hosted_provider_consent=current_task.hosted_provider_consent,
            )

    def set_tool_permissions(
        self,
        task_id: str,
        *,
        allow_shell: bool | None = None,
        allow_network: bool | None = None,
    ) -> Task:
        """Explicitly enable or disable shell/network tools for one task."""
        timestamp = self._clock()
        with self.database.transaction() as connection:
            current_task = self._tasks.get(connection, task_id)
            if current_task is None:
                raise TaskNotFoundError(f"Task not found: {task_id}")
            new_shell = current_task.allow_shell if allow_shell is None else allow_shell
            new_network = current_task.allow_network if allow_network is None else allow_network
            self._tasks.set_tool_permissions(
                connection,
                task_id=task_id,
                allow_shell=new_shell,
                allow_network=new_network,
                updated_at=timestamp,
            )
            self._events.append(
                connection,
                task_id=task_id,
                event_type="task.tool_permissions_changed",
                payload={
                    "allow_shell": new_shell,
                    "allow_network": new_network,
                },
                timestamp=timestamp,
            )
            return Task(
                id=current_task.id,
                objective=current_task.objective,
                workspace_root=current_task.workspace_root,
                status=current_task.status,
                current_version=current_task.current_version,
                created_at=current_task.created_at,
                updated_at=timestamp,
                allow_shell=new_shell,
                allow_network=new_network,
                hosted_provider_consent=current_task.hosted_provider_consent,
            )

    def set_hosted_consent(self, task_id: str, *, granted: bool) -> Task:
        """Persist task-level consent before sending task data to hosted providers."""
        timestamp = self._clock()
        with self.database.transaction() as connection:
            current_task = self._tasks.get(connection, task_id)
            if current_task is None:
                raise TaskNotFoundError(f"Task not found: {task_id}")
            self._tasks.set_hosted_consent(
                connection,
                task_id=task_id,
                granted=granted,
                updated_at=timestamp,
            )
            self._events.append(
                connection,
                task_id=task_id,
                event_type="task.hosted_consent_changed",
                payload={"granted": granted},
                timestamp=timestamp,
            )
            return Task(
                id=current_task.id,
                objective=current_task.objective,
                workspace_root=current_task.workspace_root,
                status=current_task.status,
                current_version=current_task.current_version,
                created_at=current_task.created_at,
                updated_at=timestamp,
                allow_shell=current_task.allow_shell,
                allow_network=current_task.allow_network,
                hosted_provider_consent=granted,
            )

    def cancel_task(self, task_id: str) -> Task:
        """Cancel a task that has not already completed or been cancelled."""
        return self.transition_task(task_id, TaskStatus.CANCELLED)

    def delete_task(self, task_id: str) -> bool:
        """Delete a task and all owned state/events; never touch its workspace."""
        with self.database.transaction() as connection:
            return self._tasks.delete(connection, task_id)

    def export_task(self, task_id: str) -> dict[str, object]:
        """Return full task history for export; never includes provider credentials."""
        with self.database.connection() as connection:
            task = self._tasks.get(connection, task_id)
            if task is None:
                raise TaskNotFoundError(f"Task not found: {task_id}")
            state_rows = connection.execute(
                "SELECT version, parent_version, summary, state_json, created_at "
                "FROM state_versions WHERE task_id = ? ORDER BY version",
                (task_id,),
            ).fetchall()
            turn_rows = connection.execute(
                "SELECT id, round, role, provider, model, status, state_version, "
                "output_state_version, output_text, error_code, review_decision, started_at, ended_at "
                "FROM agent_turns WHERE task_id = ? ORDER BY round, started_at",
                (task_id,),
            ).fetchall()
            tool_rows = connection.execute(
                "SELECT id, turn_id, tool_name, arguments_json, argument_hash, risk, status, "
                "created_at, expires_at, result_json "
                "FROM tool_requests WHERE task_id = ? ORDER BY created_at",
                (task_id,),
            ).fetchall()
            approval_rows = connection.execute(
                "SELECT a.id, a.tool_request_id, a.decision, a.request_hash, a.decided_at, a.operator_note "
                "FROM approvals a JOIN tool_requests t ON t.id = a.tool_request_id "
                "WHERE t.task_id = ? ORDER BY a.decided_at",
                (task_id,),
            ).fetchall()
            events = self._events.list_for_task(connection, task_id, limit=1_000)

        import json

        return {
            "warning": (
                "This export may contain prompts, state snapshots, and tool outputs; "
                "inspect before sharing. Provider credentials are never included."
            ),
            "task": {
                "id": task.id,
                "objective": task.objective,
                "workspace_root": task.workspace_root,
                "status": task.status.value,
                "allow_shell": task.allow_shell,
                "allow_network": task.allow_network,
                "hosted_provider_consent": task.hosted_provider_consent,
                "current_version": task.current_version,
                "created_at": task.created_at.isoformat(),
                "updated_at": task.updated_at.isoformat(),
            },
            "state_versions": [
                {
                    "version": int(row["version"]),
                    "parent_version": row["parent_version"],
                    "summary": str(row["summary"]),
                    "state": json.loads(str(row["state_json"])),
                    "created_at": str(row["created_at"]),
                }
                for row in state_rows
            ],
            "agent_turns": [dict(row) for row in turn_rows],
            "tool_requests": [
                {
                    "id": str(row["id"]),
                    "turn_id": row["turn_id"],
                    "tool_name": str(row["tool_name"]),
                    "arguments": json.loads(str(row["arguments_json"])),
                    "argument_hash": str(row["argument_hash"]),
                    "risk": str(row["risk"]),
                    "status": str(row["status"]),
                    "created_at": str(row["created_at"]),
                    "expires_at": row["expires_at"],
                    "result": json.loads(str(row["result_json"])) if row["result_json"] is not None else None,
                }
                for row in tool_rows
            ],
            "approvals": [dict(row) for row in approval_rows],
            "events": [
                {
                    "id": event.id,
                    "sequence": event.sequence,
                    "type": event.event_type,
                    "timestamp": event.timestamp.isoformat(),
                    "payload": event.payload,
                }
                for event in events
            ],
        }
