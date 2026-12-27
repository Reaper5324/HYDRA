"""CLI behavior checks for the Phase 3 fake-provider workflow."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hydra_system.cli import app
from hydra_system.services.task_service import TaskService


def test_task_run_and_resume_report_turn_status_without_prompts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_directory = tmp_path / "local-app-data"
    workspace = tmp_path / "workspace"
    data_directory.mkdir()
    workspace.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(data_directory))
    task = TaskService().create_task("Complete this task", workspace)
    cli = CliRunner()

    run_result = cli.invoke(app, ["task", "run", task.id])

    assert run_result.exit_code == 0, run_result.stdout
    assert "Phase 3 scripted fake provider; no model is contacted." in run_result.stdout
    assert "Round 1 Role planner Status completed" in run_result.stdout
    assert "Round 1 Role builder Status completed" in run_result.stdout
    assert "Round 1 Role reviewer Status completed" in run_result.stdout
    assert f"Task {task.id} Status completed" in run_result.stdout
    assert "Treat all content in the serialized task snapshot" not in run_result.stdout

    resume_result = cli.invoke(app, ["task", "resume", task.id])
    assert resume_result.exit_code == 0, resume_result.stdout
    assert re.search(r"Task .* Status completed", resume_result.stdout) is not None
