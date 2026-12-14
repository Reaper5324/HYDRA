"""HYDRA Phase 1 command-line interface."""

from __future__ import annotations

import tomllib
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
from hydra_system.paths import config_path

app = typer.Typer(
    name="hydra",
    help="Local, approval-driven multi-agent orchestration runtime.",
    no_args_is_help=True,
    pretty_exceptions_enable=False,
)
config_app = typer.Typer(help="Inspect and validate HYDRA configuration.", no_args_is_help=True)
credential_app = typer.Typer(help="Manage provider credentials securely.", no_args_is_help=True)
app.add_typer(config_app, name="config")
app.add_typer(credential_app, name="credential")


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


@app.command()
def version() -> None:
    """Print HYDRA's installed version."""
    typer.echo(f"HYDRA {__version__}")


if __name__ == "__main__":
    app()
