"""Canonical JSON and UTC timestamp conversion for SQLite records."""

from __future__ import annotations

import json
from datetime import UTC, datetime


def encode_json(value: dict[str, object]) -> str:
    """Serialize a JSON object deterministically and reject non-JSON numeric values."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def decode_json_object(value: str) -> dict[str, object]:
    """Decode JSON stored for an object-valued state or payload."""
    decoded: object = json.loads(value)
    if not isinstance(decoded, dict) or not all(isinstance(key, str) for key in decoded):
        raise ValueError("Stored JSON value must be an object with string keys")
    return decoded


def format_timestamp(value: datetime) -> str:
    """Format an aware datetime as a UTC ISO-8601 timestamp."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timestamp must include a timezone")
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def parse_timestamp(value: str) -> datetime:
    """Parse a stored ISO-8601 timestamp."""
    return datetime.fromisoformat(value)
