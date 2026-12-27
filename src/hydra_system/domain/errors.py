"""Typed errors shared by task and storage services."""

from __future__ import annotations


class HydraError(Exception):
    """Base class for expected HYDRA application errors."""


class TaskNotFoundError(HydraError):
    """Raised when a requested task does not exist."""


class TaskExecutionStateError(HydraError):
    """Raised when a task cannot enter or resume workflow execution."""


class InvalidTaskTransitionError(HydraError):
    """Raised when a task cannot move from its current status to a requested status."""


class DuplicateEventError(HydraError):
    """Raised when an event ID is reused for different event content."""


class DatabaseVersionError(HydraError):
    """Raised when the database schema is newer than this HYDRA version supports."""


class InvalidWorkspaceError(HydraError):
    """Raised when a selected workspace is missing or is not a directory."""
