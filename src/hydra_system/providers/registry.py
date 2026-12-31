"""Construction and discovery of configured model providers."""

from __future__ import annotations

from hydra_system.config import HydraConfig, ProviderName, RoleModelConfig
from hydra_system.credentials import get_provider_credential
from hydra_system.providers.groq import GroqProvider
from hydra_system.providers.ollama import OllamaProvider
from hydra_system.providers.openai import OpenAIProvider
from hydra_system.providers.protocol import ModelProvider

HOSTED_PROVIDERS: frozenset[str] = frozenset({ProviderName.GROQ.value, ProviderName.OPENAI.value})


def is_hosted_provider(provider_name: str | ProviderName) -> bool:
    """Return True when sending prompts to this provider crosses an external host boundary."""
    name = provider_name.value if isinstance(provider_name, ProviderName) else provider_name.lower()
    return name in HOSTED_PROVIDERS


def provider_for_role(configuration: HydraConfig, role: str) -> ModelProvider:
    role_config = getattr(configuration.roles, role, None)
    if not isinstance(role_config, RoleModelConfig):
        raise TypeError(f"Unknown role: {role}")
    if not role_config.model:
        raise ValueError(f"Set roles.{role}.model before running a task")
    return provider_for_config(configuration, role_config)


def provider_for_config(configuration: HydraConfig, setting: RoleModelConfig) -> ModelProvider:
    provider = setting.provider
    model = setting.model
    if not model:
        raise ValueError(f"Set a model for provider {provider.value} before running a task")
    endpoint = getattr(configuration.providers, provider.value)
    if provider is ProviderName.OLLAMA:
        return OllamaProvider(
            model_name=model,
            base_url=endpoint.base_url,
            allow_non_loopback=configuration.execution.allow_non_loopback_ollama,
        )
    credential = get_provider_credential(provider)
    if not credential:
        raise ValueError(f"No credential stored for provider {provider.value}")
    if provider is ProviderName.GROQ:
        return GroqProvider(model_name=model, base_url=endpoint.base_url, api_key=credential)
    return OpenAIProvider(model_name=model, base_url=endpoint.base_url, api_key=credential)
