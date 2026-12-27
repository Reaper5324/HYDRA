"""Application data paths for HYDRA."""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_DIRECTORY_NAME = "HYDRA"
CONFIG_ENVIRONMENT_VARIABLE = "HYDRA_CONFIG"


def data_directory() -> Path:
    """Return the per-user HYDRA data directory."""
    if sys.platform == "win32":
        root = os.environ.get("LOCALAPPDATA")
        if root:
            return Path(root) / APP_DIRECTORY_NAME
        return Path.home() / "AppData" / "Local" / APP_DIRECTORY_NAME

    # A fallback keeps config inspection usable during development on non-Windows hosts.
    root = os.environ.get("XDG_CONFIG_HOME")
    if root:
        return Path(root) / APP_DIRECTORY_NAME.lower()
    return Path.home() / ".config" / APP_DIRECTORY_NAME.lower()


def config_path() -> Path:
    """Return the configured TOML path, honoring HYDRA_CONFIG when set."""
    override = os.environ.get(CONFIG_ENVIRONMENT_VARIABLE)
    if override:
        return Path(override).expanduser()
    return data_directory() / "config.toml"


def database_path() -> Path:
    """Return the local task database path."""
    return data_directory() / "hydra.sqlite3"
