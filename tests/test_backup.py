"""Offline backup and restore checks."""

from pathlib import Path

from hydra_system.services.task_service import TaskService
from hydra_system.storage.backup import create_backup, restore_backup
from hydra_system.storage.database import Database


def test_backup_and_restore_round_trip(tmp_path: Path) -> None:
    live = tmp_path / "live.sqlite3"
    database = Database(live)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    TaskService(database).create_task("preserve this task", workspace)
    backup = create_backup(live, directory=tmp_path / "backups")
    with database.transaction() as connection:
        connection.execute("DELETE FROM tasks")
    restored, count = restore_backup(backup, live)
    assert restored == live
    assert count == 1
