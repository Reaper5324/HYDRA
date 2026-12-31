"""The only coordinator for the persisted sequential agent workflow."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from hydra_system.domain.agents import (
    AgentRole,
    AgentTurn,
    GenerationFinishStatus,
    GenerationRequest,
    GenerationResult,
    ReviewDecision,
    TurnStatus,
)
from hydra_system.domain.errors import TaskExecutionStateError, TaskNotFoundError
from hydra_system.domain.tasks import (
    ALLOWED_TASK_TRANSITIONS,
    StateVersion,
    Task,
    TaskStatus,
)
from hydra_system.orchestration.prompts import system_prompt_for
from hydra_system.providers.protocol import ModelProvider, ProviderGenerationError
from hydra_system.providers.registry import is_hosted_provider
from hydra_system.storage.agent_turn_repository import AgentTurnRepository
from hydra_system.storage.database import Database
from hydra_system.storage.encoding import decode_json_object, encode_json
from hydra_system.storage.event_repository import EventRepository
from hydra_system.storage.state_repository import StateRepository
from hydra_system.storage.task_repository import TaskRepository
from hydra_system.tools.bus import ToolBus
from hydra_system.tools.protocol import RiskClass, ToolError

_ROLE_ORDER = (AgentRole.PLANNER, AgentRole.BUILDER, AgentRole.REVIEWER)


@dataclass(frozen=True, slots=True)
class TaskRunResult:
    task_id: str
    status: TaskStatus
    turns: tuple[AgentTurn, ...]
    message: str
    error_code: str | None = None


class AgentRunner:
    """Run or resume Planner → Builder → Reviewer using committed state versions."""

    def __init__(
        self,
        database: Database | None,
        provider: ModelProvider | None = None,
        *,
        provider_resolver: Callable[[AgentRole], ModelProvider] | None = None,
        tool_bus: ToolBus | None = None,
        require_hosted_consent: bool = True,
        id_factory: Callable[[], str] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if provider is None and provider_resolver is None:
            raise ValueError("Either provider or provider_resolver must be supplied")
        self.database = database or Database()
        self.database.ensure_schema()
        self.provider = provider
        self._provider_resolver = provider_resolver
        self._tool_bus = tool_bus
        self._require_hosted_consent = require_hosted_consent
        self._id_factory = id_factory or (lambda: str(uuid4()))
        self._clock = clock or (lambda: datetime.now(UTC))
        self._tasks = TaskRepository()
        self._states = StateRepository()
        self._events = EventRepository()
        self._turns = AgentTurnRepository()
        if provider is not None and (not provider.provider_name.strip() or not provider.model_name.strip()):
            raise ValueError("Provider and model names cannot be empty")

    def _resolve_provider(self, role: AgentRole) -> ModelProvider:
        selected = (
            self._provider_resolver(role)
            if self._provider_resolver is not None
            else self.provider
        )
        if selected is None or not selected.provider_name.strip() or not selected.model_name.strip():
            raise ValueError(f"Provider and model names cannot be empty for role {role.value}")
        return selected

    def run(self, task_id: str, *, max_review_rounds: int = 3) -> TaskRunResult:
        """Start a created task; an already-running task must use resume."""
        self._validate_round_limit(max_review_rounds)
        task = self._get_task(task_id)
        if task.status is not TaskStatus.CREATED:
            if task.status in {TaskStatus.COMPLETED, TaskStatus.CANCELLED}:
                return self._result(task_id, "Task is already in a terminal state.")
            raise TaskExecutionStateError(
                f"Task {task_id} is {task.status.value}; use 'hydra task resume' to continue."
            )
        self._change_status(task_id, TaskStatus.RUNNING, "Task execution started.")
        return self._execute(task_id, max_review_rounds)

    def resume(self, task_id: str, *, max_review_rounds: int = 3) -> TaskRunResult:
        """Continue from the latest committed turn without replaying completed turns."""
        self._validate_round_limit(max_review_rounds)
        task = self._get_task(task_id)
        if task.status is TaskStatus.AWAITING_APPROVAL:
            if self._tool_bus is not None and self._tool_bus.pending(task_id):
                return self._result(
                    task_id,
                    "Task is awaiting operator approval for pending tool request(s).",
                )
            self._change_status(
                task_id,
                TaskStatus.RUNNING,
                "Pending approvals resolved; resuming task execution.",
            )
            return self._execute(task_id, max_review_rounds)
        if task.status is not TaskStatus.RUNNING:
            if task.status is TaskStatus.CANCELLED:
                with self.database.connection() as connection:
                    running_turns = self._turns.list_running(connection, task_id)
                if running_turns:
                    self._mark_interrupted(task_id, running_turns)
            elif task.status in {
                TaskStatus.FAILED,
                TaskStatus.NEEDS_OPERATOR_REVIEW,
            }:
                with self.database.connection() as connection:
                    turns = self._turns.list_for_task(connection, task_id)
                unresolved = [
                    turn
                    for turn in turns
                    if turn.status in {TurnStatus.FAILED, TurnStatus.INTERRUPTED}
                ]
                next_round = max((turn.round for turn in turns), default=0) + 1
                if unresolved and next_round <= max_review_rounds:
                    self._change_status(
                        task_id,
                        TaskStatus.RUNNING,
                        "Operator requested a new round after reviewing an incomplete turn.",
                    )
                    return self._execute(task_id, max_review_rounds)
            return self._result(task_id, f"Task is {task.status.value}; no execution was resumed.")

        with self.database.connection() as connection:
            running_turns = self._turns.list_running(connection, task_id)
        if running_turns:
            self._mark_interrupted(task_id, running_turns)
            return self._result(
                task_id,
                "An uncommitted agent turn was interrupted; operator review is required.",
            )
        return self._execute(task_id, max_review_rounds)

    def _execute(self, task_id: str, max_review_rounds: int) -> TaskRunResult:
        while True:
            task = self._get_task(task_id)
            if task.status is not TaskStatus.RUNNING:
                return self._result(task_id, f"Task stopped with status {task.status.value}.")

            with self.database.connection() as connection:
                turns = self._turns.list_for_task(connection, task_id)
            running_turn = next(
                (turn for turn in turns if turn.status is TurnStatus.RUNNING), None
            )
            if running_turn is not None:
                return self._result(
                    task_id,
                    f"Turn {running_turn.id} is still running; no turn was duplicated.",
                )
            completed_turns = [
                turn for turn in turns if turn.status is TurnStatus.COMPLETED
            ]
            latest = max(
                completed_turns,
                key=lambda turn: turn.output_state_version or 0,
                default=None,
            )
            if latest is not None:
                if latest.output_state_version != task.current_version:
                    raise TaskExecutionStateError(
                        f"Task {task_id} current state does not match its latest completed turn."
                    )
                if latest.role is AgentRole.REVIEWER:
                    decision = latest.review_decision
                    if decision is ReviewDecision.ACCEPT:
                        self._change_status(
                            task_id, TaskStatus.COMPLETED, "Reviewer accepted the task result."
                        )
                        return self._result(task_id, "Reviewer accepted the task result.")
                    if decision is ReviewDecision.REVISE and latest.round >= max_review_rounds:
                        self._change_status(
                            task_id,
                            TaskStatus.NEEDS_OPERATOR_REVIEW,
                            "Maximum review rounds reached.",
                        )
                        return self._result(
                            task_id,
                            "Maximum review rounds reached; operator review is required.",
                        )

            incomplete_turns = [
                turn
                for turn in turns
                if turn.status in {TurnStatus.FAILED, TurnStatus.INTERRUPTED}
            ]
            latest_completed_round = max(
                (turn.round for turn in completed_turns), default=0
            )
            if incomplete_turns and max(turn.round for turn in incomplete_turns) >= latest_completed_round:
                next_round = max(turn.round for turn in incomplete_turns) + 1
                next_role = AgentRole.PLANNER
            else:
                next_round, next_role = self._next_turn(latest)
            if next_round > max_review_rounds:
                raise TaskExecutionStateError("The task has advanced beyond its review-round limit.")
            selected_provider = self._resolve_provider(next_role)
            if (
                self._require_hosted_consent
                and is_hosted_provider(selected_provider.provider_name)
                and not task.hosted_provider_consent
            ):
                self._record_hosted_consent_required(task_id, next_role, selected_provider)
                return self._result(
                    task_id,
                    f"Hosted provider '{selected_provider.provider_name}' requires task-level "
                    "operator consent before sending task data.",
                    error_code="hosted_consent_required",
                )
            state = self._get_state(task_id, task.current_version)
            request, turn = self._start_turn(task, state, next_round, next_role, selected_provider)
            try:
                generation = selected_provider.generate(request)
            except KeyboardInterrupt:
                self._mark_cancelled(task_id, turn)
                return self._result(task_id, "Execution cancelled by the operator.")
            except ProviderGenerationError as error:
                code = error.code or "provider_error"
                self._mark_failed(task_id, turn, code)
                return self._result(
                    task_id,
                    "Provider call failed; the task is marked failed.",
                    error_code=code,
                )

            if generation.tool_proposals and self._tool_bus is not None:
                staged_ids = self._stage_tool_proposals(task, turn, generation.tool_proposals)
                if staged_ids is None:
                    self._mark_failed(task_id, turn, "invalid_tool_proposal")
                    return self._result(
                        task_id,
                        "Model emitted an invalid tool proposal; the task is marked failed.",
                        error_code="invalid_tool_proposal",
                    )
                if not self._commit_turn(
                    task,
                    state,
                    turn,
                    GenerationResult(
                        role=generation.role,
                        provider=generation.provider,
                        model=generation.model,
                        text=generation.text or "Staged tool proposals for operator approval.",
                        usage=generation.usage,
                        finish_status=generation.finish_status,
                        review_decision=generation.review_decision,
                    ),
                ):
                    return self._result(
                        task_id, "Task was cancelled before the turn could be committed."
                    )
                self._change_status(
                    task_id,
                    TaskStatus.AWAITING_APPROVAL,
                    f"Staged {len(staged_ids)} tool proposal(s) for operator approval.",
                )
                return self._result(
                    task_id,
                    f"Staged {len(staged_ids)} tool proposal(s); operator approval is required.",
                )

            error_code = self._validate_generation(request, generation)
            if error_code is not None:
                self._mark_failed(task_id, turn, error_code)
                return self._result(
                    task_id,
                    "Provider response could not be committed; the task is marked failed.",
                    error_code=error_code,
                )
            if not self._commit_turn(task, state, turn, generation):
                return self._result(task_id, "Task was cancelled before the turn could be committed.")

    @staticmethod
    def _validate_round_limit(max_review_rounds: int) -> None:
        if not 1 <= max_review_rounds <= 10:
            raise ValueError("max_review_rounds must be between 1 and 10")

    def _get_task(self, task_id: str) -> Task:
        with self.database.connection() as connection:
            task = self._tasks.get(connection, task_id)
        if task is None:
            raise TaskNotFoundError(f"Task not found: {task_id}")
        return task

    def _get_state(self, task_id: str, version: int) -> StateVersion:
        with self.database.connection() as connection:
            state = self._states.get(connection, task_id, version)
        if state is None:
            raise TaskExecutionStateError(
                f"Task {task_id} points to missing state version {version}."
            )
        return state

    def _change_status(self, task_id: str, new_status: TaskStatus, reason: str) -> None:
        timestamp = self._clock()
        with self.database.transaction() as connection:
            task = self._tasks.get(connection, task_id)
            if task is None:
                raise TaskNotFoundError(f"Task not found: {task_id}")
            if task.status is new_status:
                return
            if new_status not in ALLOWED_TASK_TRANSITIONS[task.status]:
                raise TaskExecutionStateError(
                    f"Task {task_id} cannot move from {task.status.value} to {new_status.value}."
                )
            if not self._tasks.update_status(
                connection,
                task_id=task_id,
                expected_status=task.status,
                new_status=new_status,
                updated_at=timestamp,
            ):
                raise TaskExecutionStateError(f"Task {task_id} changed during execution.")
            self._events.append(
                connection,
                task_id=task_id,
                event_type="task.status_changed",
                payload={"from": task.status.value, "to": new_status.value, "reason": reason},
                timestamp=timestamp,
            )

    def _next_turn(self, latest: AgentTurn | None) -> tuple[int, AgentRole]:
        if latest is None:
            return 1, AgentRole.PLANNER
        role_index = _ROLE_ORDER.index(latest.role)
        if role_index < len(_ROLE_ORDER) - 1:
            return latest.round, _ROLE_ORDER[role_index + 1]
        if latest.review_decision is not ReviewDecision.REVISE:
            raise TaskExecutionStateError("Completed reviewer turn has no valid review decision.")
        return latest.round + 1, AgentRole.PLANNER

    def _start_turn(
        self,
        task: Task,
        state: StateVersion,
        round_number: int,
        role: AgentRole,
        selected_provider: ModelProvider,
    ) -> tuple[GenerationRequest, AgentTurn]:
        timestamp = self._clock()
        turn_id = self._id_factory()
        state_ref = f"state://{task.id}/{state.version}"
        request = GenerationRequest(
            task_id=task.id,
            round=round_number,
            role=role,
            objective=task.objective,
            workspace_root=task.workspace_root,
            state_version=state.version,
            snapshot_json=encode_json(state.state),
            system_prompt=system_prompt_for(role),
            provider_name=selected_provider.provider_name,
            model_name=selected_provider.model_name,
        )
        turn = AgentTurn(
            id=turn_id,
            task_id=task.id,
            state_version=state.version,
            round=round_number,
            role=role,
            provider=selected_provider.provider_name,
            model=selected_provider.model_name,
            started_at=timestamp,
            ended_at=None,
            status=TurnStatus.RUNNING,
            input_ref=state_ref,
            output_ref=None,
            output_state_version=None,
            output_text=None,
            usage=None,
            error_code=None,
            review_decision=None,
        )
        with self.database.transaction() as connection:
            current = self._tasks.get(connection, task.id)
            if current is None:
                raise TaskNotFoundError(f"Task not found: {task.id}")
            if current.status is not TaskStatus.RUNNING or current.current_version != state.version:
                raise TaskExecutionStateError(
                    f"Task {task.id} changed before round {round_number} could start."
                )
            if self._turns.get(connection, task.id, round_number, role) is not None:
                raise TaskExecutionStateError(
                    f"Round {round_number} {role.value} turn already exists; it will not be duplicated."
                )
            self._turns.insert(connection, turn)
            self._events.append(
                connection,
                task_id=task.id,
                event_type="agent_turn.started",
                payload={
                    "turn_id": turn.id,
                    "round": round_number,
                    "role": role.value,
                    "state_version": state.version,
                },
                timestamp=timestamp,
            )
        return request, turn

    def _commit_turn(
        self,
        task: Task,
        previous_state: StateVersion,
        turn: AgentTurn,
        result: GenerationResult,
    ) -> bool:
        next_version = previous_state.version + 1
        state_data = decode_json_object(encode_json(previous_state.state))
        rounds = state_data.setdefault("rounds", {})
        if not isinstance(rounds, dict):
            raise TaskExecutionStateError("Task state has an invalid rounds collection.")
        round_state = rounds.setdefault(str(turn.round), {})
        if not isinstance(round_state, dict):
            raise TaskExecutionStateError("Task state has an invalid round entry.")
        round_state[turn.role.value] = {
            "text": result.text,
            "provider": result.provider,
            "model": result.model,
            "review_decision": (
                result.review_decision.value if result.review_decision is not None else None
            ),
        }
        encode_json(state_data)
        timestamp = self._clock()
        output_ref = f"state://{task.id}/{next_version}"
        with self.database.transaction() as connection:
            current = self._tasks.get(connection, task.id)
            if current is None:
                raise TaskNotFoundError(f"Task not found: {task.id}")
            if current.status is TaskStatus.CANCELLED:
                self._turns.finish(
                    connection,
                    turn_id=turn.id,
                    status=TurnStatus.CANCELLED,
                    ended_at=timestamp,
                )
                self._events.append(
                    connection,
                    task_id=task.id,
                    event_type="agent_turn.cancelled",
                    payload={"turn_id": turn.id, "round": turn.round, "role": turn.role.value},
                    timestamp=timestamp,
                )
                return False
            if current.status is not TaskStatus.RUNNING or current.current_version != turn.state_version:
                raise TaskExecutionStateError(
                    f"Task {task.id} changed while round {turn.round} was running."
                )
            new_state = StateVersion(
                task_id=task.id,
                version=next_version,
                parent_version=previous_state.version,
                summary=f"Round {turn.round} {turn.role.value} turn completed",
                state=state_data,
                created_at=timestamp,
            )
            self._states.insert(connection, new_state)
            if not self._tasks.advance_version(
                connection,
                task_id=task.id,
                expected_version=turn.state_version,
                new_version=next_version,
                updated_at=timestamp,
            ):
                raise TaskExecutionStateError(f"Task {task.id} state advanced concurrently.")
            self._turns.complete(
                connection,
                turn_id=turn.id,
                ended_at=timestamp,
                output_ref=output_ref,
                output_state_version=next_version,
                output_text=result.text,
                usage=result.usage,
                review_decision=result.review_decision,
            )
            self._events.append(
                connection,
                task_id=task.id,
                event_type="agent_turn.completed",
                payload={
                    "turn_id": turn.id,
                    "round": turn.round,
                    "role": turn.role.value,
                    "input_state_version": turn.state_version,
                    "output_state_version": next_version,
                },
                timestamp=timestamp,
            )
        return True

    def _validate_generation(
        self, request: GenerationRequest, result: GenerationResult
    ) -> str | None:
        if result.role is not request.role:
            return "provider_contract_violation"
        if result.provider != request.provider_name or result.model != request.model_name:
            return "provider_contract_violation"
        if result.finish_status is not GenerationFinishStatus.COMPLETED:
            return (
                result.error_code
                if result.error_code in {"provider_error", "incomplete_response"}
                else (
                    "incomplete_response"
                    if result.finish_status is GenerationFinishStatus.INCOMPLETE
                    else "provider_error"
                )
            )
        if result.tool_proposals:
            return "unsupported_tool_proposals"
        if not result.text.strip():
            return "empty_response"
        if request.role is AgentRole.REVIEWER:
            if result.review_decision is None:
                return "invalid_review_decision"
        elif result.review_decision is not None:
            return "invalid_review_decision"
        return None

    def _mark_failed(self, task_id: str, turn: AgentTurn, error_code: str) -> None:
        timestamp = self._clock()
        with self.database.transaction() as connection:
            current = self._tasks.get(connection, task_id)
            if current is None:
                raise TaskNotFoundError(f"Task not found: {task_id}")
            if current.status is TaskStatus.CANCELLED:
                status = TurnStatus.CANCELLED
            else:
                status = TurnStatus.FAILED
            self._turns.finish(
                connection, turn_id=turn.id, status=status, ended_at=timestamp,
                error_code=error_code if status is TurnStatus.FAILED else None,
            )
            self._events.append(
                connection,
                task_id=task_id,
                event_type=(
                    "agent_turn.failed" if status is TurnStatus.FAILED else "agent_turn.cancelled"
                ),
                payload={
                    "turn_id": turn.id,
                    "round": turn.round,
                    "role": turn.role.value,
                    "error_code": error_code if status is TurnStatus.FAILED else None,
                },
                timestamp=timestamp,
            )
            if status is TurnStatus.FAILED and current.status is TaskStatus.RUNNING:
                if not self._tasks.update_status(
                    connection,
                    task_id=task_id,
                    expected_status=TaskStatus.RUNNING,
                    new_status=TaskStatus.FAILED,
                    updated_at=timestamp,
                ):
                    raise TaskExecutionStateError(f"Task {task_id} changed while failing.")
                self._events.append(
                    connection,
                    task_id=task_id,
                    event_type="task.status_changed",
                    payload={"from": "running", "to": "failed", "error_code": error_code},
                    timestamp=timestamp,
                )

    def _mark_cancelled(self, task_id: str, turn: AgentTurn) -> None:
        timestamp = self._clock()
        with self.database.transaction() as connection:
            current = self._tasks.get(connection, task_id)
            if current is None:
                raise TaskNotFoundError(f"Task not found: {task_id}")
            self._turns.finish(
                connection,
                turn_id=turn.id,
                status=TurnStatus.CANCELLED,
                ended_at=timestamp,
            )
            self._events.append(
                connection,
                task_id=task_id,
                event_type="agent_turn.cancelled",
                payload={"turn_id": turn.id, "round": turn.round, "role": turn.role.value},
                timestamp=timestamp,
            )
            if current.status is TaskStatus.RUNNING:
                if not self._tasks.update_status(
                    connection,
                    task_id=task_id,
                    expected_status=TaskStatus.RUNNING,
                    new_status=TaskStatus.CANCELLED,
                    updated_at=timestamp,
                ):
                    raise TaskExecutionStateError(f"Task {task_id} changed during cancellation.")
                self._events.append(
                    connection,
                    task_id=task_id,
                    event_type="task.status_changed",
                    payload={"from": "running", "to": "cancelled", "reason": "operator_interrupt"},
                    timestamp=timestamp,
                )

    def _mark_interrupted(self, task_id: str, turns: list[AgentTurn]) -> None:
        timestamp = self._clock()
        with self.database.transaction() as connection:
            task = self._tasks.get(connection, task_id)
            if task is None:
                raise TaskNotFoundError(f"Task not found: {task_id}")
            for turn in turns:
                self._turns.finish(
                    connection,
                    turn_id=turn.id,
                    status=(
                        TurnStatus.CANCELLED
                        if task.status is TaskStatus.CANCELLED
                        else TurnStatus.INTERRUPTED
                    ),
                    ended_at=timestamp,
                    error_code=(
                        "process_interrupted" if task.status is not TaskStatus.CANCELLED else None
                    ),
                )
                self._events.append(
                    connection,
                    task_id=task_id,
                    event_type=(
                        "agent_turn.cancelled"
                        if task.status is TaskStatus.CANCELLED
                        else "agent_turn.interrupted"
                    ),
                    payload={"turn_id": turn.id, "round": turn.round, "role": turn.role.value},
                    timestamp=timestamp,
                )
            if task.status is TaskStatus.RUNNING:
                if not self._tasks.update_status(
                    connection,
                    task_id=task_id,
                    expected_status=TaskStatus.RUNNING,
                    new_status=TaskStatus.NEEDS_OPERATOR_REVIEW,
                    updated_at=timestamp,
                ):
                    raise TaskExecutionStateError(f"Task {task_id} changed during recovery.")
                self._events.append(
                    connection,
                    task_id=task_id,
                    event_type="task.status_changed",
                    payload={
                        "from": "running",
                        "to": "needs_operator_review",
                        "reason": "process_interrupted",
                    },
                    timestamp=timestamp,
                )

    def _record_hosted_consent_required(
        self, task_id: str, role: AgentRole, selected_provider: ModelProvider
    ) -> None:
        timestamp = self._clock()
        with self.database.transaction() as connection:
            current = self._tasks.get(connection, task_id)
            if current is None or current.status is not TaskStatus.RUNNING:
                return
            self._tasks.update_status(
                connection,
                task_id=task_id,
                expected_status=TaskStatus.RUNNING,
                new_status=TaskStatus.NEEDS_OPERATOR_REVIEW,
                updated_at=timestamp,
            )
            self._events.append(
                connection,
                task_id=task_id,
                event_type="provider.consent_required",
                payload={
                    "role": role.value,
                    "provider": selected_provider.provider_name,
                    "model": selected_provider.model_name,
                },
                timestamp=timestamp,
            )

    def _stage_tool_proposals(
        self,
        task: Task,
        turn: AgentTurn,
        proposals: tuple[dict[str, object], ...],
    ) -> list[str] | None:
        assert self._tool_bus is not None
        staged_ids: list[str] = []
        for proposal in proposals:
            tool_name = proposal.get("tool_name")
            arguments = proposal.get("arguments")
            if not isinstance(tool_name, str) or not isinstance(arguments, dict):
                return None
            risk = (
                RiskClass.DESTRUCTIVE
                if tool_name == "shell.run"
                else RiskClass.NETWORK
                if tool_name.startswith(("web.", "mcp."))
                else RiskClass.WRITE
                if "write" in tool_name
                else RiskClass.READ
            )
            try:
                req = self._tool_bus.request(
                    task.id,
                    task.workspace_root,
                    tool_name,
                    arguments,
                    risk,
                    turn_id=turn.id,
                )
            except ToolError:
                return None
            staged_ids.append(req.id)
        return staged_ids

    def _result(
        self, task_id: str, message: str, *, error_code: str | None = None
    ) -> TaskRunResult:
        with self.database.connection() as connection:
            task = self._tasks.get(connection, task_id)
            turns = self._turns.list_for_task(connection, task_id)
        if task is None:
            raise TaskNotFoundError(f"Task not found: {task_id}")
        return TaskRunResult(
            task_id=task_id,
            status=task.status,
            turns=tuple(turns),
            message=message,
            error_code=error_code,
        )
