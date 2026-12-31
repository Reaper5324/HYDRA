"""Ollama's OpenAI-compatible provider adapter."""

from __future__ import annotations

from urllib.parse import urlparse

from hydra_system.domain.agents import ProviderCapabilities
from hydra_system.providers.http import HttpTransport
from hydra_system.providers.openai_compatible import OpenAICompatibleProvider

_LOOPBACK_HOSTS: frozenset[str] = frozenset({"localhost", "127.0.0.1", "::1"})


def is_loopback_ollama_url(base_url: str) -> bool:
    """Return True only when the Ollama endpoint stays on the local machine."""
    hostname = urlparse(base_url).hostname
    return hostname is not None and hostname.lower() in _LOOPBACK_HOSTS


class OllamaProvider(OpenAICompatibleProvider):
    def __init__(
        self,
        *,
        model_name: str,
        base_url: str,
        transport: HttpTransport | None = None,
        capabilities: ProviderCapabilities | None = None,
        allow_non_loopback: bool = False,
    ) -> None:
        if not is_loopback_ollama_url(base_url) and not allow_non_loopback:
            raise ValueError(
                f"Ollama endpoint '{base_url}' is not loopback; set "
                "execution.allow_non_loopback_ollama = true to allow sending prompts off-machine."
            )
        super().__init__(
            provider_name="ollama",
            model_name=model_name,
            base_url=base_url.rstrip("/") + "/v1",
            api_key=None,
            transport=transport,
            capabilities=capabilities,
        )
