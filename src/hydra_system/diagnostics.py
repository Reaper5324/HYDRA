"""Local, secret-free operational diagnostics."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from hydra_system.config import ProviderName, load_config
from hydra_system.credentials import CredentialStoreUnavailable, _windows_keyring_backend
from hydra_system.paths import config_path, database_path
from hydra_system.providers.registry import provider_for_config
from hydra_system.storage.backup import latest_backup_age_seconds, list_backups
from hydra_system.storage.database import Database
from hydra_system.tools.bus import ToolBus


def _credential_backend_status() -> dict[str, object]:
    try:
        _windows_keyring_backend()
        return {"available": True, "backend": "Windows Credential Manager"}
    except CredentialStoreUnavailable as error:
        return {"available": False, "reason": str(error)}


def collect_diagnostics(
    *,
    db_path: Path | None = None,
    cfg_path: Path | None = None,
    backup_dir: Path | None = None,
    check_providers: bool = False,
) -> dict[str, object]:
    resolved_db = db_path or database_path()
    resolved_cfg = cfg_path or config_path()
    backups = list_backups(directory=backup_dir)
    age_seconds = latest_backup_age_seconds(directory=backup_dir)
    result: dict[str, object] = {
        "database": str(resolved_db),
        "config": str(resolved_cfg),
        "schema": "unavailable",
        "backup_count": len(backups),
        "latest_backup": str(backups[0]) if backups else None,
        "backup_age_hours": round(age_seconds / 3600.0, 2) if age_seconds is not None else None,
        "pending_approvals": 0,
        "config_valid": False,
        "credential_backend": _credential_backend_status(),
        "roles": {},
    }
    try:
        database = Database(resolved_db)
        result["schema"] = database.ensure_schema()
        result["pending_approvals"] = len(ToolBus(database).pending())
    except (OSError, RuntimeError, ValueError, sqlite3.Error):
        pass

    try:
        configuration = load_config(resolved_cfg)
        result["config_valid"] = True
        roles_summary: dict[str, object] = {}
        for role_name in ("planner", "builder", "reviewer"):
            setting = getattr(configuration.roles, role_name)
            entry: dict[str, object] = {
                "provider": setting.provider.value,
                "model": setting.model,
            }
            if check_providers and setting.model:
                try:
                    provider = provider_for_config(configuration, setting)
                    provider.health_check()
                    entry["reachable"] = True
                except (
                    CredentialStoreUnavailable,
                    OSError,
                    RuntimeError,
                    ValueError,
                ) as error:
                    entry["reachable"] = False
                    entry["error"] = type(error).__name__
            elif check_providers and setting.provider is not ProviderName.OLLAMA:
                entry["reachable"] = False
                entry["error"] = "model_unset"
            roles_summary[role_name] = entry
        result["roles"] = roles_summary
    except (OSError, ValueError, ValidationError):
        pass

    result["checked_at"] = datetime.now(UTC).isoformat()
    return result
