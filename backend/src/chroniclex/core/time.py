"""Timezone normalization helpers."""

from __future__ import annotations

from datetime import UTC, datetime


def ensure_utc(value: datetime) -> datetime:
    """Return an aware UTC datetime or raise when the input is ambiguous."""

    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        raise ValueError("Chronicle X timestamps must be timezone-aware")
    return value.astimezone(UTC)


def utc_from_timestamp(seconds: float) -> datetime:
    """Convert an OS timestamp into an aware UTC datetime."""

    return datetime.fromtimestamp(seconds, tz=UTC)


def utc_now() -> datetime:
    """Return the current UTC time as an aware datetime."""

    return datetime.now(tz=UTC)

