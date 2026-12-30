"""Offline MCP policy boundary checks."""

import pytest

from hydra_system.config import McpServerConfig
from hydra_system.tools.mcp.fake import FakeMcpSession
from hydra_system.tools.mcp.gateway import McpGateway
from hydra_system.tools.mcp.protocol import McpTool
from hydra_system.tools.protocol import ToolError


def test_mcp_gateway_enforces_operator_allowlist_and_closes() -> None:
    config = McpServerConfig(
        transport="stdio", executable="trusted-mcp", tool_allowlist=["echo"]
    )
    session = FakeMcpSession(
        [McpTool("echo", "untrusted description", {"type": "object"})],
        lambda name, arguments: {"name": name, "arguments": arguments},
    )
    gateway = McpGateway({"local": config}, {"local": session})
    assert gateway.discover("local")[0].name == "echo"
    assert gateway.call("local", "echo", {"value": "x"}).ok
    with pytest.raises(ToolError, match="allowlist"):
        gateway.call("local", "delete", {})
    gateway.close()
    assert session.closed


def test_mcp_http_endpoint_rejects_non_loopback_plain_http() -> None:
    with pytest.raises(ValueError, match="HTTPS"):
        McpServerConfig(
            transport="streamable_http", endpoint="http://example.com/mcp", tool_allowlist=["echo"]
        )
