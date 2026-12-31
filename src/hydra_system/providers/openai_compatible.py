"""Shared parsing for providers exposing an OpenAI-compatible chat endpoint."""

from __future__ import annotations

from urllib.parse import urljoin

from hydra_system.domain.agents import (
    AgentRole,
    GenerationFinishStatus,
    GenerationRequest,
    GenerationResult,
    ProviderCapabilities,
    ReviewDecision,
    UsageRecord,
)
from hydra_system.providers.http import HttpTransport, ProviderHttpError
from hydra_system.providers.protocol import ModelProvider, ProviderGenerationError


class OpenAICompatibleProvider(ModelProvider):
    """Provider adapter with explicit endpoint and authentication policy."""

    def __init__(
        self,
        *,
        provider_name: str,
        model_name: str,
        base_url: str,
        api_key: str | None,
        transport: HttpTransport | None = None,
        capabilities: ProviderCapabilities | None = None,
    ) -> None:
        if not model_name.strip():
            raise ValueError(f"A model is required for provider {provider_name}")
        self._provider_name = provider_name
        self._model_name = model_name
        self._base_url = base_url.rstrip("/") + "/"
        self._api_key = api_key
        self._transport = transport or HttpTransport()
        self._capabilities = capabilities or ProviderCapabilities()

    @property
    def provider_name(self) -> str:
        return self._provider_name

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def capabilities(self) -> ProviderCapabilities:
        return self._capabilities

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def generate(self, request: GenerationRequest) -> GenerationResult:
        payload = {
            "model": self.model_name,
            "messages": [
                {"role": "system", "content": request.system_prompt},
                {"role": "user", "content": request.snapshot_json},
            ],
        }
        try:
            response = self._transport.request(
                "POST",
                urljoin(self._base_url, "chat/completions"),
                headers=self._headers(),
                json=payload,
                retries=1,
            )
            choice = response["choices"][0]
            message = choice["message"]
            raw_tool_calls = message.get("tool_calls")
            if raw_tool_calls:
                if not self.capabilities.tool_calls:
                    raise ProviderGenerationError(
                        "Provider returned tool calls for a model without tool_calls capability",
                        code="unsupported_capability",
                    )
                tool_proposals = _parse_tool_calls(raw_tool_calls)
            else:
                tool_proposals = ()
            text = message.get("content")
            if not isinstance(text, str) or not text.strip():
                if not tool_proposals:
                    raise ProviderGenerationError(
                        "Provider returned no text content", code="invalid_response"
                    )
                text = ""
            usage = _usage(response.get("usage"))
            finish = choice.get("finish_reason")
            return GenerationResult(
                role=request.role,
                provider=self.provider_name,
                model=self.model_name,
                text=text,
                tool_proposals=tool_proposals,
                usage=usage,
                finish_status=(
                    GenerationFinishStatus.INCOMPLETE
                    if finish == "length"
                    else GenerationFinishStatus.COMPLETED
                ),
                review_decision=_review_decision(request.role, text),
            )
        except ProviderGenerationError:
            raise
        except ProviderHttpError as error:
            raise ProviderGenerationError(str(error), code=error.code) from error
        except (KeyError, IndexError, TypeError, ValueError) as error:
            raise ProviderGenerationError(
                "Provider returned an invalid response", code="invalid_response"
            ) from error

    def health_check(self) -> bool:
        self.list_models()
        return True

    def list_models(self) -> list[str]:
        response = self._transport.request(
            "GET", urljoin(self._base_url, "models"), headers=self._headers(), retries=0
        )
        data = response.get("data")
        if not isinstance(data, list):
            return []
        return [str(item["id"]) for item in data if isinstance(item, dict) and "id" in item]


def _parse_tool_calls(raw: object) -> tuple[dict[str, object], ...]:
    import json

    if not isinstance(raw, list):
        raise ProviderGenerationError("Malformed tool_calls field", code="invalid_response")
    proposals: list[dict[str, object]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ProviderGenerationError("Malformed tool call entry", code="invalid_response")
        function = item.get("function")
        if not isinstance(function, dict) or not isinstance(function.get("name"), str):
            raise ProviderGenerationError("Malformed tool call function", code="invalid_response")
        raw_args = function.get("arguments", "{}")
        if isinstance(raw_args, str):
            try:
                parsed_args = json.loads(raw_args)
            except ValueError as error:
                raise ProviderGenerationError(
                    "Malformed tool call arguments JSON", code="invalid_response"
                ) from error
        elif isinstance(raw_args, dict):
            parsed_args = raw_args
        else:
            raise ProviderGenerationError(
                "Malformed tool call arguments", code="invalid_response"
            )
        if not isinstance(parsed_args, dict):
            raise ProviderGenerationError(
                "Tool call arguments must be a JSON object", code="invalid_response"
            )
        proposals.append({"tool_name": function["name"], "arguments": parsed_args})
    return tuple(proposals)


def _usage(value: object) -> UsageRecord | None:
    if not isinstance(value, dict):
        return None
    return UsageRecord(
        input_tokens=_nonnegative_int(value.get("prompt_tokens")),
        output_tokens=_nonnegative_int(value.get("completion_tokens")),
        total_tokens=_nonnegative_int(value.get("total_tokens")),
    )


def _nonnegative_int(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _review_decision(role: AgentRole, text: str) -> ReviewDecision | None:
    if role is not AgentRole.REVIEWER or not text.strip():
        return None
    marker = text.strip().splitlines()[-1].strip().lower()
    if marker == "hydra_review: accept":
        return ReviewDecision.ACCEPT
    if marker == "hydra_review: revise":
        return ReviewDecision.REVISE
    return None
