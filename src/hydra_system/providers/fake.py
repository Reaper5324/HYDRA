"""Deterministic in-memory provider for Phase 3 CLI execution and tests."""

from __future__ import annotations

from hydra_system.domain.agents import (
    AgentRole,
    GenerationRequest,
    GenerationResult,
    ProviderCapabilities,
    ReviewDecision,
)


class ScriptedFakeProvider:
    """Return fixed local responses without contacting a model service."""

    provider_name = "phase3_fake"
    model_name = "scripted"

    @property
    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities()

    def generate(self, request: GenerationRequest) -> GenerationResult:
        responses = {
            AgentRole.PLANNER: "Plan: complete the objective in a bounded, verifiable step.",
            AgentRole.BUILDER: "Result: the requested work is represented for review.",
            AgentRole.REVIEWER: "The result satisfies the objective.",
        }
        return GenerationResult(
            role=request.role,
            provider=self.provider_name,
            model=self.model_name,
            text=responses[request.role],
            review_decision=(
                ReviewDecision.ACCEPT if request.role is AgentRole.REVIEWER else None
            ),
        )

    def health_check(self) -> bool:
        return True

    def list_models(self) -> list[str]:
        return [self.model_name]
