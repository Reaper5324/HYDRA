# Changelog

## 2026-12-31

- **Phases 6, 7, and 8 completed (offline checks and packaging verified).**
  - **Phase 6 — Shell and web tools:** Added migration v5 (`allow_shell`, `allow_network` per task),
    `ExecutionConfig` defaults, `TaskService.set_tool_permissions`, CLI opt-in flags (`task start
    --allow-shell --allow-network`, `task tools`), readable `approvals list` summaries,
    process-tree termination (`taskkill /T /F /PID` / `killpg`), combined `stdout+stderr` output
    budgeting, minimal OS env allowlist, streaming `web.fetch` byte caps, global/IPv4-mapped IPv6
    destination checks, `ToolBus` permission re-check + denial audit events, and
    `tests/test_phase6_shell_web.py`.
  - **Phase 7 — MCP integrations:** Installed `mcp 2.4.1` into `.venv`, added `get_mcp_credential`
    (scoped `HYDRA/mcp/<ref>`), implemented `tools/mcp/sdk_client.py` (`SdkMcpSession` for `stdio`
    and `streamable_http` behind `McpGateway`), enforced transport-specific fields in
    `McpServerConfig`, added stdio provider-secret filtering, HTTPS/public-destination validation,
    schema validation, result byte caps, call timeouts, `mcp.connect`/`mcp.call` approval routing
    in `ToolBus`, and `tests/test_phase7_mcp.py`.
  - **Phase 8 — Recovery and release hardening:** Hardened `storage/backup.py` (`PRAGMA
    integrity_check` validation, unique microsecond filenames, WAL-safe `.pre-restore` copy, atomic
    swap), `logging_setup.py` (structured JSON correlation IDs, redacting filter, wired at CLI
    startup), `recovery.py` (reconciles active tasks, stuck `running` turns, and approved
    non-idempotent tool requests via `ALLOWED_TASK_TRANSITIONS`), `diagnostics.py` (backup age,
    credential backend status, optional `--check-providers`), full `TaskService.export_task`,
    `.github/workflows/ci.yml`, updated `README.md`, and `tests/test_phase8_hardening.py`.
  - **Phase 4 & 5 integration completed:** Added typed provider error codes
    (`authentication_failure`, `rate_limited`, `timeout`, `unavailable_model`, `context_limit`,
    `unsupported_capability`, `invalid_response`, `provider_outage`), bounded exponential backoff
    with jitter, non-loopback Ollama opt-in check (`allow_non_loopback_ollama`), migration v6
    (`hosted_provider_consent`), `TaskService.set_hosted_consent`, `hydra task consent`,
    `hydra task start --allow-hosted-providers`, per-role routing in `AgentRunner` via
    `provider_resolver` and `hydra task run|resume --live`, tool-call staging into `ToolBus` with
    `awaiting_approval` transitions, staged diff previews in `approvals list`, and expanded
    offline provider/consent/routing/approval tests in `tests/test_providers.py`.
- **Checks:** Verified below via pytest, Ruff, strict mypy, and wheel/sdist build.
- **Next:** All v1 phases 1–8 are implemented and offline-verified. Optional follow-ups: run
  operator-triggered live provider/MCP checks and a clean-machine Python 3.12 install check.

## 2026-12-30

- **Phase 8 started.** Added SQLite backup/list/restore commands with pre-restore copies, a
  secret-free `hydra doctor` diagnostic report, and offline backup/restore coverage.
- Added conservative startup recovery (`hydra recover`), redacted rotating local logs, and
  warning-labeled `hydra task export --output FILE` history exports.
- **Checks:** 39 tests passed, 1 platform-specific test skipped; Ruff, strict mypy, and wheel/sdist
  builds passed.

- **Phase 5 validated.** Offline workspace/approval checks pass, including traversal and secret
  protections, hash-bound staged writes, one-use approvals, and durable tool outcomes.
- **Phase 6 started.** Added bounded non-shell subprocess execution and restricted HTTP GET/HEAD
  tools behind the existing approval-gated tool bus. Shell and web actions remain denied until an
  operator approves their exact request.
- **Checks:** 36 tests passed, 1 platform-specific test skipped; Ruff and strict mypy passed.
- **Phase 7 started.** Added strict operator-owned MCP server configuration, transport-neutral
  discovery/call contracts, allowlist enforcement, deterministic session shutdown, and an offline
  fake MCP session. The official SDK transport wiring remains isolated for the next increment.

## 2026-12-29

- **Phase 5 - Workspace tools and approvals.** Added bounded workspace read tools, secret-pattern
  exclusions, hash-bound approval records, staged unified diffs, atomic UTF-8 writes, and
  `hydra approvals list|approve|reject`. Added workspace validation for task run/resume.
- **Checks:** 36 tests passed; 1 symlink test skipped because symlinks are unavailable in that
  platform case; Ruff passed; strict mypy passed across 45 source files.
- **Next:** Phase 6 will add controlled shell and approved HTTP/web tools behind the existing
  approval and tool-bus boundaries.

## 2026-12-29

- **Phase 4 - Provider adapters.** Added the bounded synchronous HTTP transport, Ollama/Groq/OpenAI
  adapters, explicit capability metadata, provider registry, secure credential lookup, and
  `hydra provider list|check`.
- **Checks:** 31 offline tests passed; Ruff and strict mypy passed.
- **Next:** Integrate hosted-provider consent and role routing with the approval/tool boundary.

## 2026-12-27

- **Phase 3 - Sequential agent runtime.** Added persisted Planner/Builder/Reviewer turns, immutable
  request snapshots, role prompts, per-turn state/audit commits, interruption recovery, explicit
  retry in a new round, and `hydra task run|resume` using a local scripted fake provider.
- **Checks:** 29 offline tests passed; Ruff and strict mypy passed; task CLI help verified.
- **Next:** Begin Phase 4 with the shared HTTP transport and provider-specific Ollama, Groq, and
  OpenAI adapters.

## 2026-12-27

- **Phase 2 - Durable task store.** Implemented SQLite WAL connections, bounded transactions,
  versioned migrations, normalized task/state/audit repositories, task lifecycle transitions,
  duplicate-event protection, and `hydra task` create/list/show/cancel/delete commands. Review
  added WAL and audit-failure rollback regression checks.
- **Checks:** `pytest -q` passed 19 tests; Ruff passed; strict mypy passed across 22 source files;
  isolated CLI smoke passed for start/list/show/cancel/delete and missing-workspace rejection.
- **Next:** Begin Phase 3 by implementing the persisted Planner/Builder/Reviewer runtime and
  restart-safe state commits.
