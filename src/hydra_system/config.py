"""Typed configuration loading and safe initialization."""

from __future__ import annotations

import os
import tempfile
import tomllib
from enum import Enum
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from hydra_system.paths import config_path


class ProviderName(str, Enum):
    OLLAMA = "ollama"
    GROQ = "groq"
    OPENAI = "openai"


NonEmptyString = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class StrictConfigModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class ProviderEndpoint(StrictConfigModel):
    base_url: NonEmptyString

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, value: str) -> str:
        parsed = urlparse(value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("base_url must be an absolute HTTP or HTTPS URL")
        if parsed.username or parsed.password:
            raise ValueError("base_url must not contain credentials")
        return value.rstrip("/")


class ProvidersConfig(StrictConfigModel):
    ollama: ProviderEndpoint = Field(
        default_factory=lambda: ProviderEndpoint(base_url="http://localhost:11434")
    )
    groq: ProviderEndpoint = Field(
        default_factory=lambda: ProviderEndpoint(base_url="https://api.groq.com/openai/v1")
    )
    openai: ProviderEndpoint = Field(
        default_factory=lambda: ProviderEndpoint(base_url="https://api.openai.com/v1")
    )


class RoleModelConfig(StrictConfigModel):
    provider: ProviderName = ProviderName.OLLAMA
    model: str | None = None

    @field_validator("model")
    @classmethod
    def normalize_model(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class RolesConfig(StrictConfigModel):
    planner: RoleModelConfig = Field(default_factory=RoleModelConfig)
    builder: RoleModelConfig = Field(default_factory=RoleModelConfig)
    reviewer: RoleModelConfig = Field(default_factory=RoleModelConfig)


class ExecutionConfig(StrictConfigModel):
    max_review_rounds: int = Field(default=3, ge=1, le=10)
    require_hosted_provider_consent_per_task: bool = True
    require_approval_for_network: bool = True
    require_approval_for_workspace_writes: bool = True


class HydraConfig(StrictConfigModel):
    schema_version: Literal[1] = 1
    providers: ProvidersConfig = Field(default_factory=ProvidersConfig)
    roles: RolesConfig = Field(default_factory=RolesConfig)
    execution: ExecutionConfig = Field(default_factory=ExecutionConfig)


DEFAULT_CONFIG_TOML = '''\
schema_version = 1

[providers.ollama]
base_url = "http://localhost:11434"

[providers.groq]
base_url = "https://api.groq.com/openai/v1"

[providers.openai]
base_url = "https://api.openai.com/v1"

[roles.planner]
provider = "ollama"
model = ""

[roles.builder]
provider = "ollama"
model = ""

[roles.reviewer]
provider = "ollama"
model = ""

[execution]
max_review_rounds = 3
require_hosted_provider_consent_per_task = true
require_approval_for_network = true
require_approval_for_workspace_writes = true
'''


class ConfigFileExistsError(FileExistsError):
    """Raised when initialization would overwrite an existing config."""


def initialize_config(path: Path | None = None, *, force: bool = False) -> Path:
    """Create a default config atomically without writing any credentials."""
    destination = path or config_path()
    destination.parent.mkdir(parents=True, exist_ok=True)

    if destination.exists() and not force:
        raise ConfigFileExistsError(destination)

    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=destination.parent,
            prefix=f".{destination.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary_file:
            temporary_file.write(DEFAULT_CONFIG_TOML)
            temporary_file.flush()
            os.fsync(temporary_file.fileno())
            temporary_path = Path(temporary_file.name)

        temporary_path.replace(destination)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()

    return destination


def load_config(path: Path | None = None) -> HydraConfig:
    """Load and validate TOML configuration."""
    source = path or config_path()
    with source.open("rb") as config_file:
        raw_config = tomllib.load(config_file)
    return HydraConfig.model_validate(raw_config)
