"""Fail-closed access to Windows Credential Manager via keyring."""

from __future__ import annotations

import sys
from typing import Protocol, cast

from hydra_system.config import ProviderName

SERVICE_NAME = "HYDRA/provider"
ACCOUNT_NAME = "api-key"


class CredentialStoreUnavailable(RuntimeError):
    """Raised when the Windows secure credential backend is unavailable."""


class _CredentialBackend(Protocol):
    def get_password(self, service: str, username: str) -> str | None: ...

    def set_password(self, service: str, username: str, password: str) -> None: ...

    def delete_password(self, service: str, username: str) -> None: ...


def _windows_keyring_backend() -> _CredentialBackend:
    if sys.platform != "win32":
        raise CredentialStoreUnavailable(
            "Provider credentials can only be managed through Windows Credential Manager."
        )

    try:
        import keyring
        from keyring.backends.Windows import WinVaultKeyring
    except ImportError as error:
        raise CredentialStoreUnavailable(
            "Install HYDRA's dependencies to enable Windows Credential Manager support."
        ) from error

    configured_backend = keyring.get_keyring()
    if not isinstance(configured_backend, WinVaultKeyring):
        raise CredentialStoreUnavailable(
            "The active keyring backend is not Windows Credential Manager; refusing insecure storage."
        )
    return cast(_CredentialBackend, configured_backend)


def store_provider_credential(provider: ProviderName, secret: str) -> None:
    """Store a provider secret without exposing it in config or command arguments."""
    if not secret.strip():
        raise ValueError("Credential cannot be empty")
    backend = _windows_keyring_backend()
    backend.set_password(f"{SERVICE_NAME}/{provider.value}", ACCOUNT_NAME, secret)


def delete_provider_credential(provider: ProviderName) -> bool:
    """Delete a provider secret; return False if it was not present."""
    backend = _windows_keyring_backend()
    service = f"{SERVICE_NAME}/{provider.value}"
    if backend.get_password(service, ACCOUNT_NAME) is None:
        return False
    backend.delete_password(service, ACCOUNT_NAME)
    return True


def get_provider_credential(provider: ProviderName) -> str | None:
    """Read a provider secret for internal provider use; never display it in the CLI."""
    backend = _windows_keyring_backend()
    return backend.get_password(f"{SERVICE_NAME}/{provider.value}", ACCOUNT_NAME)


def get_mcp_credential(reference: str) -> str | None:
    """Read a credential scoped strictly to one operator-configured MCP server."""
    cleaned = reference.strip()
    if not cleaned:
        raise ValueError("MCP credential reference cannot be empty")
    backend = _windows_keyring_backend()
    return backend.get_password(f"HYDRA/mcp/{cleaned}", ACCOUNT_NAME)
