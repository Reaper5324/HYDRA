"""Task row access; transaction boundaries belong to the task service."""

from __future__ import annotations

import sqlite3
from datetime import datetime

from hydra_system.domain.tasks import Task, TaskStatus
from hydra_system.storage.encoding import format_timestamp, parse_timestamp


class TaskRepository:
    """Read and write task records using a caller-owned SQLite connection."""

    def insert(self, connection: sqlite3.Connection, task: Task) -> None:
        connection.execute(
            """
            INSERT INTO tasks (
                id, objective, workspace_root, status, current_version,
                created_at, updated_at, allow_shell, allow_network, hosted_provider_consent
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                task.id,
                task.objective,
                task.workspace_root,
                task.status.value,
                task.current_version,
                format_timestamp(task.created_at),
                format_timestamp(task.updated_at),
                int(task.allow_shell),
                int(task.allow_network),
                int(task.hosted_provider_consent),
            ),
        )

    def get(self, connection: sqlite3.Connection, task_id: str) -> Task | None:
        row = connection.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return self._to_task(row) if row is not None else None

    def list(
        self,
        connection: sqlite3.Connection,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Task]:
        if not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")
        if offset < 0:
            raise ValueError("offset cannot be negative")
        rows = connection.execute(
            "SELECT * FROM tasks ORDER BY updated_at DESC, id LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
        return [self._to_task(row) for row in rows]

    def update_status(
        self,
        connection: sqlite3.Connection,
        *,
        task_id: str,
        expected_status: TaskStatus,
        new_status: TaskStatus,
        updated_at: datetime,
    ) -> bool:
        cursor = connection.execute(
            """
            UPDATE tasks SET status = ?, updated_at = ?
            WHERE id = ? AND status = ?
            """,
            (
                new_status.value,
                format_timestamp(updated_at),
                task_id,
                expected_status.value,
            ),
        )
        return cursor.rowcount == 1

    def advance_version(
        self,
        connection: sqlite3.Connection,
        *,
        task_id: str,
        expected_version: int,
        new_version: int,
        updated_at: datetime,
    ) -> bool:
        cursor = connection.execute(
            """
            UPDATE tasks SET current_version = ?, updated_at = ?
            WHERE id = ? AND status = ? AND current_version = ?
            """,
            (
                new_version,
                format_timestamp(updated_at),
                task_id,
                TaskStatus.RUNNING.value,
                expected_version,
            ),
        )
        return cursor.rowcount == 1

    def set_tool_permissions(
        self,
        connection: sqlite3.Connection,
        *,
        task_id: str,
        allow_shell: bool,
        allow_network: bool,
        updated_at: datetime,
    ) -> bool:
        cursor = connection.execute(
            """
            UPDATE tasks SET allow_shell = ?, allow_network = ?, updated_at = ?
            WHERE id = ?
            """,
            (int(allow_shell), int(allow_network), format_timestamp(updated_at), task_id),
        )
        return cursor.rowcount == 1

    def set_hosted_consent(
        self,
        connection: sqlite3.Connection,
        *,
        task_id: str,
        granted: bool,
        updated_at: datetime,
    ) -> bool:
        cursor = connection.execute(
            """
            UPDATE tasks SET hosted_provider_consent = ?, updated_at = ?
            WHERE id = ?
            """,
            (int(granted), format_timestamp(updated_at), task_id),
        )
        return cursor.rowcount == 1

    def delete(self, connection: sqlite3.Connection, task_id: str) -> bool:
        cursor = connection.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        return cursor.rowcount == 1

    @staticmethod
    def _to_task(row: sqlite3.Row) -> Task:
        keys = row.keys()
        return Task(
            id=str(row["id"]),
            objective=str(row["objective"]),
            workspace_root=str(row["workspace_root"]),
            status=TaskStatus(str(row["status"])),
            current_version=int(row["current_version"]),
            created_at=parse_timestamp(str(row["created_at"])),
            updated_at=parse_timestamp(str(row["updated_at"])),
            allow_shell=bool(row["allow_shell"]) if "allow_shell" in keys else False,
            allow_network=bool(row["allow_network"]) if "allow_network" in keys else False,
            hosted_provider_consent=(
                bool(row["hosted_provider_consent"])
                if "hosted_provider_consent" in keys
                else False
            ),
        )
