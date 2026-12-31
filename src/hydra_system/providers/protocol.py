"""Provider interface used by the sequential orchestration runtime."""

from __future__ import annotations

from typing import Protocol

from hydra_system.domain.agents import GenerationRequest, GenerationResult


class ProviderGenerationError(Exception):
    """A provider-side generation failure with no provider-sensitive detail."""

    def __init__(self, message: str, *, code: str = "provider_error") -> None:
        super().__init__(message)
        self.code = code


class ModelProvider(Protocol):
    """Provider boundary; implementations cannot access the task database."""

    @property
    def provider_name(self) -> str: ...

    @property
    def model_name(self) -> str: ...

    def generate(self, request: GenerationRequest) -> GenerationResult: ...

    def health_check(self) -> bool: ...

    def list_models(self) -> list[str]: ...
