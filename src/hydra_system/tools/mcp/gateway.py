"""MCP policy gateway; server identity and tool allowlists are operator-owned."""

from __future__ import annotations

from hydra_system.config import McpServerConfig
from hydra_system.tools.mcp.protocol import McpCallResult, McpSession, McpTool
from hydra_system.tools.protocol import ToolError


class McpGateway:
    def __init__(self, servers: dict[str, McpServerConfig], sessions: dict[str, McpSession]) -> None:
        self._servers = servers
        self._sessions = sessions

    def discover(self, server_name: str) -> list[McpTool]:
        session = self._session(server_name)
        allowed = set(self._servers[server_name].tool_allowlist)
        return [tool for tool in session.discover() if tool.name in allowed]

    def call(self, server_name: str, tool_name: str, arguments: dict[str, object]) -> McpCallResult:
        configuration = self._servers.get(server_name)
        if configuration is None:
            raise ToolError("MCP server is not configured")
        if tool_name not in configuration.tool_allowlist:
            raise ToolError("MCP tool is outside the configured allowlist")
        if not isinstance(arguments, dict):
            raise ToolError("MCP arguments must be an object")
        # The session is supplied by the operator-owned registry, never by model input.
        return self._session(server_name).call(tool_name, dict(arguments))

    def close(self) -> None:
        for session in self._sessions.values():
            session.close()

    def _session(self, server_name: str) -> McpSession:
        if server_name not in self._servers or server_name not in self._sessions:
            raise ToolError("MCP server is not configured or connected")
        return self._sessions[server_name]
