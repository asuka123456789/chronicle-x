"""Stable identifiers for local-first evidence and event records."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable
from typing import Any

_EVENT_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://chroniclex.org/ns/event")


def canonical_json(value: Any) -> str:
    """Return a deterministic JSON string for values used in stable identifiers."""

    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def stable_event_id(namespace: str, *parts: object) -> str:
    """Create a deterministic UUID for evidence-backed events.

    Collectors use this to avoid duplicating the same artifact observation across repeated scans.
    The namespace and parts should include the collector name, source URI, observed timestamp, and
    enough artifact metadata to distinguish real changes.
    """

    normalized_parts: Iterable[str] = (canonical_json(part) for part in parts)
    name = canonical_json({"namespace": namespace, "parts": list(normalized_parts)})
    return str(uuid.uuid5(_EVENT_NAMESPACE, name))

