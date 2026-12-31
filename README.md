# HYDRA

HYDRA is a local Windows CLI for orchestrating Planner, Builder, and Reviewer model roles over
versioned task state. Read [`DESIGN.MD`](DESIGN.MD) for architecture and
[`IMPLEMENTATION_PHASES.md`](IMPLEMENTATION_PHASES.md) for the implementation roadmap.

## Requirements

- Windows
- Python 3.12 or newer (project checks verified on Python 3.15 in `.venv`)
- [uv](https://docs.astral.sh/uv/) or standard `python -m venv` + `pip`

## Install for development

```powershell
uv sync --extra dev
```

If `uv` is not installed, use a project-local virtual environment with `pip`:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
```

Upgrade in place after pulling changes:

```powershell
python -m pip install --upgrade -e ".[dev]"
```

## Initialize and inspect configuration

```powershell
hydra init
hydra config validate
hydra config show
hydra provider list
hydra provider check ollama
```

HYDRA stores configuration under `%LOCALAPPDATA%\HYDRA\config.toml` by default (`HYDRA_CONFIG`
overrides the path). Provider secrets are never written to config files; Groq and OpenAI keys are
stored only in Windows Credential Manager via `keyring` (fail-closed if unavailable).

```powershell
hydra credential set openai
hydra credential set groq
hydra credential delete openai
```

## Task lifecycle and approvals

The first task command initializes `%LOCALAPPDATA%\HYDRA\hydra.sqlite3` (schema version 6).

```powershell
hydra task start --workspace C:\path\to\workspace "Describe the objective"
hydra task start --workspace C:\path\to\workspace --allow-shell --allow-network "Objective"
hydra task start --workspace C:\path\to\workspace --allow-hosted-providers "Objective"
hydra task tools TASK_ID --allow-shell --disable-network
hydra task consent TASK_ID --grant
hydra task list
hydra task show TASK_ID
hydra task run TASK_ID
hydra task run TASK_ID --live
hydra task resume TASK_ID --live
hydra task cancel TASK_ID
hydra task export TASK_ID --output .\task-export.json
hydra task delete TASK_ID
```

Shell (`shell.run`) and web/network (`web.fetch`) tools stay disabled for every task until
explicitly enabled for that task, and every workspace write, secret read, shell invocation, web
fetch, MCP connection, and MCP call still requires one-use exact-hash approval:

```powershell
hydra approvals list
hydra approvals approve TOOL_REQUEST_ID
hydra approvals reject TOOL_REQUEST_ID
```

Task exports carry a warning header and include state versions, turns, tool requests, approvals,
and audit events—inspect before sharing; provider credentials are never included. Task deletion
permanently removes HYDRA history and never modifies workspace files.

`hydra task run` and `hydra task resume` default to the local scripted fake provider so routine
execution makes no external calls. Pass `--live` to route each role through its configured adapter
(Ollama, Groq, or OpenAI); hosted providers require task-level consent (`--allow-hosted-providers`
or `hydra task consent TASK_ID --grant`), non-loopback Ollama endpoints require explicit
`execution.allow_non_loopback_ollama = true`, and model-emitted tool proposals are staged into the
tool bus with `awaiting_approval` status instead of being executed automatically.

## Backup, recovery, and diagnostics

```powershell
hydra backup create
hydra backup list
hydra backup restore C:\path\to\backup.sqlite3
hydra recover
hydra doctor
hydra doctor --check-providers
```

Backups use SQLite's online backup API and are written to `%LOCALAPPDATA%\HYDRA\backups\`
(separate from the live database). Same-machine backups protect against database/application issues,
not device loss—copy backups to a separate protected location if machine-loss recovery is required.
`restore` validates the backup schema and `PRAGMA integrity_check`, captures a consistent
`.pre-restore` copy of the live database, removes stale `-wal`/`-shm` sidecars, and swaps atomically.
`hydra recover` flags interrupted active tasks, stuck `running` turns, and in-flight non-idempotent
tool requests (`shell.*`, `web.*`, `mcp.*`) as needing operator review without replaying them.

Rotating local logs with centralized secret redaction are written under
`%LOCALAPPDATA%\HYDRA\logs\hydra.log`.

## Command surface

```text
hydra --help
hydra version
hydra init [--force]
hydra config show
hydra config validate
hydra credential set PROVIDER
hydra credential delete PROVIDER
hydra provider list
hydra provider check PROVIDER
hydra task start --workspace PATH [--allow-shell] [--allow-network] OBJECTIVE
hydra task tools TASK_ID [--allow-shell/--disable-shell] [--allow-network/--disable-network]
hydra task list [--limit N] [--offset N]
hydra task show TASK_ID
hydra task run TASK_ID [--workspace PATH]
hydra task resume TASK_ID [--workspace PATH]
hydra task cancel TASK_ID
hydra task export TASK_ID --output FILE
hydra task delete TASK_ID [--yes]
hydra approvals list
hydra approvals approve TOOL_REQUEST_ID
hydra approvals reject TOOL_REQUEST_ID
hydra backup create
hydra backup list
hydra backup restore BACKUP_FILE
hydra recover
hydra doctor [--check-providers]
```

## Verification

Run the offline checks from the project-local virtual environment:

```powershell
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\ruff.exe check src tests
.venv\Scripts\mypy.exe src
.venv\Scripts\python.exe -m build
```
