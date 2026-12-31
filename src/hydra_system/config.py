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


class McpServerConfig(StrictConfigModel):
    """Operator-owned MCP server descriptor; models cannot create or alter these."""

    transport: Literal["stdio", "streamable_http"]
    endpoint: str | None = None
    executable: str | None = None
    arguments: list[str] = Field(default_factory=list)
    environment_allowlist: list[str] = Field(default_factory=list)
    credential_reference: str | None = None
    tool_allowlist: list[NonEmptyString] = Field(default_factory=list)

    @field_validator("endpoint")
    @classmethod
    def validate_endpoint(cls, value: str | None) -> str | None:
        if value is None:
            return value
        parsed = urlparse(value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("MCP endpoint must be an absolute HTTP or HTTPS URL")
        if parsed.username or parsed.password:
            raise ValueError("MCP endpoint must not contain credentials")
        if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("Streamable HTTP MCP endpoints require HTTPS outside loopback")
        return value.rstrip("/")

    @field_validator("tool_allowlist")
    @classmethod
    def validate_tool_allowlist(cls, value: list[str]) -> list[str]:
        if not value:
            raise ValueError("MCP servers require an explicit non-empty tool allowlist")
        return value

    @field_validator("executable")
    @classmethod
    def validate_stdio_executable(cls, value: str | None) -> str | None:
        return value.strip() if value else value

    def model_post_init(self, __context: object, /) -> None:
        if self.transport == "stdio":
            if not self.executable:
                raise ValueError("stdio MCP servers require an explicit executable")
            if self.endpoint is not None:
                raise ValueError("stdio MCP servers must not specify an HTTP endpoint")
        else:
            if not self.endpoint:
                raise ValueError("streamable_http MCP servers require an explicit endpoint")
            if self.executable is not None:
                raise ValueError("streamable_http MCP servers must not specify an executable")


class McpConfig(StrictConfigModel):
    servers: dict[NonEmptyString, McpServerConfig] = Field(default_factory=dict)


class ExecutionConfig(StrictConfigModel):
    max_review_rounds: int = Field(default=3, ge=1, le=10)
    require_hosted_provider_consent_per_task: bool = True
    allow_non_loopback_ollama: bool = False
    require_approval_for_network: bool = True
    require_approval_for_workspace_writes: bool = True
    allow_shell_execution: bool = False
    allow_network_tools: bool = False
    shell_executable_allowlist: list[NonEmptyString] = Field(
        default_factory=lambda: ["python", "python.exe", "git", "git.exe"]
    )
    shell_timeout_seconds: float = Field(default=30.0, ge=0.1, le=300.0)
    shell_output_limit: int = Field(default=100_000, ge=1, le=5_000_000)
    web_max_bytes: int = Field(default=2_000_000, ge=1, le=20_000_000)
    web_timeout_seconds: float = Field(default=20.0, ge=0.5, le=120.0)


class HydraConfig(StrictConfigModel):
    schema_version: Literal[1] = 1
    providers: ProvidersConfig = Field(default_factory=ProvidersConfig)
    roles: RolesConfig = Field(default_factory=RolesConfig)
    mcp: McpConfig = Field(default_factory=McpConfig)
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
allow_shell_execution = false
allow_network_tools = false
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
