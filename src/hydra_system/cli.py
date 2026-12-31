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
    HydraConfig,
    ProviderName,
    initialize_config,
    load_config,
)
from hydra_system.credentials import (
    CredentialStoreUnavailable,
    delete_provider_credential,
    store_provider_credential,
)
from hydra_system.diagnostics import collect_diagnostics
from hydra_system.domain.errors import HydraError
from hydra_system.logging_setup import configure_logging
from hydra_system.orchestration.runner import AgentRunner
from hydra_system.paths import config_path
from hydra_system.providers.fake import ScriptedFakeProvider
from hydra_system.providers.registry import provider_for_config, provider_for_role
from hydra_system.recovery import recover_tasks
from hydra_system.services.task_service import TaskService
from hydra_system.storage.backup import create_backup, list_backups, restore_backup
from hydra_system.tools.bus import ToolBus
from hydra_system.tools.protocol import ToolError
from hydra_system.tools.workspace import WorkspaceTools

app = typer.Typer(
    name="hydra",
    help="Local, approval-driven multi-agent orchestration runtime.",
    no_args_is_help=True,
    pretty_exceptions_enable=False,
)
config_app = typer.Typer(help="Inspect and validate HYDRA configuration.", no_args_is_help=True)
credential_app = typer.Typer(help="Manage provider credentials securely.", no_args_is_help=True)
task_app = typer.Typer(help="Create and manage local HYDRA tasks.", no_args_is_help=True)
provider_app = typer.Typer(help="Inspect configured model providers.", no_args_is_help=True)
approval_app = typer.Typer(help="Review pending tool requests.", no_args_is_help=True)
backup_app = typer.Typer(help="Create and restore local HYDRA backups.", no_args_is_help=True)
app.add_typer(config_app, name="config")
app.add_typer(credential_app, name="credential")
app.add_typer(task_app, name="task")
app.add_typer(provider_app, name="provider")
app.add_typer(approval_app, name="approvals")
app.add_typer(backup_app, name="backup")


def _fail(message: str) -> None:
    typer.echo(f"Error: {message}", err=True)
    raise typer.Exit(code=1)


@backup_app.command("create")
def backup_create() -> None:
    """Create a timestamped SQLite backup outside the live database path."""
    try:
        destination = create_backup()
    except (OSError, sqlite3.Error) as error:
        _fail(str(error))
    typer.echo(f"Created backup: {destination}")


@backup_app.command("list")
def backup_list() -> None:
    """List available local HYDRA backups."""
    backups = list_backups()
    if not backups:
        typer.echo("No backups found.")
        return
    for backup in backups:
        typer.echo(str(backup))


@backup_app.command("restore")
def backup_restore(backup: Annotated[Path, typer.Argument(help="Backup SQLite file to restore.")]) -> None:
    """Restore a validated backup and retain a pre-restore copy of the live database."""
    try:
        destination, count = restore_backup(backup)
    except (OSError, ValueError, sqlite3.Error) as error:
        _fail(str(error))
    typer.echo(f"Restored {destination}; tasks: {count}")


@app.callback()
def _main_callback() -> None:
    """Initialize redacted local logging for HYDRA CLI invocations."""
    configure_logging()


@app.command("doctor")
def doctor(
    check_providers: Annotated[
        bool,
        typer.Option("--check-providers", help="Probe configured provider health without task content."),
    ] = False,
) -> None:
    """Show secret-free local database, config, backup, credential, and approval diagnostics."""
    typer.echo(json.dumps(collect_diagnostics(check_providers=check_providers), indent=2))


@app.command("recover")
def recover() -> None:
    """Mark active tasks/turns/unknown tool requests for operator review without replaying."""
    try:
        report = recover_tasks()
    except (OSError, sqlite3.Error, ValueError) as error:
        _fail(str(error))
    typer.echo(
        f"Marked {len(report.tasks_flagged)} task(s), "
        f"{len(report.turns_interrupted)} turn(s), and "
        f"{len(report.tool_requests_flagged)} tool request(s) for operator review."
    )


@task_app.command("export")
def task_export(
    task_id: Annotated[str, typer.Argument(help="Task ID to export.")],
    output: Annotated[Path, typer.Option("--output", "-o", help="Destination JSON file.")],
) -> None:
    """Export task history; output may contain prompts and tool results but never credentials."""
    try:
        payload = TaskService().export_task(task_id)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    except (HydraError, OSError, ValueError, sqlite3.Error) as error:
        _fail(str(error))
    typer.echo(f"Exported task {task_id} to {output}")


@approval_app.command("list")
def approval_list() -> None:
    """List pending tool requests without executing them."""
    try:
        requests = ToolBus().pending()
    except (ToolError, OSError, sqlite3.Error) as error:
        _fail(str(error))
    if not requests:
        typer.echo("No pending approvals.")
        return
    for request in requests:
        typer.echo(
            f"{request.id} task={request.task_id} tool={request.tool_name} "
            f"risk={request.risk.value} hash={request.argument_hash}"
        )
        if request.tool_name == "shell.run":
            typer.echo(
                f"  executable={request.arguments.get('executable')} "
                f"args={request.arguments.get('arguments', [])} "
                f"cwd={request.arguments.get('cwd', '.')} "
                f"timeout={request.arguments.get('timeout_seconds', 30.0)}s "
                f"output_limit={request.arguments.get('output_limit', 100_000)}"
            )
            typer.echo("  env=minimal (PATH, SystemRoot, WINDIR, PATHEXT, TEMP, TMP only)")
        elif request.tool_name == "web.fetch":
            typer.echo(
                f"  method={str(request.arguments.get('method', 'GET')).upper()} "
                f"url={request.arguments.get('url')}"
            )
        elif request.tool_name == "workspace.stage_write":
            try:
                task = TaskService().get_task(request.task_id)
                staged = WorkspaceTools(Path(task.workspace_root)).stage_write(
                    str(request.arguments.get("path", "")),
                    str(request.arguments.get("replacement", "")),
                    (
                        str(request.arguments["expected_sha256"])
                        if isinstance(request.arguments.get("expected_sha256"), str)
                        else None
                    ),
                )
                typer.echo(str(staged["diff"] or "(no textual diff)"))
            except (HydraError, OSError, ToolError):
                typer.echo(json.dumps(request.arguments, sort_keys=True, ensure_ascii=False))
        else:
            typer.echo(json.dumps(request.arguments, sort_keys=True, ensure_ascii=False))


@approval_app.command("approve")
def approval_approve(request_id: Annotated[str, typer.Argument(help="Tool request ID.")]) -> None:
    """Approve one exact pending tool request."""
    try:
        ToolBus().approve(request_id)
    except (ToolError, OSError, sqlite3.Error) as error:
        _fail(str(error))
    typer.echo(f"Approved tool request {request_id}.")


@approval_app.command("reject")
def approval_reject(request_id: Annotated[str, typer.Argument(help="Tool request ID.")]) -> None:
    """Reject one exact pending tool request."""
    try:
        ToolBus().reject(request_id)
    except (ToolError, OSError, sqlite3.Error) as error:
        _fail(str(error))
    typer.echo(f"Rejected tool request {request_id}.")


@provider_app.command("list")
def provider_list() -> None:
    """List configured providers and role model assignments without contacting them."""
    try:
        configuration = load_config()
    except (FileNotFoundError, OSError, tomllib.TOMLDecodeError, ValidationError) as error:
        _fail(str(error))
    for role_name in ("planner", "builder", "reviewer"):
        setting = getattr(configuration.roles, role_name)
        model = setting.model or "<unset>"
        typer.echo(f"{role_name}: {setting.provider.value}/{model}")


@provider_app.command("check")
def provider_check(
    provider: Annotated[ProviderName, typer.Argument(help="Configured provider to check.")],
) -> None:
    """Validate one provider's credential and connectivity without sending task content."""
    try:
        configuration = load_config()
        settings = [
            getattr(configuration.roles, role)
            for role in ("planner", "builder", "reviewer")
            if getattr(configuration.roles, role).provider is provider
        ]
        if not settings:
            _fail(f"No role is configured for provider {provider.value}.")
        model_setting = next((item for item in settings if item.model), settings[0])
        selected = model_setting.model
        if not selected:
            _fail(f"Set a model for a role using provider {provider.value} before checking it.")
        selected_setting = model_setting.model_copy(update={"provider": provider})
        instance = provider_for_config(configuration, selected_setting)
        instance.health_check()
    except (FileNotFoundError, OSError, tomllib.TOMLDecodeError, ValidationError, ValueError) as error:
        _fail(str(error))
    typer.echo(
        f"{provider.value}: reachable"
        + ("." if provider is ProviderName.OLLAMA else "; credential is configured and not displayed.")
    )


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
    allow_shell: Annotated[
        bool,
        typer.Option("--allow-shell", help="Allow approval-gated shell tool requests for this task."),
    ] = False,
    allow_network: Annotated[
        bool,
        typer.Option("--allow-network", help="Allow approval-gated web/network requests for this task."),
    ] = False,
    allow_hosted_providers: Annotated[
        bool,
        typer.Option(
            "--allow-hosted-providers",
            help="Grant task-level consent to send task data to configured hosted providers (Groq/OpenAI).",
        ),
    ] = False,
) -> None:
    """Create a durable task without contacting a model provider."""
    try:
        task = TaskService().create_task(
            objective,
            workspace,
            allow_shell=allow_shell,
            allow_network=allow_network,
            hosted_provider_consent=allow_hosted_providers,
        )
    except (HydraError, OSError, ValueError, sqlite3.Error) as error:
        _fail(str(error))
    typer.echo(f"Created task {task.id}")
    typer.echo(f"Status: {task.status.value}")
    typer.echo(f"Workspace: {task.workspace_root}")
    typer.echo(f"Shell enabled: {task.allow_shell} (per-action approval still required)")
    typer.echo(f"Network enabled: {task.allow_network} (per-action approval still required)")
    typer.echo(f"Hosted provider consent: {task.hosted_provider_consent}")


@task_app.command("consent")
def task_consent(
    task_id: Annotated[str, typer.Argument(help="Task ID to update.")],
    grant: Annotated[
        bool,
        typer.Option("--grant/--revoke", help="Grant or revoke hosted-provider data-sharing consent."),
    ] = True,
) -> None:
    """Grant or revoke task-level consent for hosted model providers (Groq/OpenAI)."""
    try:
        task = TaskService().set_hosted_consent(task_id, granted=grant)
    except (HydraError, OSError, ValueError, sqlite3.Error) as error:
        _fail(str(error))
    typer.echo(f"Task {task.id}: hosted_provider_consent={task.hosted_provider_consent}")


@task_app.command("tools")
def task_tools(
    task_id: Annotated[str, typer.Argument(help="Task ID to update.")],
    allow_shell: Annotated[
        bool | None,
        typer.Option("--allow-shell/--disable-shell", help="Enable or disable shell requests."),
    ] = None,
    allow_network: Annotated[
        bool | None,
        typer.Option("--allow-network/--disable-network", help="Enable or disable web/network requests."),
    ] = None,
) -> None:
    """Update per-task opt-in flags for shell and network tools."""
    try:
        task = TaskService().set_tool_permissions(
            task_id, allow_shell=allow_shell, allow_network=allow_network
        )
    except (HydraError, OSError, ValueError, sqlite3.Error) as error:
        _fail(str(error))
    typer.echo(
        f"Task {task.id}: allow_shell={task.allow_shell}, allow_network={task.allow_network}"
    )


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
        "allow_shell": task.allow_shell,
        "allow_network": task.allow_network,
        "hosted_provider_consent": task.hosted_provider_consent,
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


def _task_execution(
    task_id: str, *, resume: bool, workspace: Path | None = None, live: bool = False
) -> None:
    try:
        task = TaskService().get_task(task_id)
        selected_workspace = task.workspace_root
        if workspace is not None:
            canonical = workspace.expanduser().resolve(strict=True)
            if not canonical.is_dir():
                _fail(f"Workspace is not a directory: {canonical}")
            if canonical != Path(task.workspace_root).resolve(strict=True):
                _fail(
                    f"Workspace {canonical} does not match the task workspace "
                    f"{task.workspace_root}"
                )
            selected_workspace = str(canonical)
        if live:
            configuration = load_config()
            maximum_rounds = configuration.execution.max_review_rounds
            runner = AgentRunner(
                None,
                provider_resolver=lambda role: provider_for_role(configuration, role.value),
                tool_bus=ToolBus(),
                require_hosted_consent=configuration.execution.require_hosted_provider_consent_per_task,
            )
        else:
            try:
                maximum_rounds = load_config().execution.max_review_rounds
            except FileNotFoundError:
                maximum_rounds = HydraConfig().execution.max_review_rounds
            provider = ScriptedFakeProvider()
            runner = AgentRunner(None, provider)
        result = (
            runner.resume(task_id, max_review_rounds=maximum_rounds)
            if resume
            else runner.run(task_id, max_review_rounds=maximum_rounds)
        )
    except (HydraError, OSError, ValueError, tomllib.TOMLDecodeError, ValidationError, sqlite3.Error) as error:
        _fail(str(error))

    if not live:
        typer.echo("Phase 3 scripted fake provider; no model is contacted.")
    else:
        typer.echo("Using configured per-role model providers.")
    if workspace is not None:
        typer.echo(f"Workspace: {selected_workspace}")
    for turn in result.turns:
        typer.echo(
            f"Round {turn.round} Role {turn.role.value} Status {turn.status.value}"
        )
    typer.echo(f"Task {result.task_id} Status {result.status.value}")
    typer.echo(result.message)
    if result.error_code is not None:
        typer.echo(f"Error code: {result.error_code}", err=True)
        raise typer.Exit(code=1)


@task_app.command("run")
def task_run(
    task_id: Annotated[str, typer.Argument(help="Created task ID to run.")],
    workspace: Annotated[
        Path | None,
        typer.Option("--workspace", "-w", help="Task workspace; it must match the stored workspace."),
    ] = None,
    live: Annotated[
        bool,
        typer.Option(
            "--live",
            help="Use configured per-role providers (Ollama/Groq/OpenAI) instead of the scripted fake provider.",
        ),
    ] = False,
) -> None:
    """Run a task using the scripted fake provider by default, or configured providers with --live."""
    _task_execution(task_id, resume=False, workspace=workspace, live=live)


@task_app.command("resume")
def task_resume(
    task_id: Annotated[str, typer.Argument(help="Running task ID to resume.")],
    workspace: Annotated[
        Path | None,
        typer.Option("--workspace", "-w", help="Task workspace; it must match the stored workspace."),
    ] = None,
    live: Annotated[
        bool,
        typer.Option(
            "--live",
            help="Use configured per-role providers (Ollama/Groq/OpenAI) instead of the scripted fake provider.",
        ),
    ] = False,
) -> None:
    """Resume from the latest committed agent turn without replaying completed turns."""
    _task_execution(task_id, resume=True, workspace=workspace, live=live)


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
