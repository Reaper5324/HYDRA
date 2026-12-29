"""Offline workspace and approval behavior checks."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import cast

import pytest

from hydra_system.services.task_service import TaskService
from hydra_system.storage.database import Database
from hydra_system.tools.bus import ToolBus
from hydra_system.tools.protocol import RiskClass, ToolError
from hydra_system.tools.workspace import WorkspaceTools


def _task(database: Database, workspace: Path) -> str:
    return TaskService(database).create_task("Inspect and edit safely", workspace).id


def test_workspace_read_denies_traversal_binary_and_secret(
    database: Database, tmp_path: Path
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    secret = workspace / ".env.local"
    secret.write_text("SECRET=value", encoding="utf-8")
    binary = workspace / "binary.bin"
    binary.write_bytes(b"\xff\xfe")
    tools = WorkspaceTools(workspace)

    with pytest.raises(ToolError, match="escapes"):
        tools.read("../outside.txt")
    with pytest.raises(ToolError, match="denied"):
        tools.read(".env.local")
    with pytest.raises(ToolError, match="Binary"):
        tools.read("binary.bin")


def test_symlink_escape_is_denied(database: Database, tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    link = workspace / "outside-link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Symlink creation is unavailable")

    with pytest.raises(ToolError, match="Symlink|escapes"):
        WorkspaceTools(workspace).canonical_path("outside-link")


def test_secret_read_requires_approval_and_is_consumed(
    database: Database, tmp_path: Path
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    secret = workspace / ".env"
    secret.write_text("TOKEN=one", encoding="utf-8")
    task_id = _task(database, workspace)
    bus = ToolBus(database)

    request = bus.request(
        task_id,
        str(workspace),
        "workspace.read",
        {"path": ".env", "_include_secret": True},
        RiskClass.READ,
    )
    with pytest.raises(ToolError, match="approval"):
        bus.execute(request.id, str(workspace))

    bus.approve(request.id)
    result = bus.execute(request.id, str(workspace))
    assert result.ok
    result_data = cast(dict[str, object], result.data)
    assert result_data["content"] == "TOKEN=one"
    with pytest.raises(ToolError, match="consumed"):
        bus.execute(request.id, str(workspace))


def test_staged_write_displays_diff_and_requires_hash_bound_approval(
    database: Database, tmp_path: Path
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "report.txt"
    target.write_text("before\n", encoding="utf-8")
    before_hash = hashlib.sha256(target.read_bytes()).hexdigest()
    task_id = _task(database, workspace)
    bus = ToolBus(database)

    request = bus.request(
        task_id,
        str(workspace),
        "workspace.stage_write",
        {
            "path": "report.txt",
            "replacement": "after\n",
            "expected_sha256": before_hash,
        },
        RiskClass.WRITE,
    )
    staged = bus.execute(request.id, str(workspace))
    assert staged.ok
    staged_data = cast(dict[str, object], staged.data)
    assert "-before" in str(staged_data["diff"])
    assert "+after" in str(staged_data["diff"])
    assert target.read_text(encoding="utf-8") == "before\n"

    bus.approve(request.id)
    applied = bus.execute(request.id, str(workspace))
    assert applied.ok
    applied_data = cast(dict[str, object], applied.data)
    assert applied_data["changed"] is True
    assert target.read_text(encoding="utf-8") == "after\n"
    with pytest.raises(ToolError, match="consumed"):
        bus.execute(request.id, str(workspace))


def test_changed_file_invalidates_staged_approval(
    database: Database, tmp_path: Path
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "report.txt"
    target.write_text("before\n", encoding="utf-8")
    before_hash = hashlib.sha256(target.read_bytes()).hexdigest()
    task_id = _task(database, workspace)
    bus = ToolBus(database)
    request = bus.request(
        task_id,
        str(workspace),
        "workspace.stage_write",
        {
            "path": "report.txt",
            "replacement": "after\n",
            "expected_sha256": before_hash,
        },
        RiskClass.WRITE,
    )
    staged = bus.execute(request.id, str(workspace))
    assert staged.ok
    bus.approve(request.id)
    target.write_text("changed elsewhere\n", encoding="utf-8")

    result = bus.execute(request.id, str(workspace))
    assert not result.ok
    assert "changed since" in str(result.error)
    assert target.read_text(encoding="utf-8") == "changed elsewhere\n"
    assert bus.pending(task_id) == []


def test_rejected_write_never_changes_target(database: Database, tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "report.txt"
    target.write_text("before\n", encoding="utf-8")
    before_hash = hashlib.sha256(target.read_bytes()).hexdigest()
    task_id = _task(database, workspace)
    bus = ToolBus(database)
    request = bus.request(
        task_id,
        str(workspace),
        "workspace.stage_write",
        {
            "path": "report.txt",
            "replacement": "after\n",
            "expected_sha256": before_hash,
        },
        RiskClass.WRITE,
    )

    bus.reject(request.id)

    with pytest.raises(ToolError, match="rejected"):
        bus.execute(request.id, str(workspace))
    assert target.read_text(encoding="utf-8") == "before\n"
