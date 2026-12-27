# HYDRA

HYDRA is a local Windows CLI for orchestrating Planner, Builder, and Reviewer model roles over
versioned task state. Read [`DESIGN.MD`](DESIGN.MD) for architecture and
[`IMPLEMENTATION_PHASES.md`](IMPLEMENTATION_PHASES.md) for the agent-ready implementation roadmap.

## Phase 1: project foundation

Phase 1 provides an installable Python package, initial configuration, configuration validation,
and secure provider credential storage. Task execution and provider calls are added in later phases.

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

HYDRA stores its configuration under `%LOCALAPPDATA%\HYDRA\config.toml` by default. Set
`HYDRA_CONFIG` to use another config file. Configuration never stores provider secrets.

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
```
