"""In-process MCP session for offline policy and lifecycle tests."""

from __future__ import annotations

from collections.abc import Callable

from hydra_system.tools.mcp.protocol import McpCallResult, McpTool


class FakeMcpSession:
    def __init__(self, tools: list[McpTool], handler: Callable[[str, dict[str, object]], object]) -> None:
        self.tools = tools
        self.handler = handler
        self.closed = False

    def discover(self) -> list[McpTool]:
        if self.closed:
            raise RuntimeError("session closed")
        return list(self.tools)

    def call(self, tool_name: str, arguments: dict[str, object]) -> McpCallResult:
        if self.closed:
            return McpCallResult(False, {}, "session closed")
        try:
            return McpCallResult(True, self.handler(tool_name, arguments))
        except (TypeError, ValueError, RuntimeError):
            return McpCallResult(False, {}, "MCP tool failed")

    def close(self) -> None:
        self.closed = True
