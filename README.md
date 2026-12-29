# HYDRA

HYDRA is a local Windows CLI for orchestrating Planner, Builder, and Reviewer model roles over
versioned task state. Read [`DESIGN.MD`](DESIGN.MD) for architecture and
[`IMPLEMENTATION_PHASES.md`](IMPLEMENTATION_PHASES.md) for the agent-ready implementation roadmap.

## Phase 1: project foundation

Phase 1 provides an installable Python package, initial configuration, configuration validation,
and secure provider credential storage. Task execution arrives in Phase 3 with a scripted fake
provider; live model integrations are added in Phase 4.

## Phase 2: durable task store

Phase 2 provides the SQLite task store, versioned migrations, task lifecycle transitions, ordered
audit events, and local `hydra task` commands. Tasks and their initial state are persisted without
calling model providers or executing tools.

## Phase 3: sequential agent runtime

`hydra task run TASK_ID` and `hydra task resume TASK_ID` execute or continue Planner → Builder →
Reviewer turns against committed state versions. Phase 3 uses a clearly labeled scripted fake
provider; it makes no model/network calls and never executes tool proposals. Each completed turn,
state version, and audit record is committed transactionally. An uncommitted turn found on resume is
marked interrupted and requires operator review rather than being replayed.

## Phase 5: workspace tools and approvals

Workspace reads are bounded to the selected workspace and credential-like files are denied unless
one-use operator approval explicitly includes them. File writes use staged UTF-8 patches, a unified
diff, exact request-hash approval, current-file hash revalidation, and atomic sibling-file replace.

### Requirements

- Windows
- Python 3.12 or newer
- [uv](https://docs.astral.sh/uv/)

### Install for development

```powershell
uv sync --extra dev
```

If `uv` is not installed, use a local virtual environment with pip:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
```

### Initialize and inspect configuration

```powershell
uv run hydra init
uv run hydra config validate
uv run hydra config show
```

Phase 4 adds `hydra provider list` and `hydra provider check PROVIDER`. Ollama uses its local
OpenAI-compatible endpoint without a key; Groq and OpenAI credentials are read only from Windows
Credential Manager. Provider checks perform model discovery without sending task content.

HYDRA stores its configuration under `%LOCALAPPDATA%\HYDRA\config.toml` by default. Set
`HYDRA_CONFIG` to use another config file. Configuration never stores provider secrets.

## Task lifecycle

The first task command initializes `%LOCALAPPDATA%\HYDRA\hydra.sqlite3` and its schema.

```powershell
hydra task start --workspace C:\path\to\workspace "Describe the objective"
hydra task list
hydra task show TASK_ID
hydra task cancel TASK_ID
hydra task delete TASK_ID
hydra task run TASK_ID
hydra task resume TASK_ID
hydra approvals list
hydra approvals approve TOOL_REQUEST_ID
hydra approvals reject TOOL_REQUEST_ID
```

Task history deletion is permanent and does not change files in the selected workspace. Use
`hydra task delete --help` for the explicit `--yes` automation option. Phase 2 persists tasks but
does not call model providers or execute tools. Phase 3 `run` and `resume` use only the local
scripted fake provider.

### Store a provider credential

```powershell
uv run hydra credential set openai
uv run hydra credential set groq
uv run hydra credential delete openai
```

The credential command uses a hidden terminal prompt and Windows Credential Manager through the
Windows keyring backend. HYDRA fails closed if a secure Windows backend is not available; it does
not write secrets to config files or fall back to plaintext storage. Ollama can be used locally
without an API key.

### Current command surface

```text
hydra --help
hydra init [--force]
hydra config show
hydra config validate
hydra credential set PROVIDER
hydra credential delete PROVIDER
hydra provider list
hydra provider check PROVIDER
hydra task start --workspace PATH OBJECTIVE
hydra task list
hydra task show TASK_ID
hydra task cancel TASK_ID
hydra task delete TASK_ID
hydra task run TASK_ID
hydra task resume TASK_ID
```

Run the offline behavior checks with `python -m pytest` from the activated project environment.
