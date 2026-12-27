"""Ollama's OpenAI-compatible provider adapter."""

from hydra_system.providers.http import HttpTransport
from hydra_system.providers.openai_compatible import OpenAICompatibleProvider


class OllamaProvider(OpenAICompatibleProvider):
    def __init__(self, *, model_name: str, base_url: str, transport: HttpTransport | None = None) -> None:
        super().__init__(
            provider_name="ollama", model_name=model_name,
            base_url=base_url.rstrip("/") + "/v1", api_key=None, transport=transport,
        )
