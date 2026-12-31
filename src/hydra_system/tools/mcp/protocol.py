"""Transport-neutral MCP contracts used by HYDRA's policy boundary."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class McpTool:
    name: str
    description: str
    input_schema: dict[str, object]


@dataclass(frozen=True, slots=True)
class McpCallResult:
    ok: bool
    content: object
    error: str | None = None
    timed_out: bool = False
    truncated: bool = False


class McpSession(Protocol):
    def discover(self) -> list[McpTool]: ...

    def call(
        self,
        tool_name: str,
        arguments: dict[str, object],
        *,
        timeout_seconds: float = 30.0,
    ) -> McpCallResult: ...

    def close(self) -> None: ...
