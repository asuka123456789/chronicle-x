"""Versioned LifeEvent payload migration helpers.

The immutable ``LifeEvent`` dataclass represents the current in-process domain model. Persisted
JSON payloads are a longer-lived storage contract, so they carry an explicit schema version and
are migrated through small, auditable adapters before domain objects are constructed.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any

CURRENT_LIFE_EVENT_SCHEMA_VERSION = 1
OLDEST_SUPPORTED_LIFE_EVENT_SCHEMA_VERSION = 0


class UnsupportedEventSchemaVersionError(ValueError):
    """Raised when a persisted event payload is newer or older than this code can read."""


def life_event_schema_version(payload: Mapping[str, Any]) -> int:
    """Return the explicit payload version, treating pre-versioned payloads as v0."""

    raw_version = payload.get("schema_version")
    if raw_version is None:
        return OLDEST_SUPPORTED_LIFE_EVENT_SCHEMA_VERSION
    if isinstance(raw_version, bool) or not isinstance(raw_version, int):
        raise ValueError("event schema_version must be an integer")
    return int(raw_version)


def normalize_life_event_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Return a current-version JSON-compatible payload without mutating ``payload``."""

    migrated = _json_compatible_dict(payload)
    version = life_event_schema_version(migrated)
    if version < OLDEST_SUPPORTED_LIFE_EVENT_SCHEMA_VERSION:
        raise UnsupportedEventSchemaVersionError(
            f"unsupported event schema_version {version}; oldest supported is "
            f"{OLDEST_SUPPORTED_LIFE_EVENT_SCHEMA_VERSION}"
        )

    while version < CURRENT_LIFE_EVENT_SCHEMA_VERSION:
        migration = _MIGRATIONS.get(version)
        if migration is None:
            raise UnsupportedEventSchemaVersionError(
                f"unsupported event schema_version {version}; no migration adapter found"
            )
        migrated = migration(migrated)
        version = life_event_schema_version(migrated)

    if version > CURRENT_LIFE_EVENT_SCHEMA_VERSION:
        raise UnsupportedEventSchemaVersionError(
            f"unsupported future event schema_version {version}; current reader supports "
            f"{CURRENT_LIFE_EVENT_SCHEMA_VERSION}"
        )
    if version != CURRENT_LIFE_EVENT_SCHEMA_VERSION:
        raise UnsupportedEventSchemaVersionError(
            f"event schema migration ended at {version}; expected "
            f"{CURRENT_LIFE_EVENT_SCHEMA_VERSION}"
        )
    return migrated


def _migrate_v0_to_v1(payload: dict[str, Any]) -> dict[str, Any]:
    """Add the explicit schema marker and canonical optional containers.

    Version 0 is the original unversioned payload shape. Its fields already match the current
    domain constructor, so this adapter is intentionally conservative: it records the v1 marker and
    fills defaults for optional containers that older persisted rows may omit.
    """

    migrated = dict(payload)
    migrated["schema_version"] = 1
    migrated.setdefault("metadata", {})
    migrated.setdefault("entities", [])
    migrated.setdefault("relationships", [])
    migrated.setdefault("confidence", 1.0)

    source = migrated.get("source")
    if isinstance(source, Mapping):
        normalized_source = dict(source)
        normalized_source.setdefault("confidence", 1.0)
        normalized_source.setdefault("attributes", {})
        migrated["source"] = normalized_source

    return migrated


def _json_compatible_dict(payload: Mapping[str, Any]) -> dict[str, Any]:
    normalized = json.loads(
        json.dumps(dict(payload), ensure_ascii=False, sort_keys=True, default=str)
    )
    if not isinstance(normalized, dict):
        raise ValueError("event payload must be a JSON object")
    return normalized


_MIGRATIONS: Mapping[int, Callable[[dict[str, Any]], dict[str, Any]]] = {
    0: _migrate_v0_to_v1,
}
