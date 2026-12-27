"""Groq OpenAI-compatible provider adapter."""

from hydra_system.providers.http import HttpTransport
from hydra_system.providers.openai_compatible import OpenAICompatibleProvider


class GroqProvider(OpenAICompatibleProvider):
    def __init__(self, *, model_name: str, base_url: str, api_key: str, transport: HttpTransport | None = None) -> None:
        super().__init__(
            provider_name="groq", model_name=model_name, base_url=base_url,
            api_key=api_key, transport=transport,
        )
