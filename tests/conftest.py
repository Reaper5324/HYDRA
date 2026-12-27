"""Shared test fixtures for HYDRA's offline behavior checks."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from hydra_system.storage.database import Database


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    instance = Database(tmp_path / "hydra-test.sqlite3")
    instance.ensure_schema()
    yield instance
