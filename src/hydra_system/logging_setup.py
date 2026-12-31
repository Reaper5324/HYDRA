"""Structured rotating local logs with centralized secret redaction."""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

from hydra_system.paths import data_directory

_SECRET_KV_PATTERN = re.compile(
    r"(?i)(authorization|api[_-]?key|x-api-key|token|password|secret|bearer)"
    r"(\s*[:=]\s*|\s+)(?:bearer\s+)?([^\s,;\"'}]+)"
)
_SK_PATTERN = re.compile(r"\b(?:sk|gsk|pk)_[A-Za-z0-9_-]{12,}\b|\bsk-[A-Za-z0-9_-]{12,}\b")
_SENSITIVE_KEY_PARTS = ("authorization", "api_key", "apikey", "token", "password", "secret", "credential")


def redact_text(value: str) -> str:
    """Remove common credential patterns from log messages."""
    redacted = _SECRET_KV_PATTERN.sub(r"\1\2[REDACTED]", value)
    return _SK_PATTERN.sub("[REDACTED]", redacted)


def redact_mapping(values: dict[str, object]) -> dict[str, object]:
    """Return a copy of a mapping with sensitive keys and values redacted."""
    cleaned: dict[str, object] = {}
    for key, value in values.items():
        if any(part in key.lower() for part in _SENSITIVE_KEY_PARTS):
            cleaned[key] = "[REDACTED]"
        elif isinstance(value, str):
            cleaned[key] = redact_text(value)
        elif isinstance(value, dict):
            cleaned[key] = redact_mapping(value)
        else:
            cleaned[key] = value
    return cleaned


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage() if record.args else str(record.msg)
        record.msg = redact_text(message)
        record.args = ()
        return True


def configure_logging(*, log_dir: Path | None = None) -> logging.Logger:
    logger = logging.getLogger("hydra")
    if logger.handlers and log_dir is None:
        return logger
    directory = log_dir or (data_directory() / "logs")
    directory.mkdir(parents=True, exist_ok=True)
    if log_dir is not None:
        for existing in list(logger.handlers):
            logger.removeHandler(existing)
            existing.close()
    handler = RotatingFileHandler(
        directory / "hydra.log",
        maxBytes=2_000_000,
        backupCount=3,
        encoding="utf-8",
    )
    handler.addFilter(RedactingFilter())
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    return logger


def log_event(
    event: str,
    *,
    level: int = logging.INFO,
    task_id: str | None = None,
    turn_id: str | None = None,
    tool_request_id: str | None = None,
    provider: str | None = None,
    model: str | None = None,
    **fields: object,
) -> None:
    """Emit a single redacted structured JSON log line with correlation IDs."""
    logger = logging.getLogger("hydra")
    if not logger.handlers:
        return
    record: dict[str, object] = {
        "timestamp": datetime.now(UTC).isoformat(),
        "level": logging.getLevelName(level),
        "event": event,
    }
    for name, value in (
        ("task_id", task_id),
        ("turn_id", turn_id),
        ("tool_request_id", tool_request_id),
        ("provider", provider),
        ("model", model),
    ):
        if value is not None:
            record[name] = value
    if fields:
        record["details"] = redact_mapping(fields)
    logger.log(level, json.dumps(record, ensure_ascii=False, sort_keys=True))
