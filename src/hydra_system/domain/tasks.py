"""Immutable task, state-version, and audit-event values."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class TaskStatus(str, Enum):
    CREATED = "created"
    RUNNING = "running"
    AWAITING_APPROVAL = "awaiting_approval"
    NEEDS_OPERATOR_REVIEW = "needs_operator_review"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def is_terminal(self) -> bool:
        return self in {self.COMPLETED, self.CANCELLED}


ALLOWED_TASK_TRANSITIONS: dict[TaskStatus, frozenset[TaskStatus]] = {
    TaskStatus.CREATED: frozenset({TaskStatus.RUNNING, TaskStatus.CANCELLED, TaskStatus.FAILED}),
    TaskStatus.RUNNING: frozenset(
        {
            TaskStatus.AWAITING_APPROVAL,
            TaskStatus.NEEDS_OPERATOR_REVIEW,
            TaskStatus.COMPLETED,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
        }
    ),
    TaskStatus.AWAITING_APPROVAL: frozenset(
        {
            TaskStatus.RUNNING,
            TaskStatus.NEEDS_OPERATOR_REVIEW,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
        }
    ),
    TaskStatus.NEEDS_OPERATOR_REVIEW: frozenset(
        {TaskStatus.RUNNING, TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}
    ),
    TaskStatus.COMPLETED: frozenset(),
    TaskStatus.FAILED: frozenset({TaskStatus.RUNNING, TaskStatus.CANCELLED}),
    TaskStatus.CANCELLED: frozenset(),
}


@dataclass(frozen=True, slots=True)
class Task:
    id: str
    objective: str
    workspace_root: str
    status: TaskStatus
    current_version: int
    created_at: datetime
    updated_at: datetime
    allow_shell: bool = False
    allow_network: bool = False
    hosted_provider_consent: bool = False


@dataclass(frozen=True, slots=True)
class StateVersion:
    task_id: str
    version: int
    parent_version: int | None
    summary: str
    state: dict[str, object]
    created_at: datetime


@dataclass(frozen=True, slots=True)
class AuditEvent:
    id: str
    task_id: str
    sequence: int
    event_type: str
    timestamp: datetime
    payload: dict[str, object]
