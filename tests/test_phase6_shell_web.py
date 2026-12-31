"""Offline behavior checks for Phase 6 shell and web tools."""

from __future__ import annotations

import ipaddress
import sys
from pathlib import Path
from typing import cast

import httpx
import pytest

from hydra_system.services.task_service import TaskService
from hydra_system.storage.database import Database
from hydra_system.tools.bus import ToolBus
from hydra_system.tools.protocol import RiskClass, ToolError
from hydra_system.tools.shell import ShellTool
from hydra_system.tools.web import WebTool, validate_public_url


def _public_resolver(_: str) -> set[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    return {ipaddress.ip_address("93.184.216.34")}


def test_shell_tool_preserves_literal_args_and_minimal_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-never-leak")
    script = (
        "import json, os, sys; "
        "print(json.dumps({'args': sys.argv[1:], 'has_secret': 'OPENAI_API_KEY' in os.environ}))"
    )
    tool = ShellTool(tmp_path)
    arg_with_metachar = "hello & echo injected"
    result = tool.run(sys.executable.split("\\")[-1].split("/")[-1], ["-c", script, arg_with_metachar]) if Path(sys.executable).name.lower() in {"python", "python.exe"} else tool.run("python", ["-c", script, arg_with_metachar])
    assert result.returncode == 0
    assert not result.timed_out
    assert arg_with_metachar in result.stdout
    assert '"has_secret": false' in result.stdout
    assert "OPENAI_API_KEY" not in result.environment_keys


def test_shell_tool_rejects_disallowed_executable_and_path_escape(tmp_path: Path) -> None:
    tool = ShellTool(tmp_path)
    with pytest.raises(ToolError, match="allowlist"):
        tool.run("powershell", ["-Command", "echo hi"])
    with pytest.raises(ToolError, match="bare allowlisted"):
        tool.run("C:/Windows/System32/cmd.exe", ["/c", "echo hi"])
    with pytest.raises(ToolError, match="escapes"):
        tool.run("python", ["-c", "print(1)"], cwd="..")


def test_shell_tool_enforces_combined_output_cap_and_timeout(tmp_path: Path) -> None:
    tool = ShellTool(tmp_path)
    noisy = "import sys; sys.stdout.write('A' * 500); sys.stderr.write('B' * 500)"
    result = tool.run("python", ["-c", noisy], output_limit=200)
    assert result.truncated
    assert len(result.stdout) + len(result.stderr) <= 200

    sleeper = "import time; time.sleep(5)"
    timed = tool.run("python", ["-c", sleeper], timeout_seconds=0.3)
    assert timed.timed_out
    assert timed.returncode is None


def test_shell_and_web_require_task_opt_in_and_approval(
    database: Database, tmp_path: Path
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    service = TaskService(database)
    disabled_task = service.create_task("disabled tools", workspace)
    bus = ToolBus(database)

    with pytest.raises(ToolError, match="disabled"):
        bus.request(
            disabled_task.id,
            str(workspace),
            "shell.run",
            {"executable": "python", "arguments": ["-c", "print('ok')"]},
            RiskClass.DESTRUCTIVE,
        )
    with pytest.raises(ToolError, match="disabled"):
        bus.request(
            disabled_task.id,
            str(workspace),
            "web.fetch",
            {"url": "https://example.com/data"},
            RiskClass.NETWORK,
        )
    events = service.list_events(disabled_task.id)
    assert sum(1 for event in events if event.event_type == "tool_request.denied") == 2

    enabled_task = service.create_task("enabled shell", workspace, allow_shell=True)
    request = bus.request(
        enabled_task.id,
        str(workspace),
        "shell.run",
        {"executable": "python", "arguments": ["-c", "print('approved')"]},
        RiskClass.DESTRUCTIVE,
    )
    with pytest.raises(ToolError, match="approval"):
        bus.execute(request.id, str(workspace))

    bus.approve(request.id)
    outcome = bus.execute(request.id, str(workspace))
    assert outcome.ok
    data = cast(dict[str, object], outcome.data)
    assert "approved" in str(data["stdout"])
    with pytest.raises(ToolError, match="consumed"):
        bus.execute(request.id, str(workspace))


def test_web_tool_validates_destinations_redirects_and_streaming_cap() -> None:
    for blocked in (
        "http://127.0.0.1/secret",
        "http://10.0.0.5/internal",
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]/local",
        "http://[::ffff:127.0.0.1]/mapped",
        "https://user:pass@example.com/private",
        "file:///etc/passwd",
    ):
        with pytest.raises(ToolError):
            validate_public_url(blocked)

    def redirect_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "https://other.example/target"})

    redirect_client = httpx.Client(transport=httpx.MockTransport(redirect_handler))
    redirect_tool = WebTool(client=redirect_client, resolver=_public_resolver)
    with pytest.raises(ToolError, match="Redirect"):
        redirect_tool.fetch("https://example.com/start")

    def large_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/plain"}, content=b"x" * 1000)

    large_client = httpx.Client(transport=httpx.MockTransport(large_handler))
    large_tool = WebTool(max_bytes=120, client=large_client, resolver=_public_resolver)
    result = large_tool.fetch("https://example.com/large")
    assert result["untrusted"] is True
    assert result["truncated"] is True
    assert result["bytes_read"] == 120
    assert len(str(result["body"])) == 120

    with pytest.raises(ToolError, match="GET and HEAD"):
        large_tool.fetch("https://example.com/upload", method="POST")


def test_web_fetch_through_tool_bus_revoked_after_approval(
    database: Database, tmp_path: Path
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    service = TaskService(database)
    task = service.create_task("web fetch", workspace, allow_network=True)
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, headers={"content-type": "text/plain"}, content=b"hello")
        )
    )
    bus = ToolBus(database, web_tool=WebTool(client=client, resolver=_public_resolver))
    request = bus.request(
        task.id,
        str(workspace),
        "web.fetch",
        {"url": "https://example.com/hello", "method": "GET"},
        RiskClass.NETWORK,
    )
    bus.approve(request.id)
    service.set_tool_permissions(task.id, allow_network=False)
    with pytest.raises(ToolError, match="disabled"):
        bus.execute(request.id, str(workspace))
