"""Typed tool and approval contracts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class RiskClass(str, Enum):
    READ = "read"
    WRITE = "write"
    NETWORK = "network"
    DESTRUCTIVE = "destructive"


class ToolRequestStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class ToolRequest:
    id: str
    task_id: str
    turn_id: str | None
    tool_name: str
    arguments: dict[str, object]
    argument_hash: str
    risk: RiskClass
    status: ToolRequestStatus
    created_at: datetime
    expires_at: datetime | None = None
    result_json: dict[str, object] | None = None


@dataclass(frozen=True, slots=True)
class ToolResult:
    tool_request_id: str
    ok: bool
    data: object
    error: str | None = None


class ToolError(Exception):
    """Expected, safe tool boundary failure."""
