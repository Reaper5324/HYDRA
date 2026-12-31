"""Offline Phase 7 MCP policy, lifecycle, and ToolBus integration tests."""

from __future__ import annotations

import ipaddress
from pathlib import Path
from typing import cast

import pytest

from hydra_system.config import McpServerConfig
from hydra_system.services.task_service import TaskService
from hydra_system.storage.database import Database
from hydra_system.tools.bus import ToolBus
from hydra_system.tools.mcp.fake import FakeMcpSession
from hydra_system.tools.mcp.gateway import McpGateway, build_mcp_stdio_env, validate_mcp_endpoint
from hydra_system.tools.mcp.protocol import McpTool
from hydra_system.tools.protocol import RiskClass, ToolError


def test_mcp_config_requires_transport_specific_fields() -> None:
    with pytest.raises(ValueError, match="executable"):
        McpServerConfig(transport="stdio", tool_allowlist=["echo"])
    with pytest.raises(ValueError, match="endpoint"):
        McpServerConfig(transport="streamable_http", tool_allowlist=["echo"])
    with pytest.raises(ValueError, match="must not specify"):
        McpServerConfig(
            transport="stdio",
            executable="server",
            endpoint="https://example.com/mcp",
            tool_allowlist=["echo"],
        )


def test_mcp_stdio_env_excludes_provider_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    monkeypatch.setenv("GROQ_API_KEY", "gsk-secret")
    monkeypatch.setenv("SAFE_CUSTOM_VAR", "ok")
    cfg = McpServerConfig(
        transport="stdio",
        executable="trusted-mcp",
        environment_allowlist=["OPENAI_API_KEY", "GROQ_API_KEY", "SAFE_CUSTOM_VAR"],
        tool_allowlist=["echo"],
    )
    env = build_mcp_stdio_env(cfg)
    assert "OPENAI_API_KEY" not in env
    assert "GROQ_API_KEY" not in env
    assert env["SAFE_CUSTOM_VAR"] == "ok"


def test_mcp_endpoint_allows_loopback_http_and_rejects_remote_http() -> None:
    validate_mcp_endpoint("http://127.0.0.1:8080/mcp")
    validate_mcp_endpoint("http://localhost:9000/mcp")
    with pytest.raises(ToolError, match="HTTPS"):
        validate_mcp_endpoint("http://example.com/mcp")
    with pytest.raises(ToolError, match="credentials"):
        validate_mcp_endpoint("https://user:pass@example.com/mcp")
    assert ipaddress.ip_address("127.0.0.1").is_loopback


def test_mcp_gateway_schema_validation_truncation_timeout_and_close() -> None:
    cfg = McpServerConfig(transport="stdio", executable="trusted-mcp", tool_allowlist=["echo", "boom"])
    session = FakeMcpSession(
        [
            McpTool(
                "echo",
                "untrusted description",
                {"type": "object", "required": ["text"], "properties": {"text": {"type": "string"}}},
            ),
            McpTool("boom", "raises", {"type": "object"}),
        ],
        lambda name, args: {"echoed": args["text"]} if name == "echo" else (_ for _ in ()).throw(RuntimeError("boom")),
    )
    gateway = McpGateway({"local": cfg}, {"local": session}, max_result_bytes=40)
    discovered = gateway.discover("local")
    assert [tool.name for tool in discovered] == ["echo", "boom"]

    with pytest.raises(ToolError, match="Missing required"):
        gateway.call("local", "echo", {})
    with pytest.raises(ToolError, match="must be a string"):
        gateway.call("local", "echo", {"text": 123})

    result = gateway.call("local", "echo", {"text": "x" * 100})
    assert result.ok
    assert result.truncated
    content = cast(dict[str, object], result.content)
    assert content["untrusted"] is True
    assert content["server"] == "local"

    failed = gateway.call("local", "boom", {})
    assert not failed.ok

    with pytest.raises(ToolError, match="allowlist"):
        gateway.call("local", "delete_all", {})

    timeout_session = FakeMcpSession(
        [McpTool("echo", "desc", {"type": "object"})],
        lambda _n, _a: {},
        simulate_timeout=True,
    )
    timeout_gw = McpGateway({"slow": cfg}, {"slow": timeout_session})
    timed_out = timeout_gw.call("slow", "echo", {})
    assert not timed_out.ok
    assert timed_out.timed_out

    gateway.close()
    assert session.closed
    # After close, session is removed so calling raises not connected.
    with pytest.raises(ToolError, match="not configured or connected"):
        gateway.call("local", "echo", {"text": "after-close"})


def test_mcp_connect_and_call_require_approvals_through_tool_bus(
    database: Database, tmp_path: Path
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    service = TaskService(database)
    task = service.create_task("use mcp safely", workspace)

    cfg = McpServerConfig(transport="stdio", executable="trusted-mcp", tool_allowlist=["echo"])
    session = FakeMcpSession(
        [McpTool("echo", "desc", {"type": "object"})],
        lambda _name, args: {"reply": args.get("msg")},
    )
    gateway = McpGateway({"local": cfg}, session_factory=lambda _name, _cfg: session)
    bus = ToolBus(database, mcp_gateway=gateway)

    with pytest.raises(ToolError, match="not configured"):
        bus.request(task.id, str(workspace), "mcp.connect", {"server": "unknown"}, RiskClass.NETWORK)

    connect_req = bus.request(
        task.id, str(workspace), "mcp.connect", {"server": "local"}, RiskClass.NETWORK
    )
    with pytest.raises(ToolError, match="approval"):
        bus.execute(connect_req.id, str(workspace))
    bus.approve(connect_req.id)
    connected = bus.execute(connect_req.id, str(workspace))
    assert connected.ok

    call_req = bus.request(
        task.id,
        str(workspace),
        "mcp.call",
        {"server": "local", "tool": "echo", "arguments": {"msg": "hi"}},
        RiskClass.NETWORK,
    )
    with pytest.raises(ToolError, match="approval"):
        bus.execute(call_req.id, str(workspace))
    bus.approve(call_req.id)
    called = bus.execute(call_req.id, str(workspace))
    assert called.ok
    wrapped = cast(dict[str, object], called.data)
    assert wrapped["untrusted"] is True
    assert cast(dict[str, object], wrapped["content"])["reply"] == "hi"
    with pytest.raises(ToolError, match="consumed"):
        bus.execute(call_req.id, str(workspace))

    events = {event.event_type for event in service.list_events(task.id)}
    assert "mcp.connected" in events
    assert "tool_request.denied" in events
    assert "tool_request.completed" in events
    gateway.close()
    assert session.closed


def test_sdk_mcp_session_validates_endpoint_and_handles_bad_executable() -> None:
    from hydra_system.tools.mcp.sdk_client import SdkMcpSession

    bad_http = McpServerConfig(
        transport="streamable_http",
        endpoint="http://127.0.0.1:9/mcp",
        tool_allowlist=["echo"],
    )
    # Loopback HTTP passes URL validation, then fails cleanly on connect without crashing.
    with pytest.raises(ToolError, match="MCP connect failed"):
        SdkMcpSession("local-http", bad_http, connect_timeout_seconds=1.0)

    bad_stdio = McpServerConfig(
        transport="stdio",
        executable="hydra-nonexistent-mcp-server-binary",
        tool_allowlist=["echo"],
    )
    with pytest.raises(ToolError, match="MCP connect failed"):
        SdkMcpSession("missing-stdio", bad_stdio, connect_timeout_seconds=2.0)
