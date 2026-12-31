"""Offline contract checks for Phase 4 provider adapters, errors, consent, and routing."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from hydra_system.domain.agents import (
    AgentRole,
    GenerationRequest,
    GenerationResult,
    ProviderCapabilities,
    ReviewDecision,
)
from hydra_system.domain.tasks import TaskStatus
from hydra_system.orchestration.runner import AgentRunner
from hydra_system.providers.groq import GroqProvider
from hydra_system.providers.http import HttpTransport, ProviderHttpError
from hydra_system.providers.ollama import OllamaProvider, is_loopback_ollama_url
from hydra_system.providers.openai import OpenAIProvider
from hydra_system.providers.protocol import ProviderGenerationError
from hydra_system.providers.registry import is_hosted_provider
from hydra_system.services.task_service import TaskService
from hydra_system.storage.database import Database
from hydra_system.tools.bus import ToolBus
from hydra_system.tools.protocol import RiskClass


def _request(
    *, role: AgentRole = AgentRole.REVIEWER, provider: str = "ollama", model: str = "llama3"
) -> GenerationRequest:
    return GenerationRequest(
        task_id="task-1",
        round=1,
        role=role,
        objective="objective",
        workspace_root="C:/workspace",
        state_version=1,
        snapshot_json="{}",
        system_prompt="review",
        provider_name=provider,
        model_name=model,
    )


def test_ollama_adapter_parses_chat_completion_and_review_marker() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/chat/completions"
        assert request.headers.get("authorization") is None
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "Looks good\nHYDRA_REVIEW: accept"}}],
                "usage": {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5},
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = OllamaProvider(
        model_name="llama3",
        base_url="http://localhost:11434",
        transport=HttpTransport(client=client),
    )
    result = provider.generate(_request())
    assert result.review_decision is ReviewDecision.ACCEPT
    assert result.usage is not None and result.usage.total_tokens == 5


def test_ollama_rejects_non_loopback_without_explicit_opt_in() -> None:
    assert is_loopback_ollama_url("http://localhost:11434")
    assert is_loopback_ollama_url("http://127.0.0.1:11434")
    assert not is_loopback_ollama_url("https://remote-ollama.example.com")
    with pytest.raises(ValueError, match="not loopback"):
        OllamaProvider(model_name="llama3", base_url="https://remote-ollama.example.com")
    allowed = OllamaProvider(
        model_name="llama3",
        base_url="https://remote-ollama.example.com",
        allow_non_loopback=True,
    )
    assert allowed.provider_name == "ollama"


def test_groq_and_openai_send_auth_and_map_typed_errors() -> None:
    def make_client(status: int, json_body: object | None = None, text: str | None = None) -> httpx.Client:
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.headers.get("authorization") == "Bearer test-key"
            if text is not None:
                return httpx.Response(status, text=text)
            return httpx.Response(status, json=json_body)

        return httpx.Client(transport=httpx.MockTransport(handler))

    groq = GroqProvider(
        model_name="llama-3.3-70b",
        base_url="https://api.groq.com/openai/v1",
        api_key="test-key",
        transport=HttpTransport(client=make_client(401, {"error": {"message": "bad key"}}), sleep_fn=lambda _: None),
    )
    with pytest.raises(ProviderGenerationError) as auth_err:
        groq.generate(_request(provider="groq", model="llama-3.3-70b"))
    assert auth_err.value.code == "authentication_failure"

    openai_rate = OpenAIProvider(
        model_name="gpt-test",
        base_url="https://api.openai.com/v1",
        api_key="test-key",
        transport=HttpTransport(client=make_client(429, {"error": {"message": "slow down"}}), sleep_fn=lambda _: None),
    )
    with pytest.raises(ProviderGenerationError) as rate_err:
        openai_rate.generate(_request(provider="openai", model="gpt-test"))
    assert rate_err.value.code == "rate_limited"

    openai_404 = OpenAIProvider(
        model_name="missing-model",
        base_url="https://api.openai.com/v1",
        api_key="test-key",
        transport=HttpTransport(client=make_client(404, {"error": {"code": "model_not_found"}})),
    )
    with pytest.raises(ProviderGenerationError) as model_err:
        openai_404.generate(_request(provider="openai", model="missing-model"))
    assert model_err.value.code == "unavailable_model"

    openai_ctx = OpenAIProvider(
        model_name="gpt-test",
        base_url="https://api.openai.com/v1",
        api_key="test-key",
        transport=HttpTransport(client=make_client(400, {"error": {"code": "context_length_exceeded"}})),
    )
    with pytest.raises(ProviderGenerationError) as ctx_err:
        openai_ctx.generate(_request(provider="openai", model="gpt-test"))
    assert ctx_err.value.code == "context_limit"

    openai_bad_json = OpenAIProvider(
        model_name="gpt-test",
        base_url="https://api.openai.com/v1",
        api_key="test-key",
        transport=HttpTransport(client=make_client(200, text="not-json")),
    )
    with pytest.raises(ProviderGenerationError) as json_err:
        openai_bad_json.generate(_request(provider="openai", model="gpt-test"))
    assert json_err.value.code == "invalid_response"

    def timeout_handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    openai_timeout = OpenAIProvider(
        model_name="gpt-test",
        base_url="https://api.openai.com/v1",
        api_key="test-key",
        transport=HttpTransport(
            client=httpx.Client(transport=httpx.MockTransport(timeout_handler)),
            sleep_fn=lambda _: None,
        ),
    )
    with pytest.raises(ProviderGenerationError) as timeout_err:
        openai_timeout.generate(_request(provider="openai", model="gpt-test"))
    assert timeout_err.value.code == "timeout"


def test_tool_calls_rejected_when_capability_disabled() -> None:
    payload = {
        "choices": [
            {
                "message": {
                    "content": "",
                    "tool_calls": [
                        {"function": {"name": "workspace.list", "arguments": '{"path": "."}'}}
                    ],
                }
            }
        ]
    }
    client = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload)))
    provider = OpenAIProvider(
        model_name="gpt-test",
        base_url="https://api.openai.com/v1",
        api_key="test-key",
        transport=HttpTransport(client=client),
    )
    with pytest.raises(ProviderGenerationError) as err:
        provider.generate(_request(role=AgentRole.BUILDER, provider="openai", model="gpt-test"))
    assert err.value.code == "unsupported_capability"

    capable = OllamaProvider(
        model_name="llama3",
        base_url="http://localhost:11434",
        transport=HttpTransport(
            client=httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload)))
        ),
        capabilities=ProviderCapabilities(tool_calls=True),
    )
    result = capable.generate(_request(role=AgentRole.BUILDER))
    assert result.tool_proposals == ({"tool_name": "workspace.list", "arguments": {"path": "."}},)


def test_transport_rejects_oversized_response() -> None:
    client = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, content=b"{}")))
    transport = HttpTransport(client=client, max_response_bytes=1)
    with pytest.raises(ProviderHttpError, match="size limit"):
        transport.request("GET", "http://example.test/models", retries=0)


class _StubProvider:
    def __init__(self, provider_name: str, model_name: str, *, propose_tool: bool = False) -> None:
        self.provider_name = provider_name
        self.model_name = model_name
        self.propose_tool = propose_tool
        self.calls = 0

    def generate(self, request: GenerationRequest) -> GenerationResult:
        self.calls += 1
        proposals = (
            ({"tool_name": "workspace.list", "arguments": {"path": "."}},)
            if self.propose_tool and request.role is AgentRole.BUILDER
            else ()
        )
        return GenerationResult(
            role=request.role,
            provider=self.provider_name,
            model=self.model_name,
            text=f"{request.role.value} output",
            tool_proposals=proposals,
            review_decision=ReviewDecision.ACCEPT if request.role is AgentRole.REVIEWER else None,
        )

    def health_check(self) -> bool:
        return True

    def list_models(self) -> list[str]:
        return [self.model_name]


def test_hosted_consent_blocks_hosted_provider_until_granted(
    database: Database, tmp_path: Path
) -> None:
    assert is_hosted_provider("openai")
    assert is_hosted_provider("groq")
    assert not is_hosted_provider("ollama")

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    service = TaskService(database)
    task = service.create_task("needs consent", workspace)

    planner = _StubProvider("ollama", "local")
    builder = _StubProvider("openai", "gpt-test")
    reviewer = _StubProvider("groq", "llama-70b")
    mapping = {
        AgentRole.PLANNER: planner,
        AgentRole.BUILDER: builder,
        AgentRole.REVIEWER: reviewer,
    }
    runner = AgentRunner(database, provider_resolver=lambda role: mapping[role])

    paused = runner.run(task.id)
    assert paused.status is TaskStatus.NEEDS_OPERATOR_REVIEW
    assert paused.error_code == "hosted_consent_required"
    assert planner.calls == 1
    assert builder.calls == 0

    service.set_hosted_consent(task.id, granted=True)
    service.transition_task(task.id, TaskStatus.RUNNING)
    completed = runner.resume(task.id)
    assert completed.status is TaskStatus.COMPLETED
    assert builder.calls == 1
    assert reviewer.calls == 1


def test_runner_stages_tool_proposals_and_pauses_awaiting_approval(
    database: Database, tmp_path: Path
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    service = TaskService(database)
    task = service.create_task("stage tool call", workspace)

    bus = ToolBus(database)
    planner = _StubProvider("ollama", "local")
    builder = _StubProvider("ollama", "local", propose_tool=True)
    reviewer = _StubProvider("ollama", "local")
    mapping = {
        AgentRole.PLANNER: planner,
        AgentRole.BUILDER: builder,
        AgentRole.REVIEWER: reviewer,
    }
    runner = AgentRunner(database, provider_resolver=lambda role: mapping[role], tool_bus=bus)

    paused = runner.run(task.id)
    assert paused.status is TaskStatus.AWAITING_APPROVAL
    pending = bus.pending(task.id)
    assert len(pending) == 1
    assert pending[0].tool_name == "workspace.list"
    assert pending[0].risk is RiskClass.READ

    # Still pending -> resume stays awaiting_approval.
    still_waiting = runner.resume(task.id)
    assert still_waiting.status is TaskStatus.AWAITING_APPROVAL

    bus.approve(pending[0].id)
    bus.execute(pending[0].id, str(workspace))
    finished = runner.resume(task.id)
    assert finished.status is TaskStatus.COMPLETED
