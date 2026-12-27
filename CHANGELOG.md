# Changelog

## 2026-12-27

- **Phase 2 - Durable task store.** Implemented SQLite WAL connections, bounded transactions,
  versioned migrations, normalized task/state/audit repositories, task lifecycle transitions,
  duplicate-event protection, and `hydra task` create/list/show/cancel/delete commands. Review
  added WAL and audit-failure rollback regression checks.
- **Checks:** `pytest -q` passed 19 tests; Ruff passed; strict mypy passed across 22 source files;
  isolated CLI smoke passed for start/list/show/cancel/delete and missing-workspace rejection.
- **Next:** Begin Phase 3 by implementing the persisted Planner/Builder/Reviewer runtime and
  restart-safe state commits.
