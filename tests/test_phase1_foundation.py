"""Regression checks for the Phase 1 package and configuration surface."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hydra_system.cli import app
from hydra_system.config import initialize_config, load_config


def test_config_initialization_is_valid_and_contains_no_credentials(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    initialize_config(config_path)

    config = load_config(config_path)

    assert config.schema_version == 1
    assert config.roles.planner.model is None
    assert "api_key" not in config_path.read_text(encoding="utf-8")


def test_cli_init_and_validate_use_config_override(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    runner = CliRunner()

    initialized = runner.invoke(app, ["init"], env={"HYDRA_CONFIG": str(config_path)})
    validated = runner.invoke(app, ["config", "validate"], env={"HYDRA_CONFIG": str(config_path)})

    assert initialized.exit_code == 0
    assert validated.exit_code == 0
    assert "Configuration is valid" in validated.stdout


def test_cli_task_commands_use_local_database_and_preserve_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hydra_system.storage import database as database_module

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    marker = workspace / "keep.txt"
    marker.write_text("workspace data", encoding="utf-8")
    monkeypatch.setattr(database_module, "database_path", lambda: tmp_path / "hydra.sqlite3")
    runner = CliRunner()

    started = runner.invoke(
        app,
        ["task", "start", "--workspace", str(workspace), "Build a report"],
    )
    assert started.exit_code == 0, started.stdout
    match = re.search(r"Created task ([0-9a-f-]+)", started.stdout)
    assert match is not None
    task_id = match.group(1)

    shown = runner.invoke(app, ["task", "show", task_id])
    cancelled = runner.invoke(app, ["task", "cancel", task_id])
    deleted = runner.invoke(app, ["task", "delete", task_id, "--yes"])

    assert shown.exit_code == 0
    assert '"objective": "Build a report"' in shown.stdout
    assert cancelled.exit_code == 0
    assert deleted.exit_code == 0
    assert marker.read_text(encoding="utf-8") == "workspace data"
