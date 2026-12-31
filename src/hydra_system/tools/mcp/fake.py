"""In-process MCP session for offline policy and lifecycle tests."""

from __future__ import annotations

from collections.abc import Callable

from hydra_system.tools.mcp.protocol import McpCallResult, McpTool


class FakeMcpSession:
    def __init__(
        self,
        tools: list[McpTool],
        handler: Callable[[str, dict[str, object]], object],
        *,
        simulate_timeout: bool = False,
    ) -> None:
        self.tools = tools
        self.handler = handler
        self.simulate_timeout = simulate_timeout
        self.closed = False
        self.call_count = 0

    def discover(self) -> list[McpTool]:
        if self.closed:
            raise RuntimeError("session closed")
        return list(self.tools)

    def call(
        self,
        tool_name: str,
        arguments: dict[str, object],
        *,
        timeout_seconds: float = 30.0,
    ) -> McpCallResult:
        del timeout_seconds
        if self.closed:
            return McpCallResult(False, {}, "session closed")
        if self.simulate_timeout:
            return McpCallResult(False, {}, "MCP tool call timed out", timed_out=True)
        self.call_count += 1
        try:
            return McpCallResult(True, self.handler(tool_name, arguments))
        except (TypeError, ValueError, RuntimeError):
            return McpCallResult(False, {}, "MCP tool failed")

    def close(self) -> None:
        self.closed = True
