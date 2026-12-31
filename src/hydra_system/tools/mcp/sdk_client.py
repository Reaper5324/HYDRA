"""Official MCP Python SDK transport adapter isolated behind HYDRA's policy boundary."""

from __future__ import annotations

import asyncio
import queue
import threading
from contextlib import AsyncExitStack
from typing import Any

import httpx2
from mcp import (
    ClientSession,
    ConnectionClosedError,
    MCPError,
    RequestTimeoutError,
    StdioServerParameters,
    types,
)
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from hydra_system.config import McpServerConfig
from hydra_system.credentials import get_mcp_credential
from hydra_system.tools.mcp.gateway import build_mcp_stdio_env, validate_mcp_endpoint
from hydra_system.tools.mcp.protocol import McpCallResult, McpSession, McpTool
from hydra_system.tools.protocol import ToolError


def _normalize_tool(tool: types.Tool) -> McpTool:
    raw_schema = tool.input_schema
    schema: dict[str, object] = dict(raw_schema) if isinstance(raw_schema, dict) else {}
    return McpTool(
        name=tool.name,
        description=tool.description or "",
        input_schema=schema,
    )


def _normalize_call_result(result: object) -> McpCallResult:
    if isinstance(result, types.CallToolResult):
        items: list[object] = []
        for block in result.content:
            if isinstance(block, types.TextContent):
                items.append({"type": "text", "text": block.text})
            elif hasattr(block, "model_dump"):
                items.append(block.model_dump(mode="json"))
            else:
                items.append(str(block))
        payload: object = (
            result.structured_content
            if result.structured_content is not None
            else items
        )
        if result.is_error:
            return McpCallResult(False, payload, "MCP server returned an error result")
        return McpCallResult(True, payload)
    if hasattr(result, "model_dump"):
        return McpCallResult(True, result.model_dump(mode="json"))
    return McpCallResult(True, str(result))


class SdkMcpSession(McpSession):
    """Synchronous wrapper around an async MCP SDK ClientSession."""

    def __init__(
        self,
        server_name: str,
        config: McpServerConfig,
        *,
        connect_timeout_seconds: float = 20.0,
    ) -> None:
        if config.transport == "streamable_http":
            if not config.endpoint:
                raise ToolError("streamable_http MCP server requires an endpoint")
            validate_mcp_endpoint(config.endpoint)
        elif not config.executable:
            raise ToolError("stdio MCP server requires an executable")

        self.server_name = server_name
        self._config = config
        self._connect_timeout = connect_timeout_seconds
        self._requests: queue.Queue[tuple[str, dict[str, object], queue.Queue[tuple[bool, Any]]] | None] = queue.Queue()
        self._ready: queue.Queue[tuple[bool, str | None]] = queue.Queue(maxsize=1)
        self._closed = False
        self._thread = threading.Thread(
            target=self._run_loop,
            name=f"hydra-mcp-{server_name}",
            daemon=True,
        )
        self._thread.start()
        ok, error_message = self._ready.get(timeout=connect_timeout_seconds + 5.0)
        if not ok:
            self._thread.join(timeout=5.0)
            raise ToolError(error_message or "MCP connection failed")

    def discover(self) -> list[McpTool]:
        return self._dispatch("discover", {})  # type: ignore[no-any-return]

    def call(
        self,
        tool_name: str,
        arguments: dict[str, object],
        *,
        timeout_seconds: float = 30.0,
    ) -> McpCallResult:
        try:
            result = self._dispatch(
                "call",
                {
                    "tool_name": tool_name,
                    "arguments": arguments,
                    "timeout_seconds": timeout_seconds,
                },
                wait_timeout=timeout_seconds + 5.0,
            )
            return result  # type: ignore[no-any-return]
        except queue.Empty:
            return McpCallResult(False, {}, "MCP tool call timed out", timed_out=True)
        except TimeoutError:
            return McpCallResult(False, {}, "MCP tool call timed out", timed_out=True)
        except ToolError as error:
            return McpCallResult(False, {}, str(error))

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._requests.put(None)
        self._thread.join(timeout=10.0)

    def _dispatch(
        self,
        action: str,
        payload: dict[str, object],
        *,
        wait_timeout: float = 30.0,
    ) -> Any:
        if self._closed:
            raise ToolError("MCP session is closed")
        reply: queue.Queue[tuple[bool, Any]] = queue.Queue(maxsize=1)
        self._requests.put((action, payload, reply))
        ok, value = reply.get(timeout=wait_timeout)
        if not ok:
            if isinstance(value, Exception):
                raise value
            raise ToolError(str(value))
        return value

    def _run_loop(self) -> None:
        try:
            asyncio.run(self._serve())
        except BaseExceptionGroup as group:
            # Ensure a failed TaskGroup teardown never leaves the caller blocked or noisy.
            if self._ready.empty():
                first = group.exceptions[0] if group.exceptions else group
                self._ready.put((False, f"MCP connect failed: {type(first).__name__}"))

    async def _serve(self) -> None:
        ready_sent = False
        async with AsyncExitStack() as stack:
            try:
                if self._config.transport == "stdio":
                    assert self._config.executable is not None
                    params = StdioServerParameters(
                        command=self._config.executable,
                        args=list(self._config.arguments),
                        env=build_mcp_stdio_env(self._config),
                    )
                    read_stream, write_stream = await stack.enter_async_context(stdio_client(params))
                else:
                    assert self._config.endpoint is not None
                    headers: dict[str, str] = {}
                    if self._config.credential_reference:
                        token = get_mcp_credential(self._config.credential_reference)
                        if token:
                            headers["Authorization"] = f"Bearer {token}"
                    http_client = await stack.enter_async_context(
                        httpx2.AsyncClient(
                            headers=headers or None,
                            timeout=httpx2.Timeout(self._connect_timeout),
                            follow_redirects=False,
                        )
                    )
                    read_stream, write_stream = await stack.enter_async_context(
                        streamable_http_client(self._config.endpoint, http_client=http_client)
                    )
                session = await stack.enter_async_context(ClientSession(read_stream, write_stream))
                await asyncio.wait_for(session.initialize(), timeout=self._connect_timeout)
            except (
                MCPError,
                ConnectionClosedError,
                RequestTimeoutError,
                httpx2.HTTPError,
                OSError,
                RuntimeError,
                TimeoutError,
                ToolError,
                ValueError,
            ) as error:
                if not ready_sent:
                    ready_sent = True
                    self._ready.put((False, f"MCP connect failed: {type(error).__name__}"))
                return

            ready_sent = True
            self._ready.put((True, None))
            loop = asyncio.get_running_loop()
            while True:
                item = await loop.run_in_executor(None, self._requests.get)
                if item is None:
                    break
                action, payload, reply = item
                try:
                    if action == "discover":
                        listed = await asyncio.wait_for(
                            session.list_tools(), timeout=self._connect_timeout
                        )
                        reply.put((True, [_normalize_tool(tool) for tool in listed.tools]))
                    elif action == "call":
                        timeout_val = float(str(payload["timeout_seconds"]))
                        raw_args = payload["arguments"]
                        assert isinstance(raw_args, dict)
                        call_result = await asyncio.wait_for(
                            session.call_tool(
                                str(payload["tool_name"]),
                                arguments=raw_args,
                                read_timeout_seconds=timeout_val,
                            ),
                            timeout=timeout_val,
                        )
                        reply.put((True, _normalize_call_result(call_result)))
                    else:
                        reply.put((False, ToolError(f"Unsupported MCP action: {action}")))
                except (TimeoutError, RequestTimeoutError):
                    reply.put((False, TimeoutError("MCP tool call timed out")))
                except (
                    MCPError,
                    ConnectionClosedError,
                    httpx2.HTTPError,
                    OSError,
                    RuntimeError,
                    ToolError,
                    ValueError,
                ) as error:
                    reply.put((False, ToolError(f"MCP operation failed: {type(error).__name__}")))


def create_sdk_mcp_session(server_name: str, config: McpServerConfig) -> McpSession:
    """Create a real MCP SDK session for an operator-configured server."""
    return SdkMcpSession(server_name, config)
