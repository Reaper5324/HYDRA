"""Immutable agent workflow values shared by providers and orchestration."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class AgentRole(str, Enum):
    PLANNER = "planner"
    BUILDER = "builder"
    REVIEWER = "reviewer"


class TurnStatus(str, Enum):
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    CANCELLED = "cancelled"


class GenerationFinishStatus(str, Enum):
    COMPLETED = "completed"
    INCOMPLETE = "incomplete"
    ERROR = "error"


class ReviewDecision(str, Enum):
    ACCEPT = "accept"
    REVISE = "revise"


@dataclass(frozen=True, slots=True)
class ProviderCapabilities:
    """Explicit feature flags; absent capabilities are treated as unsupported."""

    streaming: bool = False
    structured_output: bool = False
    tool_calls: bool = False


@dataclass(frozen=True, slots=True)
class UsageRecord:
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None

    def __post_init__(self) -> None:
        for name, value in (
            ("input_tokens", self.input_tokens),
            ("output_tokens", self.output_tokens),
            ("total_tokens", self.total_tokens),
        ):
            if value is not None and value < 0:
                raise ValueError(f"{name} cannot be negative")


@dataclass(frozen=True, slots=True)
class GenerationRequest:
    task_id: str
    round: int
    role: AgentRole
    objective: str
    workspace_root: str
    state_version: int
    snapshot_json: str
    system_prompt: str
    provider_name: str
    model_name: str


@dataclass(frozen=True, slots=True)
class GenerationResult:
    role: AgentRole
    provider: str
    model: str
    text: str
    tool_proposals: tuple[dict[str, object], ...] = ()
    usage: UsageRecord | None = None
    finish_status: GenerationFinishStatus = GenerationFinishStatus.COMPLETED
    error_code: str | None = None
    review_decision: ReviewDecision | None = None


@dataclass(frozen=True, slots=True)
class AgentTurn:
    id: str
    task_id: str
    state_version: int
    round: int
    role: AgentRole
    provider: str
    model: str
    started_at: datetime
    ended_at: datetime | None
    status: TurnStatus
    input_ref: str
    output_ref: str | None
    output_state_version: int | None
    output_text: str | None
    usage: UsageRecord | None
    error_code: str | None
    review_decision: ReviewDecision | None
