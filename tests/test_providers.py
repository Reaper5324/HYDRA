"""Offline contract checks for Phase 4 provider adapters."""

import httpx
import pytest

from hydra_system.domain.agents import AgentRole, GenerationRequest, ReviewDecision
from hydra_system.providers.http import HttpTransport, ProviderHttpError
from hydra_system.providers.ollama import OllamaProvider


def _request() -> GenerationRequest:
    return GenerationRequest(
        task_id="task-1", round=1, role=AgentRole.REVIEWER, objective="objective",
        workspace_root="C:/workspace", state_version=1, snapshot_json="{}",
        system_prompt="review", provider_name="ollama", model_name="llama3",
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
        model_name="llama3", base_url="http://localhost:11434", transport=HttpTransport(client=client)
    )
    result = provider.generate(_request())
    assert result.review_decision is ReviewDecision.ACCEPT
    assert result.usage is not None and result.usage.total_tokens == 5


def test_transport_rejects_oversized_response() -> None:
    client = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, content=b"{}")))
    transport = HttpTransport(client=client, max_response_bytes=1)
    with pytest.raises(ProviderHttpError, match="size limit"):
        transport.request("GET", "http://example.test/models", retries=0)
