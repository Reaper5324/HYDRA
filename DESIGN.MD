# HYDRA System Design

**Status:** Initial design for a local Windows MVP  
**Audience:** Implementers and the system operator  
**Last updated:** 2026-12-13

## 1. Summary

HYDRA is a local, single-operator orchestration runtime where three model roles—Planner, Builder, and Reviewer—work through one ordered, versioned task history. A local Windows CLI coordinates them, stores task state in SQLite, and exposes workspace, shell, network, and MCP tools through a policy-enforcing tool bus. Models can run locally through Ollama or remotely through Groq and OpenAI. HYDRA stages consequential actions and requires operator approval before execution.

In Phase 3, `hydra task run` and `hydra task resume` use a clearly labeled scripted fake provider;
they make no model/network calls and execute no tools. Phase 4 replaces this temporary provider
with the configured model adapters.

The v1 design favors local operation, recoverable task history, provider choice, and explicit control of tool execution. It does not assume that providers have identical model or tool capabilities.

## 2. Goals and non-goals

### Goals

- Run the Planner → Builder → Reviewer workflow over a shared, auditable task history.
- Let the operator configure Ollama, Groq, or OpenAI and select a model for each role.
- Allow agents to inspect and change files within an explicitly selected workspace.
- Provide controlled shell, web/network, and MCP capabilities through a common tool interface.
- Require operator approval for destructive or external actions.
- Resume tasks from durable state after ordinary process or machine failures.

### Non-goals for v1

- Multi-user collaboration, hosted service, or remote control plane.
- Autonomous operation without an operator present.
- Simultaneous mutation of shared state by multiple agents.
- Arbitrary system-wide Windows administration.
- Provider failover that silently transmits task data to another service.
- Distributed workers, dedicated queues, or high-availability deployment.

## 3. Requirements and sizing assumptions

| Area | v1 requirement or assumption |
|---|---|
| Operators | One local operator; one active task execution at a time |
| Interface | Windows CLI; local configuration and task history |
| Agent roles | Fixed Planner, Builder, and Reviewer roles; configurable provider/model per role |
| Coordination | Sequential turns over committed state versions |
| Data volume | Interactive text tasks and metadata; workspace artifacts remain in the workspace |
| Persistence | Local SQLite; retain task content until operator deletion |
| Network | Model APIs, web access, and remote MCP are external boundaries requiring policy and approval |
| Availability | Best effort while the local machine and configured providers are available |
| Backups | Daily local SQLite backup; target RPO 24 hours and restore RTO 30 minutes |
| Cost | Provider cost depends on configured models and usage; show available token/cost metadata and support an operator-set budget ceiling |

There is no multi-tenant request rate or fan-out in this MVP. Storage grows approximately with retained task history: `number of tasks × average prompt/output/tool-result bytes`. Workspace files are not copied into SQLite except for explicitly retained tool output or snapshots. Model API costs cannot be estimated reliably until models and usage are selected, so HYDRA should report provider-reported usage where available and warn or stop at a configured spend limit.

## 4. Architecture

```mermaid
flowchart TD
    OP[Operator] --> CLI[HYDRA CLI]
    CLI --> ORCH[Orchestrator]
    ORCH --> STORE[(SQLite task/event store)]
    ORCH --> ROUTER[Model provider router]
    ROUTER --> OLLAMA[Ollama local API]
    ROUTER --> GROQ[Groq API]
    ROUTER --> OPENAI[OpenAI API]
    ORCH --> BUS[Policy-enforcing tool bus]
    BUS --> WS[Selected workspace]
    BUS --> SHELL[Restricted shell runner]
    BUS --> NET[Web/network tools]
    BUS --> MCP[Configured MCP servers]
    BUS --> APPROVAL[Operator approval gate]
    APPROVAL --> CLI
```

### Components

- **CLI:** Creates/selects tasks and workspaces, starts or resumes execution, displays state and diffs, gathers approvals, and provides history/export/delete operations.
- **Orchestrator:** Implements the role order, prompts, turn limits, state versioning, retry policy, and stop conditions. It alone commits task state.
- **Shared state store:** SQLite is the source of truth for task metadata, ordered events, agent outputs, tool requests, approvals, and execution status. Workspace contents remain ordinary files.
- **Model provider router:** Selects an adapter/model by role, normalizes provider responses, tracks usage, and translates provider errors into stable HYDRA errors. It does not silently switch providers.
- **Tool bus:** Validates tool schemas, applies workspace and action policy, creates approval requests, records results, and invokes the relevant local or MCP adapter.
- **Approval gate:** Pauses execution until the operator approves or rejects a specific action. Approval is bound to the exact request and proposed arguments; changing the request requires a new approval.

### Suggested v1 implementation stack

- Python 3.12 or newer for the local runtime and CLI.
- Typer for command parsing, Pydantic for validated configuration and internal request/response types, and the standard `sqlite3` module for the local store.
- HTTPX-based provider adapters using documented APIs. Share transport code where compatible, but keep provider-specific capabilities and errors explicit.
- MCP client support behind the tool bus; each configured server has a named connection and explicit tool allowlist.
- SQLite database and backups under the user’s local application data directory, separate from the selected workspace.

Dependency versions should be pinned and updated through normal dependency review. The supported Windows versions and Python packaging format must be set during implementation.

## 5. Agent and execution model

### Role responsibilities

1. **Planner:** Turns the operator’s objective into a bounded sequence of steps, identifies relevant context, and flags actions that need tools or approval.
2. **Builder:** Produces artifacts or proposes tool actions for the next step. File edits are represented as staged changes before application.
3. **Reviewer:** Checks the Builder’s result and evidence against the objective, identifies defects or missing work, and returns `accept` or a bounded set of corrections.

Each role has an independent system prompt and model configuration. The operator may assign the same model to more than one role. HYDRA records provider/model identifiers with each turn so results can be reproduced as far as provider determinism allows.

### State and turn ordering

- A task begins with an operator objective, selected workspace, role configuration, and execution policy.
- Each role receives the objective and a consistent snapshot of committed task state, with workspace/tool context explicitly included as references or bounded content.
- The orchestrator commits each completed turn as an append-only event and advances the state version.
- The next role reads the latest committed version. Agents never mutate shared state directly.
- The default workflow permits up to three Planner/Builder/Reviewer rounds. The operator can configure the cap. Execution stops on Reviewer acceptance, operator cancellation, an approval wait, or an unrecoverable error.
- Provider output is treated as a proposal. Tool calls are validated and pass through the tool bus; they are not executed merely because a model emitted them.

## 6. Provider interface and configuration

### Provider adapter contract

Each adapter implements a HYDRA internal interface equivalent to:

- `validate_config()` — validate endpoint, credentials, and required settings without exposing secrets.
- `list_models()` or accept an operator-specified model ID when provider discovery is unavailable.
- `generate(role, messages, capabilities, limits)` — return normalized text, structured tool proposals, finish reason, usage, provider/model identifiers, and raw provider request ID where available.
- `cancel(request_id)` where the provider supports cancellation.
- `health_check()` — report connectivity/configuration without running task tools.

Internal normalized types include `ModelConfig`, `GenerationRequest`, `GenerationResult`, `ToolProposal`, `UsageRecord`, and `ProviderError`. Errors must distinguish authentication failure, rate limiting, timeout, unavailable model, context limit, unsupported capability, invalid response, and provider outage.

### Initial adapters

- **Ollama:** Local endpoint by default (`http://localhost:11434`); operator configures a locally installed model. HYDRA must clearly distinguish a local endpoint from Ollama-hosted services so the operator knows where prompts go.
- **Groq:** Hosted API adapter with its API key held outside project files. Respect Groq-specific model and feature support; do not assume every OpenAI feature is available.
- **OpenAI:** Hosted API adapter with API key held outside project files. Model ID is explicitly configured.

Ollama and Groq provide OpenAI-compatible API surfaces for portions of their APIs, but feature support differs by provider and model. The adapter layer may reuse compatible request code while keeping capability checks provider-specific. See [Ollama API compatibility](https://ollama.com/blog/openai-compatibility) and [Groq OpenAI compatibility](https://console.groq.com/docs/openai).

### Capability negotiation

Track capabilities per configured model, including structured output, tool calling, streaming, context limits, and image input if enabled later. Before a turn, check that the selected model supports the required operation. If it does not, report the limitation and offer the operator a configuration change; do not silently route task data to another model/provider. In v1, agent tool execution is mediated by HYDRA rather than provider-hosted tools.

### Example configuration shape

```toml
[roles.planner]
provider = "ollama"
model = "operator-selected-model"

[roles.builder]
provider = "openai"
model = "operator-selected-model"

[roles.reviewer]
provider = "groq"
model = "operator-selected-model"

[execution]
max_review_rounds = 3
require_hosted_provider_consent_per_task = true
require_approval_for_network = true
require_approval_for_workspace_writes = true
```

Configuration contains provider names, endpoint choices, model IDs, and limits, but never plaintext secrets. Keys are stored using Windows Credential Manager or DPAPI-backed secure storage. A local Ollama server can still have network exposure if its endpoint is changed or tunneled; warn when it is not loopback unless the operator explicitly configures that endpoint.

## 7. Tool bus and safety policy

### Tool classes

- **Read-only workspace operations:** list, stat, and read files under the selected workspace. Deny paths that resolve outside the workspace, including traversal and symlink escapes. Exclude common secret files (such as `.env`, credential/key files) from model context by default; require explicit operator inclusion.
- **Workspace writes:** Builder creates a proposed patch or file operation. HYDRA displays a diff and requires approval before applying it. Revalidate paths and file state immediately before applying to avoid stale-diff mistakes.
- **Shell commands:** Execute only through a controlled runner with explicit working directory, timeout, output limit, and environment policy. Require approval before commands that write, delete, install, access network resources, or act outside the workspace. Do not run with elevated privileges. In v1, shell execution is disabled until the operator enables it for a task.
- **Network/web:** Require approval for each external network action, show destination and purpose, enforce timeout and response-size limits, and record the result. Do not permit arbitrary downloads or uploads without explicit approval.
- **MCP:** Connect only to operator-configured servers and exposed tools on an allowlist. Show server/tool name and arguments in the approval prompt. Treat remote tool descriptions and outputs as untrusted data.

### Approval lifecycle

`proposed → awaiting_approval → approved/rejected → executing → succeeded/failed/cancelled`

Approval records include task ID, tool ID, canonicalized arguments, workspace, timestamp, operator decision, and outcome. Approval is one-use and expires when the task or relevant state changes. Rejection is recorded and returned to the agent as a constraint. Cancellation prevents pending actions from starting; an already running subprocess is terminated where possible.

### Threat model

HYDRA assumes model outputs, workspace documents, web pages, and MCP responses may contain malicious instructions. Tool policy is enforced in code independent of prompts. Prevent path traversal, secret leakage, command injection through argument construction, overbroad MCP access, unsafe approval reuse, and provider key exposure. Use subprocess argument arrays rather than shell string interpolation; sanitize and cap logged output. The operator’s Windows account and machine remain outside HYDRA’s full security boundary.

## 8. Data model and storage

SQLite is the authoritative task store. Use foreign keys and transactions. Suggested logical records:

| Record | Important fields | Purpose |
|---|---|---|
| `Task` | id, objective, workspace_root, status, created_at, updated_at, policy_snapshot | Task identity and run configuration |
| `StateVersion` | task_id, version, parent_version, created_at, summary | Ordered immutable state checkpoints |
| `AgentTurn` | id, task_id, version, role, provider, model, input_refs, output, status, usage | Agent request and result trace |
| `ToolRequest` | id, task_id, turn_id, tool_name, arguments, risk_class, status | Proposed and executed tool operation |
| `Approval` | id, tool_request_id, decision, decided_at, request_hash | Operator decision bound to request |
| `AuditEvent` | id, task_id, sequence, event_type, timestamp, details | Append-only operational history |

Use random, non-guessable task/event IDs. Add a unique constraint on `(task_id, sequence)` and a unique request/event ID for idempotent commits. Index `(task_id, sequence)` for task history and `(status, updated_at)` for resume/recovery scans. Store large workspace artifacts in place; store hashes and paths for artifacts where feasible. Treat retained prompts and tool outputs as sensitive local data.

## 9. Key flows

### Task execution

1. Operator selects workspace, defines objective, configures the three roles, and starts a task.
2. CLI shows the data-sharing boundary: Ollama local endpoint versus hosted Groq/OpenAI. Obtain consent before any hosted-provider request for the task.
3. Orchestrator writes the task and initial state transactionally.
4. Planner, Builder, and Reviewer execute in order, each against the latest committed state version.
5. Tool proposals are validated and either rejected by policy or shown to the operator for approval.
6. Approved actions execute through the tool bus; results are recorded before the next agent turn.
7. Reviewer accepts, requests bounded revisions, or the round cap is reached. CLI presents final summary, artifacts, and audit history.

### Workspace edit

Builder proposes a patch against a known file version. HYDRA resolves and validates the canonical path, shows the diff, and requests approval. On approval, it verifies the file has not changed since the diff was produced, applies the patch atomically where possible, records the resulting hash and audit event, then exposes the result to Reviewer. If the file changed, discard the stale proposal and ask Builder to regenerate it.

### Resume after interruption

On startup, show tasks left in running or awaiting-approval states. Resume only from the latest committed state version. Pending approvals remain pending and are displayed again; do not re-execute an action with a recorded successful result. The operator can resume, cancel, or inspect the task.

## 10. Reliability, observability, and failure handling

| Failure | Behavior |
|---|---|
| Process exits during a model turn | Mark turn interrupted; retry only within bounded policy and preserve prior committed versions |
| Crash during a tool action | Reconcile from tool/audit status; never blindly replay a non-idempotent action. Require operator inspection if outcome is unknown |
| Duplicate CLI submission | Use client-generated task/request IDs and database uniqueness to avoid duplicate commits |
| Provider timeout/rate limit | Bounded exponential backoff with jitter for safe generation requests; show retry state and final provider error |
| Unsupported model capability | Stop before invocation when detectable; show required capability and configured provider/model |
| Provider outage | Pause task and offer retry or cancellation; never silently fail over to another provider |
| MCP/network tool unavailable | Mark tool request failed, preserve task state, and allow operator retry after reviewing possible side effects |
| Disk full/database corruption | Stop accepting writes, preserve workspace, report recovery guidance, and restore from local backup if required |
| Approval UI/CLI interruption | Keep approval state durable; do not execute until an explicit decision is recorded |
| Local Ollama unavailable | Show local endpoint/model health failure; do not switch to hosted service automatically |

Emit structured local logs with task, turn, provider, model, and tool request IDs; redact secrets and avoid duplicating full sensitive content into general logs. SQLite audit/task records may retain content per the chosen retention policy. Provide CLI status and diagnostics for database path, backup age, provider health, configured models, and pending approvals. No telemetry leaves the machine by default.

## 11. Data protection and operations

| Data | Cost to lose | RPO | Mechanism |
|---|---|---|---|
| Task history, prompts, outputs, audit events | High for resumability and review; usually reconstructable only with effort | 24 hours | Daily local SQLite backup; transactional database; restore command and documented procedure |
| Workspace files | Depends on operator project; may be irreplaceable | Governed by the workspace’s own backup/version control | HYDRA does not claim to back up workspace content; recommend source control and normal system backup |
| Provider credentials | High confidentiality impact | No recovery copy maintained by HYDRA | Windows Credential Manager/DPAPI; operator can re-enter rotated keys |
| Logs | Moderate diagnostic value | Best effort | Local rotating logs with redaction |

Target local recovery time is 30 minutes. Backups are stored separately from the live database on the same machine by default; this protects against some application/database failures but not machine loss. The operator should copy backups to their own protected backup location if machine-loss recovery is required. Restore must be tested during release verification.

## 12. API and CLI surface

HYDRA is local-first and has no public HTTP API in v1. The stable internal interfaces are the provider adapter, tool adapter, orchestrator event/state types, and configuration schema. CLI commands should cover:

- `hydra init` — create local config and secure credential entries.
- `hydra provider check` — validate endpoint and selected model without running tools.
- `hydra task start` — create a task with objective, workspace, and policy summary.
- `hydra task status|resume|cancel|show` — inspect and control a task.
- `hydra approvals` — list and decide pending actions.
- `hydra history|export|delete` — inspect, export, or remove retained task data.
- `hydra backup|restore` — operate on the local task store.

CLI output should identify the role, provider/model, task state, pending approval, and actionable error code without exposing secrets.

## 13. Testing and acceptance

- **Unit tests:** provider normalization/errors, capability checks, policy decisions, path canonicalization, approval request hashing, state transition rules, and idempotent database writes.
- **Provider contract tests:** use mocked HTTP responses for Ollama, Groq, and OpenAI, including text responses, tool proposals, streaming, usage, rate limits, malformed responses, auth failures, and unsupported features. Keep live provider checks opt-in and credential-free by default.
- **Tool safety tests:** traversal and symlink escapes fail; secret files are excluded by default; writes remain staged until approved; changed files invalidate stale diffs; rejected approvals never execute; shell timeout/output limits are enforced; MCP allowlists are enforced.
- **Workflow tests:** Planner → Builder → Reviewer ordering, state visibility across turns, round-cap behavior, reviewer acceptance, cancellation, and resume after interruption.
- **Recovery tests:** crash/restart around state commits, approval waits, and tool completion; duplicate submissions do not duplicate committed actions; backup restore reproduces task history.
- **Windows integration tests:** secure credential storage, path behavior, subprocess termination, SQLite location/backup behavior, and CLI installation on supported Windows versions.
- **Acceptance:** A single operator can configure different providers/models per role, run and review a task, approve a staged workspace edit, recover an interrupted task, and inspect/delete its history without HYDRA executing an unapproved consequential action.

## 14. Decisions and alternatives

| Decision | Alternative | Reason | Reversal cost |
|---|---|---|---|
| Local CLI and single-process orchestrator | Hosted service or desktop GUI | Fits the single-operator MVP and avoids service operations | Low; core interfaces remain reusable |
| SQLite task store | Workspace-only files or PostgreSQL | Durable resumability without requiring a service | Medium if task history is migrated to another store |
| Sequential versioned state | Concurrent agents mutating shared state | Deterministic audit trail and simpler conflict control | Medium; workflow/event model would need redesign |
| Provider adapters for Ollama, Groq, OpenAI | One vendor or universal compatibility assumption | Meets local and hosted needs while acknowledging feature differences | Low to add providers; moderate if normalized contract is wrong |
| Human approval for destructive and external tools | Autonomous tool execution | Keeps operator in control of file writes, network, and remote tools | Low; policy can be configured, but defaults should stay safe |
| No silent provider failover | Automatic fallback provider | Avoids unexpected data disclosure and behavior/model changes | Low technically; provider consent semantics must be revisited |
| Keep workspace artifacts in place | Copy all workspace data into task DB | Avoids duplicating large or sensitive project files | Medium if later artifact snapshots become a requirement |

## 15. Not building yet and upgrade triggers

| Deferred capability | Add when |
|---|---|
| Desktop GUI | CLI usability testing shows the operator cannot reliably review diffs/approvals, or GUI is a committed product requirement |
| Concurrent task execution | A real workload requires more than one active task and local resource contention is understood |
| Dedicated background queue | Tasks must survive logoff/reboot and run unattended, or a measured queue exceeds 100 pending jobs routinely |
| Multi-user service and server database | More than one operator needs shared task ownership, access control, and concurrent collaboration |
| Provider auto-failover | Product requirements define explicit data-sharing consent and tested equivalence for fallback models |
| Remote backups | Operator requires machine-loss protection and specifies an approved encrypted destination |
| Additional provider adapters | An operator needs a provider not supported by the initial Ollama/Groq/OpenAI set |
| Workspace semantic index/vector DB | Measured repository context retrieval is too slow or insufficient with bounded file search; do not add embeddings without a demonstrated need |

## 16. Open risks

- Local Ollama performance depends on the operator’s RAM, GPU, model size, and context length; HYDRA should report model health and avoid promising response times.
- Tool calling, context limits, and output formats vary by provider/model and may change; adapters need contract tests and explicit capability reporting.
- A workspace can contain secrets or prompt injection. Secret exclusions and approval reduce risk but do not eliminate it; the operator remains responsible for selecting trusted workspaces and reviewing transmitted context.
- Approval prompts can become repetitive. Any future batching policy must preserve a clear, revocable boundary and must not weaken v1’s explicit consent rules silently.
- Same-machine daily backups do not protect against device loss or compromise. A separate protected backup target is an operator decision.
- The initial three-agent workflow adds latency and provider cost compared with a single model call; collect per-task duration and usage so the operator can decide whether the review benefit justifies it.

## 17. Glossary

- **Agent turn:** One model invocation for a specific HYDRA role.
- **State version:** A committed task checkpoint visible to later turns.
- **Tool proposal:** A structured request from an agent for HYDRA to invoke a tool.
- **Tool bus:** The only route from model proposals to local, network, or MCP capabilities.
- **MCP:** Model Context Protocol, used to connect configured external tool/data servers.

## 18. Implementation roadmap

Use [`IMPLEMENTATION_PHASES.md`](IMPLEMENTATION_PHASES.md) as the execution guide. It defines the
ordered phases, module boundaries, contracts, safety requirements, and acceptance criteria for
coding agents.
