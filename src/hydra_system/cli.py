"""HYDRA Phase 1 command-line interface."""

from __future__ import annotations

import json
import sqlite3
import tomllib
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError

from hydra_system import __version__
from hydra_system.config import (
    ConfigFileExistsError,
    ProviderName,
    initialize_config,
    load_config,
)
from hydra_system.credentials import (
    CredentialStoreUnavailable,
    delete_provider_credential,
    store_provider_credential,
)
from hydra_system.domain.errors import HydraError
from hydra_system.paths import config_path
from hydra_system.services.task_service import TaskService

app = typer.Typer(
    name="hydra",
    help="Local, approval-driven multi-agent orchestration runtime.",
    no_args_is_help=True,
    pretty_exceptions_enable=False,
)
config_app = typer.Typer(help="Inspect and validate HYDRA configuration.", no_args_is_help=True)
credential_app = typer.Typer(help="Manage provider credentials securely.", no_args_is_help=True)
task_app = typer.Typer(help="Create and manage local HYDRA tasks.", no_args_is_help=True)
app.add_typer(config_app, name="config")
app.add_typer(credential_app, name="credential")
app.add_typer(task_app, name="task")


def _fail(message: str) -> None:
    typer.echo(f"Error: {message}", err=True)
    raise typer.Exit(code=1)


@app.command()
def init(
    force: Annotated[
        bool,
        typer.Option("--force", help="Replace an existing config with the default template."),
    ] = False,
) -> None:
    """Create the per-user config file; no credentials are written to it."""
    destination = config_path()
    try:
        initialize_config(destination, force=force)
    except ConfigFileExistsError:
        _fail(f"Configuration already exists at {destination}. Use --force to replace it.")
    except OSError as error:
        _fail(f"Could not create configuration at {destination}: {error}")

    typer.echo(f"Created configuration: {destination}")
    typer.echo("Set a model for each role in the config, then run 'hydra config validate'.")


@config_app.command("show")
def config_show() -> None:
    """Display validated configuration. Provider secrets are never included."""
    source = config_path()
    try:
        configuration = load_config(source)
    except FileNotFoundError:
        _fail(f"No config found at {source}. Run 'hydra init' first.")
    except (OSError, tomllib.TOMLDecodeError, ValidationError) as error:
        _fail(f"Invalid configuration at {source}: {error}")

    typer.echo(f"Config: {source}")
    typer.echo(configuration.model_dump_json(indent=2))


@config_app.command("validate")
def config_validate() -> None:
    """Validate config syntax and supported settings without contacting providers."""
    source = config_path()
    try:
        load_config(source)
    except FileNotFoundError:
        _fail(f"No config found at {source}. Run 'hydra init' first.")
    except (OSError, tomllib.TOMLDecodeError, ValidationError) as error:
        _fail(f"Invalid configuration at {source}: {error}")

    typer.echo(f"Configuration is valid: {source}")


@credential_app.command("set")
def credential_set(
    provider: Annotated[ProviderName, typer.Argument(help="Provider whose credential to store.")],
) -> None:
    """Store a provider API key using Windows Credential Manager."""
    secret = typer.prompt(
        f"Enter {provider.value} credential",
        hide_input=True,
        confirmation_prompt=True,
    )
    try:
        store_provider_credential(provider, secret)
    except (CredentialStoreUnavailable, OSError, ValueError) as error:
        _fail(str(error))
    typer.echo(f"Stored {provider.value} credential in Windows Credential Manager.")


@credential_app.command("delete")
def credential_delete(
    provider: Annotated[ProviderName, typer.Argument(help="Provider whose credential to delete.")],
) -> None:
    """Delete a provider API key from Windows Credential Manager."""
    try:
        deleted = delete_provider_credential(provider)
    except (CredentialStoreUnavailable, OSError) as error:
        _fail(str(error))

    if deleted:
        typer.echo(f"Deleted {provider.value} credential from Windows Credential Manager.")
    else:
        typer.echo(f"No stored credential found for {provider.value}.")


@task_app.command("start")
def task_start(
    objective: Annotated[str, typer.Argument(help="The operator's task objective.")],
    workspace: Annotated[
        Path,
        typer.Option("--workspace", "-w", help="Existing directory agents may work in later phases."),
    ],
) -> None:
    """Create a durable task without contacting a model provider."""
    try:
        task = TaskService().create_task(objective, workspace)
    except (HydraError, OSError, ValueError, sqlite3.Error) as error:
        _fail(str(error))
    typer.echo(f"Created task {task.id}")
    typer.echo(f"Status: {task.status.value}")
    typer.echo(f"Workspace: {task.workspace_root}")


@task_app.command("list")
def task_list(
    limit: Annotated[int, typer.Option(min=1, max=200, help="Maximum tasks to display.")] = 50,
    offset: Annotated[int, typer.Option(min=0, help="Number of tasks to skip.")] = 0,
) -> None:
    """List durable tasks, newest update first."""
    try:
        tasks = TaskService().list_tasks(limit=limit, offset=offset)
    except (HydraError, OSError, ValueError, sqlite3.Error) as error:
        _fail(str(error))
    if not tasks:
        typer.echo("No tasks found.")
        return
    typer.echo("ID                                   STATUS                 VERSION OBJECTIVE")
    for task in tasks:
        objective = " ".join(task.objective.split())
        if len(objective) > 72:
            objective = objective[:69] + "..."
        typer.echo(
            f"{task.id:<36} {task.status.value:<22} {task.current_version:>7} {objective}"
        )


@task_app.command("show")
def task_show(
    task_id: Annotated[str, typer.Argument(help="Task ID to display.")],
) -> None:
    """Show a task, its current committed state, and its ordered audit events."""
    try:
        service = TaskService()
        task = service.get_task(task_id)
        state = service.get_current_state(task_id)
        events = service.list_events(task_id)
    except (HydraError, OSError, ValueError, sqlite3.Error) as error:
        _fail(str(error))
    output = {
        "id": task.id,
        "objective": task.objective,
        "workspace_root": task.workspace_root,
        "status": task.status.value,
        "current_version": task.current_version,
        "created_at": task.created_at.isoformat(),
        "updated_at": task.updated_at.isoformat(),
        "state": {
            "version": state.version,
            "parent_version": state.parent_version,
            "summary": state.summary,
            "data": state.state,
        },
        "events": [
            {
                "id": event.id,
                "sequence": event.sequence,
                "type": event.event_type,
                "timestamp": event.timestamp.isoformat(),
                "payload": event.payload,
            }
            for event in events
        ],
    }
    typer.echo(json.dumps(output, indent=2, ensure_ascii=False))


@task_app.command("cancel")
def task_cancel(
    task_id: Annotated[str, typer.Argument(help="Task ID to cancel.")],
) -> None:
    """Cancel a task that has not reached a terminal state."""
    try:
        task = TaskService().cancel_task(task_id)
    except (HydraError, OSError, ValueError, sqlite3.Error) as error:
        _fail(str(error))
    typer.echo(f"Task {task.id} is {task.status.value}.")


@task_app.command("delete")
def task_delete(
    task_id: Annotated[str, typer.Argument(help="Task ID whose local history to delete.")],
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Skip the confirmation prompt.")] = False,
) -> None:
    """Permanently delete a task's HYDRA records; workspace files are untouched."""
    try:
        service = TaskService()
        task = service.get_task(task_id)
        if not yes:
            typer.confirm(
                f"Delete task {task.id} and its HYDRA history? Workspace files will not be changed.",
                abort=True,
            )
        deleted = service.delete_task(task.id)
    except (HydraError, OSError, ValueError, sqlite3.Error) as error:
        _fail(str(error))
    if deleted:
        typer.echo(f"Deleted task {task_id} and its HYDRA history.")
    else:
        _fail(f"Task not found: {task_id}")


@app.command()
def version() -> None:
    """Print HYDRA's installed version."""
    typer.echo(f"HYDRA {__version__}")


if __name__ == "__main__":
    app()
