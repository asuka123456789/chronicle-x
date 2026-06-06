"""Domain primitives for event-based life reconstruction."""

from chroniclex.domain.event_schema import (
    CURRENT_LIFE_EVENT_SCHEMA_VERSION,
    OLDEST_SUPPORTED_LIFE_EVENT_SCHEMA_VERSION,
    UnsupportedEventSchemaVersionError,
    life_event_schema_version,
    normalize_life_event_payload,
)
from chroniclex.domain.events import (
    EntityRef,
    EntityType,
    EventType,
    Evidence,
    LifeEvent,
    Relationship,
    RelationshipType,
)
from chroniclex.domain.graph import EventGraph

__all__ = [
    "CURRENT_LIFE_EVENT_SCHEMA_VERSION",
    "OLDEST_SUPPORTED_LIFE_EVENT_SCHEMA_VERSION",
    "EntityRef",
    "EntityType",
    "EventGraph",
    "EventType",
    "Evidence",
    "LifeEvent",
    "Relationship",
    "RelationshipType",
    "UnsupportedEventSchemaVersionError",
    "life_event_schema_version",
    "normalize_life_event_payload",
]
