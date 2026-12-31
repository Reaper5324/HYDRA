"""Offline Phase 8 checks: backup integrity, logging redaction, recovery, diagnostics, export, and e2e."""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hydra_system.cli import app
from hydra_system.diagnostics import collect_diagnostics
from hydra_system.domain.agents import (
    AgentRole,
    TurnStatus,
)
from hydra_system.domain.tasks import TaskStatus
from hydra_system.logging_setup import configure_logging, log_event, redact_text
from hydra_system.orchestration.runner import AgentRunner
from hydra_system.providers.fake import ScriptedFakeProvider
from hydra_system.recovery import recover_tasks
from hydra_system.services.task_service import TaskService
from hydra_system.storage.agent_turn_repository import AgentTurnRepository
from hydra_system.storage.backup import create_backup, list_backups, restore_backup
from hydra_system.storage.database import Database
from hydra_system.tools.bus import ToolBus
from hydra_system.tools.protocol import RiskClass, ToolRequestStatus


def test_backup_rejects_corrupt_file_and_creates_unique_names(tmp_path: Path) -> None:
    live = tmp_path / "live.sqlite3"
    database = Database(live)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    TaskService(database).create_task("keep me", workspace)

    backups_dir = tmp_path / "backups"
    first = create_backup(live, directory=backups_dir)
    second = create_backup(live, directory=backups_dir)
    assert first != second
    assert len(list_backups(directory=backups_dir)) == 2

    corrupt = tmp_path / "corrupt.sqlite3"
    corrupt.write_bytes(b"not a valid sqlite database")
    with pytest.raises((ValueError, sqlite3.DatabaseError)):
        restore_backup(corrupt, live)


def test_restore_creates_pre_restore_copy_and_preserves_state(tmp_path: Path) -> None:
    live = tmp_path / "live.sqlite3"
    database = Database(live)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    service = TaskService(database)
    service.create_task("original", workspace)
    backup = create_backup(live, directory=tmp_path / "backups")
    service.create_task("newer task", workspace)

    _, count = restore_backup(backup, live)
    assert count == 1
    pre_restore = live.with_suffix(live.suffix + ".pre-restore")
    assert pre_restore.exists()
    with sqlite3.connect(pre_restore) as conn:
        assert int(conn.execute("SELECT count(*) FROM tasks").fetchone()[0]) == 2


def test_logging_redacts_secrets_and_includes_correlation_ids(tmp_path: Path) -> None:
    assert "sk-1234567890abcdef" not in redact_text("token=sk-1234567890abcdef")
    assert "supersecret" not in redact_text("Authorization: Bearer supersecret")

    logger = configure_logging(log_dir=tmp_path)
    try:
        log_event(
            "provider.call",
            level=logging.INFO,
            task_id="task-1",
            turn_id="turn-2",
            tool_request_id="req-3",
            provider="openai",
            model="gpt-test",
            api_key="sk-must-not-appear-123456",
            note="Authorization: Bearer also-hidden",
        )
        for handler in logger.handlers:
            handler.flush()
    finally:
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()

    content = (tmp_path / "hydra.log").read_text(encoding="utf-8")
    assert "sk-must-not-appear-123456" not in content
    assert "also-hidden" not in content
    parsed = json.loads(content.strip())
    assert parsed["task_id"] == "task-1"
    assert parsed["turn_id"] == "turn-2"
    assert parsed["tool_request_id"] == "req-3"
    assert parsed["details"]["api_key"] == "[REDACTED]"


def test_recovery_flags_active_tasks_turns_and_unknown_tools(
    database: Database, tmp_path: Path
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    service = TaskService(database)
    task = service.create_task("interrupted run", workspace, allow_shell=True)
    service.transition_task(task.id, TaskStatus.RUNNING)

    bus = ToolBus(database)
    request = bus.request(
        task.id,
        str(workspace),
        "shell.run",
        {"executable": "python", "arguments": ["-c", "print(1)"]},
        RiskClass.DESTRUCTIVE,
    )
    bus.approve(request.id)

    # Simulate an uncommitted running turn left behind by a crash.
    from datetime import UTC, datetime

    from hydra_system.domain.agents import AgentTurn

    with database.transaction() as connection:
        AgentTurnRepository().insert(
            connection,
            AgentTurn(
                id="turn-stuck",
                task_id=task.id,
                state_version=1,
                round=1,
                role=AgentRole.PLANNER,
                provider="ollama",
                model="local",
                started_at=datetime.now(UTC),
                ended_at=None,
                status=TurnStatus.RUNNING,
                input_ref=f"state://{task.id}/1",
                output_ref=None,
                output_state_version=None,
                output_text=None,
                usage=None,
                error_code=None,
                review_decision=None,
            ),
        )

    report = recover_tasks(database)
    assert report.tasks_flagged == (task.id,)
    assert report.turns_interrupted == ("turn-stuck",)
    assert report.tool_requests_flagged == (request.id,)
    assert service.get_task(task.id).status is TaskStatus.NEEDS_OPERATOR_REVIEW
    with database.connection() as connection:
        row = connection.execute("SELECT status FROM tool_requests WHERE id = ?", (request.id,)).fetchone()
    assert str(row["status"]) == ToolRequestStatus.FAILED.value


def test_diagnostics_reports_safe_fields(tmp_path: Path) -> None:
    db = tmp_path / "diag.sqlite3"
    cfg = tmp_path / "config.toml"
    cfg.write_text('schema_version = 1\n', encoding="utf-8")
    backups = tmp_path / "backups"
    TaskService(Database(db))
    create_backup(db, directory=backups)
    info = collect_diagnostics(db_path=db, cfg_path=cfg, backup_dir=backups)
    assert info["config_valid"] is True
    assert info["backup_count"] == 1
    assert isinstance(info["backup_age_hours"], float)
    assert "credential_backend" in info
    assert info["pending_approvals"] == 0


def test_end_to_end_acceptance_workflow_and_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    cfg = tmp_path / "config.toml"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "note.txt"
    target.write_text("draft\n", encoding="utf-8")
    before_hash = hashlib.sha256(target.read_bytes()).hexdigest()

    monkeypatch.setenv("LOCALAPPDATA", str(data_dir))
    monkeypatch.setenv("HYDRA_CONFIG", str(cfg))
    db = Database(data_dir / "HYDRA" / "hydra.sqlite3")
    service = TaskService(db)
    task = service.create_task("draft to final", workspace)

    bus = ToolBus(db)
    write_req = bus.request(
        task.id,
        str(workspace),
        "workspace.stage_write",
        {"path": "note.txt", "replacement": "final\n", "expected_sha256": before_hash},
        RiskClass.WRITE,
    )
    assert bus.execute(write_req.id, str(workspace)).ok
    assert target.read_text(encoding="utf-8") == "draft\n"
    bus.approve(write_req.id)
    assert bus.execute(write_req.id, str(workspace)).ok
    assert target.read_text(encoding="utf-8") == "final\n"

    runner = AgentRunner(db, ScriptedFakeProvider())
    result = runner.run(task.id, max_review_rounds=3)
    assert result.status is TaskStatus.COMPLETED

    export_file = tmp_path / "exports" / "task.json"
    cli = CliRunner()
    exported = cli.invoke(app, ["task", "export", task.id, "--output", str(export_file)])
    assert exported.exit_code == 0, exported.output
    payload = json.loads(export_file.read_text(encoding="utf-8"))
    assert "warning" in payload
    assert len(payload["state_versions"]) == 4
    assert len(payload["agent_turns"]) == 3
    assert len(payload["tool_requests"]) == 1
    assert len(payload["approvals"]) == 1

    # Delete task history; workspace file remains intact.
    assert service.delete_task(task.id)
    assert target.read_text(encoding="utf-8") == "final\n"
