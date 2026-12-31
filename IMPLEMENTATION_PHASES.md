# HYDRA Implementation Roadmap

**Status:** Implementation guide  
**Audience:** Coding agents and maintainers  
**Source of truth:** [`DESIGN.MD`](DESIGN.MD)

This document turns the system design into an ordered implementation plan. Work one phase at a time.
Do not begin a later phase until the current phase's acceptance criteria pass and its files are
reviewable. If the repository has changed since the previous phase, inspect `git status`, read
`AGENTS.md`, this roadmap, and the relevant design sections before editing. Do not alter the
neighboring `ARTEX/` project.

## Project-wide implementation rules

- Keep the runtime a local, single-operator Windows CLI. Use the existing Python `src/` layout,
  Pydantic configuration, Typer CLI, and standard-library `sqlite3` unless a concrete requirement
  justifies a change.
- Use small domain types and module boundaries: CLI parsing, orchestration, provider adapters, tool
  policy, persistence, and Windows credential access must not be mixed into one module.
- Keep public/internal contracts explicit and typed. Validate untrusted input at module boundaries.
- Never put credentials in TOML, command arguments, exceptions shown to the user, event payloads,
  task exports, or logs. Never send local task content to a hosted provider without task-level
  operator consent. Never silently fail over between providers.
- Model output, workspace content, web results, and MCP responses are untrusted. Only the tool bus
  may invoke tools; a model's text is never executable by itself.
- Use transactions for related SQLite changes, unique constraints for idempotency, bounded retries
  for network calls, and explicit timeouts/output limits for subprocesses and HTTP responses.
- Each phase adds or updates focused behavior checks. Use mock providers and fake tools for normal
  verification; live credentials and real destructive actions are not required for routine checks.
- Keep README and `DESIGN.MD` aligned with shipped behavior. Update this roadmap's phase status only
  after acceptance is complete.

## Phase sequence

| Phase | Outcome | Depends on | Status |
|---|---|---|---|
| 1. Project foundation | Installable CLI, typed config, secure credential boundary | None | **Implemented** |
| 2. Durable task store | SQLite schema, migrations, repositories, task lifecycle | Phase 1 | **Implemented** |
| 3. Sequential agent runtime | Persisted Planner/Builder/Reviewer loop and recovery points | Phase 2 | **Implemented** |
| 4. Model providers | Ollama, Groq, and OpenAI adapters with per-role routing | Phase 3 | **Implemented** |
| 5. Workspace tools and approvals | Safe reads, staged edits, durable approval decisions | Phase 4 | **Implemented** |
| 6. Shell and web tools | Explicitly approved, bounded local commands and HTTP reads | Phase 5 | **Implemented** |
| 7. MCP integrations | Configured stdio and Streamable HTTP MCP clients behind policy | Phase 5 | **Implemented** |
| 8. Recovery and release hardening | Backups, diagnostics, packaging, integrated acceptance | Phases 2–7 | **Implemented** |

Phases 6 and 7 may be developed independently after Phase 5, but both must pass before Phase 8.

## Phase 1 — Project foundation (implemented)

### Delivered

- Installable `hydra-orchestration` package using Hatchling and a `src/hydra_system/` package.
- `hydra` CLI entry point and `python -m hydra_system` entry point.
- Per-user config path (`%LOCALAPPDATA%\\HYDRA\\config.toml`) with `HYDRA_CONFIG` override.
- Strict Pydantic TOML schema for Ollama, Groq, OpenAI, the three roles, and execution defaults.
- Atomic config initialization; config display/validation; version and credential commands.
- Windows Credential Manager adapter via keyring, with fail-closed backend validation.
- Local-environment setup, `.gitignore`, and agent notes.

### Existing implementation files

`pyproject.toml`, `README.md`, `AGENTS.md`, and `src/hydra_system/{cli,config,credentials,paths}.py`.
Preserve these entry points and extend the models rather than creating duplicate config or CLI
systems. Add regression coverage for this behavior as future phases establish the test layout.

### Completion evidence

Editable installation, CLI help/init/config/version smoke checks, Ruff, and strict mypy passed for
the current scaffold. Do not mark this phase incomplete merely because future task/provider commands
are not present yet.

## Phase 2 — Durable task store and task lifecycle

**Status: Implemented**

### Goal

Make tasks, state versions, and audit events survive process restarts before connecting any models.

### Implement

1. Add `storage/database.py` to resolve the database to `data_directory()/hydra.sqlite3`, open a
   connection with `foreign_keys=ON`, WAL mode, and a bounded busy timeout, and provide a transaction
   context manager. Never place the database in the selected workspace.
2. Establish `tests/` with pytest and add pytest to the development dependency group. Keep unit tests
   offline; use temporary SQLite files and fake clocks/IDs where deterministic behavior matters.
3. Add `storage/migrations.py` with ordered SQL migrations tracked by `PRAGMA user_version`. A fresh
   install creates the schema; an upgrade applies each pending migration in one transaction and
   refuses a database version newer than the running application.
4. Create these normalized records with text UUIDs and UTC ISO-8601 timestamps:

   | Table | Required data and constraints |
   |---|---|
   | `tasks` | `id` primary key, objective, canonical workspace root, status, current version, created/updated timestamps |
   | `state_versions` | task ID, positive version, parent version, summary, serialized state; primary key `(task_id, version)` |
   | `audit_events` | event ID primary key, task ID, per-task sequence, type, timestamp, JSON payload; unique `(task_id, sequence)` |

   Add foreign keys with cascade deletion for task-owned history, plus an index on
   `(task_id, sequence)`. Use JSON text for event payloads and validate payloads at Python boundaries.
5. Add domain types in `domain/`: `TaskStatus` (`created`, `running`, `awaiting_approval`,
   `needs_operator_review`, `completed`, `failed`, `cancelled`), `Task`, `StateVersion`, and `AuditEvent`. Keep DB row
   conversion inside repository modules.
6. Add `storage/task_repository.py`, `storage/state_repository.py`, and
   `storage/event_repository.py` with row conversion kept inside repositories. Event appends must
   allocate a per-task sequence and insert atomically; repeated event IDs with identical content
   return the existing event, while reuse with different content raises a typed error.
7. Add `hydra task start|list|show|cancel|delete` CLI commands. `start` requires a non-empty
   objective and an existing workspace directory, canonicalizes the path, and creates the task and
   initial state version in one transaction. Do not call providers in this phase.

### Acceptance criteria

- Fresh and upgraded databases have the expected schema; a future schema version produces a clear
  actionable error without modifying the database.
- Task creation, event append, and initial state creation are atomic: injected failure rolls back all
  related writes.
- Task history is ordered by sequence, and duplicate event IDs cannot duplicate history.
- `task list/show/cancel/delete` operate only on HYDRA records. Deletion removes the task's owned
  records and never touches workspace files.
- Invalid/empty objectives, missing workspaces, and non-directory workspace paths are rejected.
- Data paths remain under HYDRA's per-user data directory; no task DB appears in ARTEX or a project
  workspace.

## Phase 3 — Sequential Planner/Builder/Reviewer runtime

**Status: Implemented**

### Goal

Implement the shared synchronous workflow with deterministic state commits and restart-safe turns,
using a fake provider until Phase 4.

### Implement

1. Add `domain/agents.py` with `AgentRole` (`planner`, `builder`, `reviewer`), `AgentTurn`,
   `GenerationRequest`, `GenerationResult`, `UsageRecord`, `TurnStatus`, and `ReviewDecision`.
   Results carry role/provider/model identifiers, text, structured tool proposals (initially empty),
   usage when available, and a normalized error/finish status.
2. Define a typed `ModelProvider` protocol in `providers/protocol.py` with a single `generate(request)`
   operation plus `health_check()` and `list_models()` where the provider supports discovery. Do not
   import provider SDK classes into domain or orchestration modules.
3. Add `orchestration/prompts.py` for one role prompt per role. Prompts must define each role's
   responsibility, bound it to the task objective, label retrieved content as untrusted, and instruct
   it to return a clear result. Keep prompts in version-controlled text/code, not scattered CLI
   strings.
4. Add `orchestration/runner.py` as the only workflow coordinator. It loads the current state,
   requests Planner, Builder, Reviewer in that order, records each turn, and commits each completed
   turn as a new `StateVersion` plus `AuditEvent` in one database transaction. Agents receive
   immutable serialized snapshots and cannot write directly to SQLite.
5. Persist `agent_turns` with ID, task ID, state version, round, role, provider, model, start/end
   timestamps, status, input/output references, usage, and normalized error code. Add unique
   constraints for `(task_id, round, role)` and turn ID.
6. Apply `max_review_rounds` from config (default 3). Reviewer acceptance completes the task;
   revision continues to the next round; max-round exhaustion stops with a `needs_operator_review`
   result/status rather than claiming success. Persist cancellation and failure transitions.
7. Wire `hydra task run TASK_ID` and `hydra task resume TASK_ID`. Use an in-memory scripted fake
   `ModelProvider` in tests/verification so the loop can be checked without network or credentials.

### Acceptance criteria

- The persisted order is Planner → Builder → Reviewer for every round, with one committed state
  version visible to each subsequent turn.
- Reviewer accept completes the task; revision starts a new round; round cap, cancellation, provider
  exception, and interrupted turn all leave an explicit recoverable status.
- A process restart resumes only from the latest committed turn and does not duplicate it.
- No tools are executed in this phase, regardless of text emitted by a fake model.
- CLI output shows task/round/role/status and redacts full prompts by default.

### Delivered and completion evidence

- Added immutable agent request/result/turn types, a typed provider protocol, role prompts, and a
  deterministic scripted fake provider. Phase 3 does not contact a live model or execute tools.
- Added the `agent_turns` schema migration and repository with unique task/round/role turns,
  state-version references, result/usage storage, and normalized failure states.
- Added the sequential runner and `hydra task run|resume`; each completed turn, state version,
  task version advance, and audit event commit atomically. Interrupted turns are not replayed;
  explicit resume after review starts a new round when the configured cap allows it.
- **Checks:** 29 offline tests passed, including accept/revision/cap, cancellation, provider failure,
  interruption/recovery, atomic rollback, and CLI prompt-redaction checks. Ruff and strict mypy
  passed; task command help was verified.

## Phase 4 — Ollama, Groq, and OpenAI model providers

### Goal

Replace the fake provider with three adapters that share HYDRA types while preserving provider and
model differences.

### Implement

1. Add `httpx` as a runtime dependency and `providers/http.py` for a reusable synchronous HTTP
   transport with connect/read timeouts, TLS verification, response-size limits, redacted request
   logging, and bounded retries only for safe generation requests. The CLI remains synchronous in
   v1; do not add an async runtime solely for the providers.
2. Implement `providers/ollama.py`, `providers/groq.py`, and `providers/openai.py`. Use the
   `/v1/chat/completions` request family for the initial shared text/tool interface, configured by
   each provider's base URL. Keep provider-specific request construction and response parsing in its
   adapter; send only parameters known to work for that provider/model. Ollama supports a subset of
   OpenAI's API, and Groq compatibility is partial, so do not treat a shared endpoint as identical
   capability. See [Ollama compatibility](https://github.com/ollama/ollama/blob/main/docs/api/openai-compatibility.mdx),
   [Groq compatibility](https://console.groq.com/docs/openai), and the [OpenAI Chat Completions
   reference](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create).
3. Add a provider registry keyed by `ProviderName`; add config checks for each role's provider/model
   pair. Empty models remain acceptable for `hydra init`, but `task run` must fail preflight with an
   exact role/provider setting to fix.
4. Retrieve Groq/OpenAI keys only through `get_provider_credential()`. Ollama local calls require no
   key by default. Never include Authorization headers, keys, raw request headers, or secret-bearing
   URL fields in logs/errors.
5. Add `hydra provider list|check PROVIDER`. `check` validates configuration, credential presence
   (without displaying it), and connectivity. It must not submit task content. A model discovery
   request may be used if supported; otherwise accept the configured model ID and report that it was
   not verified.
6. Add explicit capability metadata to normalized provider configuration/results for streaming,
   structured output, and tool calls. Treat missing capability information as unsupported. A model
   that returns malformed or unsupported tool calls produces a clear error; never parse free text as
   executable instructions.
7. Before a task uses any hosted provider, require and persist task-level operator consent. If a task
   was configured for Ollama and a later step changes to Groq/OpenAI, pause before sending any task
   content. Never auto-failover to another provider.

### Acceptance criteria

- Mocked contract scenarios cover success, usage, authentication failure, rate limit, timeout,
  unavailable model, malformed JSON, context-limit error, and unsupported capability for each
  adapter.
- Per-role provider/model routing works independently; same provider/model reuse is allowed.
- Provider errors normalize to stable HYDRA error codes while retaining safe diagnostic context.
- Hosted consent is required before the first hosted request, persists across resume, and cannot be
  bypassed by a model response or retry.
- Local Ollama endpoint checks default to loopback and warn/require explicit configuration for a
  non-loopback endpoint.
- No test needs a live API key or real provider call.

### Delivered and completion evidence

- Added `httpx` and a synchronous bounded transport with TLS verification, response-size limits,
  redacted errors, and bounded retry handling for transient responses.
- Added Ollama, Groq, and OpenAI adapters, normalized chat-completion parsing, usage accounting,
  strict reviewer markers, explicit unsupported capabilities, and a provider registry.
- Added `hydra provider list` and `hydra provider check PROVIDER`; checks use model discovery and
  never submit task content or print credentials.
- **Checks:** 31 offline tests passed; Ruff and strict mypy passed. Hosted-provider consent and
  task routing are completed in the Phase 5 approval integration before live task execution.

## Phase 5 — Workspace tools, tool bus, and approval records

**Status: Implemented**

### Goal

Allow bounded workspace inspection and reviewed file edits without giving models direct filesystem
write access.

### Implement

1. Add `tools/protocol.py` with `Tool`, `ToolRequest`, `ToolResult`, `RiskClass`, and `ToolError`.
   Add `tools/bus.py` as the single invocation point: validate arguments, authorize, request approval
   when required, execute an adapter, persist outcome, and return a bounded result.
2. Add `tools/workspace.py`. Implement `workspace.list`, `workspace.stat`, and `workspace.read` for
   the selected workspace. Canonicalize paths, reject traversal and symlink/junction escapes, reject
   directories where a file is required, and enforce configurable byte/output limits.
3. Exclude common credentials/secrets (`.env*`, private keys, credential stores, cloud credential
   files, and known token files) from model reads by default. Support explicit, one-use operator
   inclusion; record the inclusion decision without copying the secret into general logs.
4. Implement a staged file-change format containing canonical path, expected original SHA-256,
   operation, and replacement bytes/text. Restrict text edits to valid UTF-8 in v1; reject binary or
   undecodable content with a clear message. Display a unified diff before asking for approval.
5. Add `tool_requests` and `approvals` tables with task ID, turn ID, tool name, validated arguments,
   canonical argument hash, risk, status, creation/expiry, decision time, operator decision, and
   result reference. Bind approval to the exact canonical request hash; it is one-use and invalidated
   if the request or expected file hash changes.
6. Apply approved changes by verifying the current file hash, writing a temporary sibling file,
   flushing it, and atomically replacing the target where the platform supports it. Re-check the
   canonical path immediately before write. Record before/after hashes and outcome.
7. Add `hydra approvals list|approve|reject` and `hydra task run --workspace PATH` integration.
   Pending approvals pause the task durably; resume re-displays the exact pending operation.

### Acceptance criteria

- Reads are limited to the selected workspace; traversal, symlink escape, and junction escape
  attempts are denied on Windows.
- Secret-pattern files are not included by default; explicit inclusion requires a visible decision.
- Writes never happen before approval. Rejection/cancellation leaves the target unchanged.
- Changed files invalidate a previously approved patch; approval cannot be replayed for a new
  argument hash or another task.
- A crash before apply leaves the original file intact; a crash after atomic replace is reconciled
  from recorded hashes without blindly reapplying.
- Model-produced file content is treated as data and cannot invoke shell, network, or MCP operations.

### Delivered and completion evidence

- Added typed workspace tool and approval contracts, plus a single tool bus that canonicalizes
  arguments, binds approvals to request hashes, persists outcomes, and consumes approvals once.
- Added workspace list/stat/read, traversal and secret protections, unified staged diffs, and
  atomic UTF-8 file replacement with current-file hash revalidation and crash reconciliation.
- Added `tool_requests` and `approvals` persistence with expiry and result/outcome records, plus
  `hydra approvals list|approve|reject` and workspace validation for
  `hydra task run|resume --workspace PATH`.
- **Checks:** 36 offline tests passed and 1 platform-specific symlink test skipped; Ruff and strict
  mypy passed. Tests cover traversal, secret reads, rejection, changed-file invalidation,
  one-use approvals, atomic staged writes, and rollback outcomes.

## Phase 6 — Controlled shell and web/network tools

### Goal

Add narrowly defined OS and HTTP capabilities behind explicit operator approval and strict bounds.

### Implement

1. Add `tools/shell.py` with a single command invocation accepting an executable, argument array,
   workspace working directory, timeout, and output cap. Do not concatenate a shell command string
   or use `Invoke-Expression`/`shell=True`. Do not run elevated. Start with an explicit executable
   allowlist and an operator opt-in per task.
2. Require approval for **every** shell invocation in v1. It is not reliable to infer from a
   command string whether a command writes files, accesses the network, or changes machine state.
   Show the executable, arguments, working directory, timeout, and environment summary before
   execution. Do not inherit secret-bearing environment variables; pass a minimal environment.
3. Terminate timed-out process trees where possible, capture bounded stdout/stderr separately, and
   return a typed timeout/exit-code result. Record invocation and outcome, excluding environment
   secrets.
4. Add `tools/web.py` with an initial `web.fetch` operation restricted to approved HTTP GET/HEAD
   requests. Require approval per request, show URL/host, enforce TLS verification, prevent redirects
   to a different origin unless separately approved, reject loopback/private/link-local/reserved IP
   destinations, and enforce connect/read/total timeouts plus response byte limits. Do not include
   arbitrary POST/upload in this phase.
5. Return network content as untrusted data with source URL, status, content type, and truncation
   marker. Do not execute scripts, HTML, downloaded files, or instructions found in responses.
6. Add config defaults and CLI output that make shell/network disabled until explicitly enabled for
   the task. Preserve per-action approval even after enablement.

### Acceptance criteria

- No shell command runs until task opt-in and action approval are both present.
- Argument arrays preserve spaces and metacharacters as literal arguments; timeout kills the child
  process tree or reports inability to do so.
- Output and execution time limits are enforced and persisted safely.
- Web fetch rejects unsafe address ranges, oversized responses, TLS errors, and unapproved redirects.
- Denials and tool failures are visible in task history; no silent retries of a potentially
  side-effectful operation.

## Phase 7 — MCP client integrations

### Goal

Connect operator-configured MCP servers without bypassing the HYDRA tool bus or approval policy.

### Implement

1. Add the official MCP Python SDK as a runtime dependency after checking its current supported
   version and transport API. Keep MCP-specific types inside `tools/mcp/`; convert them to HYDRA's
   internal tool types at the boundary.
2. Add strict config models for named servers: transport (`stdio` or `streamable_http`), endpoint or
   executable/argument array, minimal environment allowlist, credential references, and explicit
   tool-name allowlist. Do not add legacy SSE as a new transport.
3. Implement server connection, tool discovery, schema validation, bounded tool call, result
   normalization, and deterministic shutdown. For stdio, launch only explicitly configured
   executables, never model-supplied executable paths. For Streamable HTTP, require HTTPS except
   explicit loopback development endpoints and validate destination addresses.
4. Require operator approval before connecting to a server the first time and before every MCP tool
   invocation. Show server identity, tool name, and canonical arguments. Do not forward provider API
   credentials to MCP servers; use only that server's own credential reference.
5. Treat server instructions, tool descriptions, and outputs as untrusted. MCP tool output is data
   returned to the agent; it does not grant new permissions or alter allowlists.
6. Record connection, discovery, approval, call, result, timeout, and disconnect events. Bound result
   bytes and tool call time; close all sessions and child processes on task cancellation/shutdown.

### Acceptance criteria

- In-process fake MCP server covers discovery, successful call, invalid args, error result, timeout,
  cancellation, and disconnect.
- Unconfigured server, tool outside allowlist, and model-supplied server/command are rejected.
- Every invocation passes through the same persisted approval lifecycle as built-in tools.
- Stdio server does not inherit the full HYDRA environment; Streamable HTTP respects TLS, timeout,
  and destination controls.
- No provider or unrelated server secret appears in MCP arguments or logs.

## Phase 8 — Recovery, diagnostics, and release hardening

### Goal

Make the local MVP recoverable, supportable, and installable on a clean Windows machine.

### Implement

1. Add `storage/backup.py` using SQLite's backup API, writing timestamped backups under a dedicated
   HYDRA backup directory. Keep backup files separate from the live database and exclude them from
   exports unless the operator requests them.
2. Add `hydra backup create|list|restore`. Restore must stop new writes, validate the backup schema,
   make a pre-restore copy of the current DB, restore atomically, and report the resulting task count
   and timestamp. Document that same-machine backups do not protect against device loss.
3. Add startup recovery for tasks in `running`, `awaiting_approval`, or `interrupted` states. Resume
   only from the last committed turn/state version. Reconcile pending/finished tool requests before
   offering resume; never replay unknown shell/network/MCP outcomes automatically.
4. Add structured local logs with task/turn/tool/provider correlation IDs, rotation, and a centralized
   redaction filter. Keep full task content only in the task store according to retention settings.
   Add `hydra doctor` for DB path/schema, backup age, config validity, Windows credential backend,
   configured provider reachability, and pending approvals; provider checks send no task context.
5. Complete task history export/delete and credential cleanup. Exports must clearly warn that they
   contain prompts/tool outputs; never include API keys. Deletion hard-deletes task-owned history
   using the schema's foreign keys.
6. Build the wheel/sdist, verify installation in a clean project-local environment, document supported
   Windows/Python versions, and provide copy/paste install/upgrade/recovery instructions. Add CI for
   lint, strict typing, behavior tests, package build, and dependency audit when the repository's
   CI ownership is decided.
7. Run an end-to-end acceptance scenario with fake providers and fake tools: task start, three roles,
   approved staged edit, reviewer acceptance, cancellation/restart, backup/restore, and task deletion.
   Live provider checks remain optional and must be operator-triggered.

### Acceptance criteria

- Daily backup and restore meet the design targets: 24-hour RPO and 30-minute RTO on the supported
  local workload; restore steps are documented and verified.
- Restart leaves no task falsely marked successful and no consequential action silently replayed.
- Logs and export do not contain provider secrets; task deletion removes all task-owned records.
- A clean Windows environment can install and use CLI/config/credential functions without importing
  the neighboring ARTEX repository.
- Ruff, strict type checks, behavior tests, package build, dependency audit, and end-to-end acceptance
  pass before declaring the MVP complete.

## Agent handoff checklist

Before finishing any phase, the agent must report:

1. Which phase was completed and which acceptance criteria were met.
2. Files/modules added or changed and any public contract changes.
3. Commands/checks run and results; explicitly state when a check was not run.
4. Remaining defects or design deviations, with the next concrete implementation item.
5. Confirmation that secrets were not used or exposed and that `git status` contains only intended
   HYDRA changes.

Do not claim a phase complete when core behavior is only stubbed. If a required provider/model/tool
capability cannot be implemented safely, return a typed unsupported-capability error and document
the limitation rather than adding an automatic fallback.

## Reference skills and API documentation

- [Designing New Systems](https://github.com/GcdZ03/system-design-skill/blob/main/skills/designing-new-systems/SKILL.md)
- [Python project bootstrap](https://github.com/tiran/agent-skills/blob/main/skills/bootstrap-python-project/SKILL.md)
- [Software Design](https://github.com/lukeramsden/software-design-agent-skill/blob/main/skills/software-design/SKILL.md)
- [Engineering Best Practices](https://github.com/skylarng89/engineering-best-practices-skill/blob/main/SKILL.md)
- [MCP Python SDK client transports](https://github.com/modelcontextprotocol/python-sdk/blob/main/docs/client/transports.md)
