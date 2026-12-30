# Changelog

## 2026-12-30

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
