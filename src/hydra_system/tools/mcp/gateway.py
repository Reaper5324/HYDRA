"""MCP policy gateway; server identity and tool allowlists are operator-owned."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from urllib.parse import urlparse

from hydra_system.config import McpServerConfig
from hydra_system.tools.mcp.protocol import McpCallResult, McpSession, McpTool
from hydra_system.tools.protocol import ToolError
from hydra_system.tools.web import validate_public_url

_PROVIDER_SECRET_ENV_NAMES: frozenset[str] = frozenset(
    {"OPENAI_API_KEY", "GROQ_API_KEY", "HYDRA_API_KEY", "ANTHROPIC_API_KEY"}
)
_LOOPBACK_HOSTS: frozenset[str] = frozenset({"localhost", "127.0.0.1", "::1"})


def build_mcp_stdio_env(config: McpServerConfig) -> dict[str, str]:
    """Build a minimal environment for stdio MCP servers without leaking provider keys."""
    allowed: dict[str, str] = {}
    for key in ("PATH", "SystemRoot", "WINDIR", "TEMP", "TMP"):
        value = os.environ.get(key)
        if value is not None:
            allowed[key] = value
    for key in config.environment_allowlist:
        if key.upper() in _PROVIDER_SECRET_ENV_NAMES:
            continue
        value = os.environ.get(key)
        if value is not None:
            allowed[key] = value
    return allowed


def validate_mcp_endpoint(endpoint: str) -> None:
    """Require HTTPS outside loopback and block private/reserved remote destinations."""
    parsed = urlparse(endpoint)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ToolError("MCP endpoint must be an absolute HTTP or HTTPS URL")
    if parsed.username or parsed.password:
        raise ToolError("MCP endpoint must not contain credentials")
    if parsed.hostname.lower() in _LOOPBACK_HOSTS:
        return
    if parsed.scheme != "https":
        raise ToolError("Streamable HTTP MCP endpoints require HTTPS outside loopback")
    validate_public_url(endpoint)


def _validate_arguments_against_schema(
    arguments: dict[str, object], schema: dict[str, object]
) -> None:
    required = schema.get("required")
    if isinstance(required, list):
        for key in required:
            if isinstance(key, str) and key not in arguments:
                raise ToolError(f"Missing required MCP argument: {key}")
    properties = schema.get("properties")
    if isinstance(properties, dict):
        for key, value in arguments.items():
            prop = properties.get(key)
            if not isinstance(prop, dict):
                continue
            expected_type = prop.get("type")
            if expected_type == "string" and not isinstance(value, str):
                raise ToolError(f"MCP argument '{key}' must be a string")
            if expected_type == "integer" and (isinstance(value, bool) or not isinstance(value, int)):
                raise ToolError(f"MCP argument '{key}' must be an integer")
            if expected_type == "number" and (
                isinstance(value, bool) or not isinstance(value, (int, float))
            ):
                raise ToolError(f"MCP argument '{key}' must be a number")
            if expected_type == "boolean" and not isinstance(value, bool):
                raise ToolError(f"MCP argument '{key}' must be a boolean")
            if expected_type == "object" and not isinstance(value, dict):
                raise ToolError(f"MCP argument '{key}' must be an object")
            if expected_type == "array" and not isinstance(value, list):
                raise ToolError(f"MCP argument '{key}' must be an array")


def _bound_result_content(content: object, max_bytes: int) -> tuple[object, bool]:
    encoded = json.dumps(content, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    if len(encoded) <= max_bytes:
        return content, False
    truncated_text = encoded[:max_bytes].decode("utf-8", errors="ignore")
    return {"truncated_preview": truncated_text, "original_bytes": len(encoded)}, True


class McpGateway:
    def __init__(
        self,
        servers: dict[str, McpServerConfig],
        sessions: dict[str, McpSession] | None = None,
        *,
        session_factory: Callable[[str, McpServerConfig], McpSession] | None = None,
        max_result_bytes: int = 200_000,
        call_timeout_seconds: float = 30.0,
    ) -> None:
        if max_result_bytes < 1:
            raise ValueError("max_result_bytes must be positive")
        if call_timeout_seconds <= 0:
            raise ValueError("call_timeout_seconds must be positive")
        self._servers = dict(servers)
        self._sessions: dict[str, McpSession] = dict(sessions or {})
        self._session_factory = session_factory
        self._discovered: dict[str, dict[str, McpTool]] = {}
        self.max_result_bytes = max_result_bytes
        self.call_timeout_seconds = call_timeout_seconds

    def is_configured(self, server_name: str) -> bool:
        return server_name in self._servers

    def is_connected(self, server_name: str) -> bool:
        return server_name in self._sessions

    def connect(self, server_name: str) -> list[McpTool]:
        configuration = self._servers.get(server_name)
        if configuration is None:
            raise ToolError("MCP server is not configured")
        if configuration.transport == "streamable_http" and configuration.endpoint:
            validate_mcp_endpoint(configuration.endpoint)
        if server_name not in self._sessions:
            if self._session_factory is None:
                raise ToolError("MCP server is not configured or connected")
            self._sessions[server_name] = self._session_factory(server_name, configuration)
        return self.discover(server_name)

    def discover(self, server_name: str) -> list[McpTool]:
        session = self._session(server_name)
        allowed = set(self._servers[server_name].tool_allowlist)
        try:
            tools = [tool for tool in session.discover() if tool.name in allowed]
        except Exception as error:
            raise ToolError(f"MCP discovery failed: {type(error).__name__}") from error
        self._discovered[server_name] = {tool.name: tool for tool in tools}
        return tools

    def call(
        self,
        server_name: str,
        tool_name: str,
        arguments: dict[str, object],
        *,
        timeout_seconds: float | None = None,
    ) -> McpCallResult:
        configuration = self._servers.get(server_name)
        if configuration is None:
            raise ToolError("MCP server is not configured")
        if tool_name not in configuration.tool_allowlist:
            raise ToolError("MCP tool is outside the configured allowlist")
        if not isinstance(arguments, dict):
            raise ToolError("MCP arguments must be an object")

        known_tools = self._discovered.get(server_name)
        if known_tools is not None:
            tool_meta = known_tools.get(tool_name)
            if tool_meta is not None:
                _validate_arguments_against_schema(arguments, tool_meta.input_schema)

        session = self._session(server_name)
        effective_timeout = (
            self.call_timeout_seconds if timeout_seconds is None else timeout_seconds
        )
        if not 0.1 <= effective_timeout <= 300.0:
            raise ToolError("MCP timeout must be between 0.1 and 300 seconds")

        # The session is supplied by the operator-owned registry, never by model input.
        result = session.call(tool_name, dict(arguments), timeout_seconds=effective_timeout)
        if not result.ok:
            return result
        bounded_content, truncated = _bound_result_content(result.content, self.max_result_bytes)
        wrapped: dict[str, object] = {
            "untrusted": True,
            "server": server_name,
            "tool": tool_name,
            "content": bounded_content,
            "truncated": truncated or result.truncated,
        }
        return McpCallResult(
            ok=True,
            content=wrapped,
            error=None,
            timed_out=False,
            truncated=truncated or result.truncated,
        )

    def disconnect(self, server_name: str) -> None:
        session = self._sessions.pop(server_name, None)
        self._discovered.pop(server_name, None)
        if session is not None:
            session.close()

    def close(self) -> None:
        errors: list[Exception] = []
        for server_name in list(self._sessions):
            session = self._sessions.pop(server_name)
            self._discovered.pop(server_name, None)
            try:
                session.close()
            except (OSError, RuntimeError, ToolError) as error:
                errors.append(error)
        if errors:
            raise ToolError(f"One or more MCP sessions failed to close: {type(errors[0]).__name__}")

    def _session(self, server_name: str) -> McpSession:
        if server_name not in self._servers or server_name not in self._sessions:
            raise ToolError("MCP server is not configured or connected")
        return self._sessions[server_name]
