"""The sole invocation point for workspace tools and approvals."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from hydra_system.storage.database import Database
from hydra_system.storage.encoding import encode_json
from hydra_system.storage.event_repository import EventRepository
from hydra_system.storage.tool_repository import ApprovalRepository, ToolRequestRepository
from hydra_system.tools.protocol import (
    RiskClass,
    ToolError,
    ToolRequest,
    ToolRequestStatus,
    ToolResult,
)
from hydra_system.tools.shell import ShellTool
from hydra_system.tools.web import WebTool
from hydra_system.tools.workspace import WorkspaceTools, _sha256


class ToolBus:
    def __init__(
        self,
        database: Database | None = None,
        *,
        id_factory: Callable[[], str] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.database = database or Database()
        self.database.ensure_schema()
        self._ids = id_factory or (lambda: str(uuid4()))
        self._clock = clock or (lambda: datetime.now(UTC))
        self._requests = ToolRequestRepository()
        self._approvals = ApprovalRepository()
        self._events = EventRepository()

    def request(
        self,
        task_id: str,
        workspace_root: str,
        tool_name: str,
        arguments: dict[str, object],
        risk: RiskClass,
        *,
        turn_id: str | None = None,
        expires_at: datetime | None = None,
    ) -> ToolRequest:
        del workspace_root
        if tool_name not in {
            "workspace.list",
            "workspace.stat",
            "workspace.read",
            "workspace.stage_write",
            "shell.run",
            "web.fetch",
        }:
            raise ToolError(f"Unsupported tool: {tool_name}")
        canonical = encode_json(arguments)
        now = self._clock()
        request = ToolRequest(
            id=self._ids(),
            task_id=task_id,
            turn_id=turn_id,
            tool_name=tool_name,
            arguments=arguments,
            argument_hash=hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
            risk=risk,
            status=ToolRequestStatus.PENDING,
            created_at=now,
            expires_at=expires_at or (now + timedelta(minutes=30)),
        )
        with self.database.transaction() as connection:
            self._requests.create(connection, request, now)
            self._events.append(
                connection,
                task_id=task_id,
                event_type="tool_request.created",
                payload={
                    "tool_request_id": request.id,
                    "turn_id": turn_id,
                    "tool_name": tool_name,
                    "risk": risk.value,
                    "argument_hash": request.argument_hash,
                },
                timestamp=now,
            )
        return request

    def execute(self, request_id: str, workspace_root: str) -> ToolResult:
        with self.database.connection() as connection:
            request = self._requests.get(connection, request_id)
        if request is None:
            raise ToolError("Tool request not found")
        if request.expires_at is not None and self._clock() >= request.expires_at:
            self._fail(request, "approval_expired")
            raise ToolError("Tool request approval expired")

        if request.status is ToolRequestStatus.REJECTED:
            raise ToolError("Tool request was rejected")
        if request.status in {ToolRequestStatus.COMPLETED, ToolRequestStatus.FAILED}:
            raise ToolError("Tool request has already been consumed")

        secret_inclusion = request.arguments.get("_include_secret") is True
        write_request = request.tool_name in {"workspace.stage_write", "workspace.apply_write"}
        approval_required = write_request or secret_inclusion or request.tool_name in {"shell.run", "web.fetch"}
        approved_hash: str | None = None
        if approval_required:
            if request.status is not ToolRequestStatus.APPROVED:
                if request.tool_name == "workspace.stage_write":
                    pass
                else:
                    raise ToolError("Tool request requires operator approval")
            with self.database.connection() as connection:
                approval = self._approvals.get_for_request(connection, request.id)
            if approval is not None:
                approved_decision, approved_hash = approval
                if approved_decision != "approved" or approved_hash != request.argument_hash:
                    self._fail(request, "approval_mismatch")
                    raise ToolError("Approval is not bound to this exact tool request")
                if request.status is not ToolRequestStatus.APPROVED:
                    raise ToolError("Tool request was not approved")

        tools = WorkspaceTools(Path(workspace_root))
        data: object
        try:
            if request.tool_name == "workspace.list":
                data = tools.list(str(request.arguments.get("path", ".")))
            elif request.tool_name == "workspace.stat":
                data = tools.stat(_required(request.arguments, "path"))
            elif request.tool_name == "workspace.read":
                data = tools.read(
                    _required(request.arguments, "path"),
                    allow_secret=secret_inclusion,
                )
            elif request.tool_name in {"workspace.stage_write", "workspace.apply_write"}:
                path = _required(request.arguments, "path")
                replacement = _required(request.arguments, "replacement")
                expected_value = request.arguments.get("expected_sha256")
                expected = expected_value if isinstance(expected_value, str) else None
                if request.status is ToolRequestStatus.PENDING:
                    data = tools.stage_write(path, replacement, expected)
                else:
                    data = self._apply_with_reconciliation(tools, path, replacement, expected)
            elif request.tool_name == "shell.run":
                executable = _required(request.arguments, "executable")
                raw_args = request.arguments.get("arguments", [])
                if not isinstance(raw_args, list) or not all(isinstance(item, str) for item in raw_args):
                    raise ToolError("shell.run arguments must be a string array")
                result = ShellTool(Path(workspace_root)).run(
                    executable, raw_args, cwd=str(request.arguments.get("cwd", ".")),
                    timeout_seconds=_number(request.arguments.get("timeout_seconds", 30), float),
                    output_limit=int(_number(request.arguments.get("output_limit", 100_000), float)),
                )
                data = result.__dict__ if hasattr(result, "__dict__") else {
                    "executable": result.executable, "arguments": result.arguments,
                    "returncode": result.returncode, "stdout": result.stdout, "stderr": result.stderr,
                    "timed_out": result.timed_out, "truncated": result.truncated,
                }
            elif request.tool_name == "web.fetch":
                data = WebTool().fetch(_required(request.arguments, "url"), method=str(request.arguments.get("method", "GET")))
            else:
                raise ToolError(f"Unsupported tool: {request.tool_name}")
        except ToolError as error:
            if request.status is ToolRequestStatus.APPROVED:
                self._fail(request, str(error))
            else:
                self._event(request.task_id, "tool_request.failed", {
                    "tool_request_id": request.id,
                    "error": str(error),
                })
            return ToolResult(request.id, False, {}, str(error))

        if request.status is ToolRequestStatus.APPROVED or request.tool_name in {
            "workspace.list",
            "workspace.stat",
            "workspace.read",
        }:
            if isinstance(data, dict):
                result_data = data
            else:
                result_data = {"items": data}
            self._complete(request, result_data)
        return ToolResult(request.id, True, data)

    def approve(self, request_id: str, note: str | None = None) -> None:
        now = self._clock()
        with self.database.transaction() as connection:
            request = self._requests.get(connection, request_id)
            if request is None or request.status is not ToolRequestStatus.PENDING:
                raise ToolError("Only a pending tool request can be approved")
            if request.expires_at is not None and now >= request.expires_at:
                raise ToolError("Tool request approval expired")
            self._approvals.decide(
                connection,
                self._ids(),
                request,
                "approved",
                now,
                note,
            )
            self._events.append(
                connection,
                task_id=request.task_id,
                event_type="tool_request.approved",
                payload={
                    "tool_request_id": request.id,
                    "argument_hash": request.argument_hash,
                    "tool_name": request.tool_name,
                },
                timestamp=now,
            )

    def reject(self, request_id: str, note: str | None = None) -> None:
        now = self._clock()
        with self.database.transaction() as connection:
            request = self._requests.get(connection, request_id)
            if request is None or request.status is not ToolRequestStatus.PENDING:
                raise ToolError("Only a pending tool request can be rejected")
            self._approvals.decide(
                connection,
                self._ids(),
                request,
                "rejected",
                now,
                note,
            )
            self._events.append(
                connection,
                task_id=request.task_id,
                event_type="tool_request.rejected",
                payload={"tool_request_id": request.id, "tool_name": request.tool_name},
                timestamp=now,
            )

    def pending(self, task_id: str | None = None) -> list[ToolRequest]:
        with self.database.connection() as connection:
            if task_id is None:
                return self._approvals.list_pending(connection)
            return [
                item
                for item in self._requests.list_for_task(connection, task_id)
                if item.status is ToolRequestStatus.PENDING
            ]

    def _apply_with_reconciliation(
        self,
        tools: WorkspaceTools,
        path: str,
        replacement: str,
        expected: str | None,
    ) -> dict[str, object]:
        canonical = tools.canonical_path(path)
        current_hash = _sha256(canonical) if canonical.exists() else None
        replacement_hash = hashlib.sha256(replacement.encode("utf-8")).hexdigest()
        if current_hash == replacement_hash:
            return {
                "path": str(canonical.relative_to(tools.root)),
                "operation": "create" if expected is None else "update",
                "before_sha256": expected,
                "after_sha256": replacement_hash,
                "changed": False,
                "reconciled": True,
            }
        return tools.apply_write(path, replacement, expected)

    def _complete(self, request: ToolRequest, data: dict[str, object]) -> None:
        now = self._clock()
        with self.database.transaction() as connection:
            self._requests.set_status(
                connection,
                request.id,
                ToolRequestStatus.COMPLETED,
                data,
            )
            self._events.append(
                connection,
                task_id=request.task_id,
                event_type="tool_request.completed",
                payload={"tool_request_id": request.id, "tool_name": request.tool_name},
                timestamp=now,
            )

    def _fail(self, request: ToolRequest, error: str) -> None:
        now = self._clock()
        with self.database.transaction() as connection:
            self._requests.set_status(
                connection,
                request.id,
                ToolRequestStatus.FAILED,
                {"error": error},
            )
            self._events.append(
                connection,
                task_id=request.task_id,
                event_type="tool_request.failed",
                payload={"tool_request_id": request.id, "error": error},
                timestamp=now,
            )

    def _event(self, task_id: str, event_type: str, payload: dict[str, object]) -> None:
        now = self._clock()
        with self.database.transaction() as connection:
            self._events.append(
                connection,
                task_id=task_id,
                event_type=event_type,
                payload=payload,
                timestamp=now,
            )


def _required(arguments: dict[str, object], key: str) -> str:
    value = arguments.get(key)
    if not isinstance(value, str) or not value:
        raise ToolError(f"Missing string argument: {key}")
    return value


def _number(value: object, converter: type[float]) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ToolError("Numeric tool argument is invalid")
    return converter(value)
