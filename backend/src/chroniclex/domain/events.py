"""Universal event schema for Chronicle X.

Everything Chronicle X learns is represented as an immutable event with explicit evidence,
entities, relationships, metadata, and a confidence score. Later inference systems can build
chapters, documentaries, search indexes, and digital-twin estimates without losing traceability.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Self

from chroniclex.core.ids import stable_event_id
from chroniclex.core.time import ensure_utc
from chroniclex.domain.event_schema import (
    CURRENT_LIFE_EVENT_SCHEMA_VERSION,
    normalize_life_event_payload,
)


class EventType(StrEnum):
    """Canonical event names used across collectors and inference systems."""

    DIRECTORY_OBSERVED = "DirectoryObserved"
    FILE_OBSERVED = "FileObserved"
    DOCUMENT_OBSERVED = "DocumentObserved"
    PHOTO_CAPTURED = "PhotoCaptured"
    WEBSITE_VISITED = "WebsiteVisited"
    PROJECT_DETECTED = "ProjectDetected"
    TECHNOLOGY_OBSERVED = "TechnologyObserved"
    LIFE_CHAPTER_DETECTED = "LifeChapterDetected"
    PROJECT_DORMANCY_DETECTED = "ProjectDormancyDetected"
    NARRATIVE_GENERATED = "NarrativeGenerated"


class EntityType(StrEnum):
    """Entity kinds that can become nodes in the personal knowledge graph."""

    DIRECTORY = "Directory"
    FILE = "File"
    DOCUMENT = "Document"
    PHOTO = "Photo"
    WEBSITE = "Website"
    PROJECT = "Project"
    TECHNOLOGY = "Technology"
    TOPIC = "Topic"
    LOCATION = "Location"
    DEVICE = "Device"
    CHAPTER = "Chapter"


class RelationshipType(StrEnum):
    """Relationship labels used to connect event entities."""

    LOCATED_IN = "located_in"
    EVIDENCED_BY = "evidenced_by"
    HAS_TECHNOLOGY = "has_technology"
    RELATED_TO = "related_to"
    CREATED_DURING = "created_during"
    EVOLVED_INTO = "evolved_into"


def _normalize_json_mapping(value: Mapping[str, Any]) -> Mapping[str, Any]:
    """Validate and deep-normalize metadata into JSON-compatible primitives."""

    normalized = json.loads(
        json.dumps(dict(value), ensure_ascii=False, sort_keys=True, default=str)
    )
    return MappingProxyType(normalized)


def _validate_confidence(value: float) -> float:
    confidence = float(value)
    if confidence < 0.0 or confidence > 1.0:
        raise ValueError("confidence must be between 0.0 and 1.0")
    return confidence


@dataclass(frozen=True, slots=True)
class Evidence:
    """The observed source that supports an event or conclusion."""

    source_uri: str
    collector: str
    observed_at: datetime
    confidence: float = 1.0
    attributes: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.source_uri:
            raise ValueError("evidence source_uri is required")
        if not self.collector:
            raise ValueError("evidence collector is required")
        object.__setattr__(self, "observed_at", ensure_utc(self.observed_at))
        object.__setattr__(self, "confidence", _validate_confidence(self.confidence))
        object.__setattr__(self, "attributes", _normalize_json_mapping(self.attributes))

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_uri": self.source_uri,
            "collector": self.collector,
            "observed_at": self.observed_at.isoformat(),
            "confidence": self.confidence,
            "attributes": dict(self.attributes),
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> Self:
        return cls(
            source_uri=str(value["source_uri"]),
            collector=str(value["collector"]),
            observed_at=datetime.fromisoformat(str(value["observed_at"])),
            confidence=float(value.get("confidence", 1.0)),
            attributes=dict(value.get("attributes", {})),
        )


@dataclass(frozen=True, slots=True)
class EntityRef:
    """A stable reference to a graph entity mentioned by an event."""

    kind: EntityType
    key: str
    label: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "kind", EntityType(self.kind))
        if not self.key:
            raise ValueError("entity key is required")
        if not self.label:
            raise ValueError("entity label is required")

    def to_dict(self) -> dict[str, str]:
        return {"kind": self.kind.value, "key": self.key, "label": self.label}

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> Self:
        return cls(
            kind=EntityType(str(value["kind"])),
            key=str(value["key"]),
            label=str(value["label"]),
        )


@dataclass(frozen=True, slots=True)
class Relationship:
    """A typed edge between two event entities."""

    source: EntityRef
    target: EntityRef
    relationship_type: RelationshipType
    confidence: float = 1.0

    def __post_init__(self) -> None:
        object.__setattr__(self, "relationship_type", RelationshipType(self.relationship_type))
        object.__setattr__(self, "confidence", _validate_confidence(self.confidence))

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source.to_dict(),
            "target": self.target.to_dict(),
            "relationship_type": self.relationship_type.value,
            "confidence": self.confidence,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> Self:
        return cls(
            source=EntityRef.from_dict(value["source"]),
            target=EntityRef.from_dict(value["target"]),
            relationship_type=RelationshipType(str(value["relationship_type"])),
            confidence=float(value.get("confidence", 1.0)),
        )


@dataclass(frozen=True, slots=True)
class LifeEvent:
    """A single normalized event in the user's digital life."""

    id: str
    event_type: EventType
    occurred_at: datetime
    title: str
    summary: str
    source: Evidence
    metadata: Mapping[str, Any] = field(default_factory=dict)
    entities: tuple[EntityRef, ...] = ()
    relationships: tuple[Relationship, ...] = ()
    confidence: float = 1.0

    def __post_init__(self) -> None:
        if not self.id:
            raise ValueError("event id is required")
        object.__setattr__(self, "event_type", EventType(self.event_type))
        object.__setattr__(self, "occurred_at", ensure_utc(self.occurred_at))
        if not self.title:
            raise ValueError("event title is required")
        if not self.summary:
            raise ValueError("event summary is required")
        object.__setattr__(self, "metadata", _normalize_json_mapping(self.metadata))
        object.__setattr__(self, "entities", tuple(self.entities))
        object.__setattr__(self, "relationships", tuple(self.relationships))
        object.__setattr__(self, "confidence", _validate_confidence(self.confidence))

    @classmethod
    def create(
        cls,
        *,
        event_type: EventType,
        occurred_at: datetime,
        title: str,
        summary: str,
        source: Evidence,
        metadata: Mapping[str, Any] | None = None,
        entities: tuple[EntityRef, ...] = (),
        relationships: tuple[Relationship, ...] = (),
        confidence: float = 1.0,
        event_id: str | None = None,
    ) -> Self:
        normalized_time = ensure_utc(occurred_at)
        normalized_metadata = dict(metadata or {})
        identifier = event_id or stable_event_id(
            EventType(event_type).value,
            normalized_time.isoformat(),
            title,
            source.source_uri,
            normalized_metadata,
        )
        return cls(
            id=identifier,
            event_type=event_type,
            occurred_at=normalized_time,
            title=title,
            summary=summary,
            source=source,
            metadata=normalized_metadata,
            entities=entities,
            relationships=relationships,
            confidence=confidence,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": CURRENT_LIFE_EVENT_SCHEMA_VERSION,
            "id": self.id,
            "event_type": self.event_type.value,
            "occurred_at": self.occurred_at.isoformat(),
            "title": self.title,
            "summary": self.summary,
            "source": self.source.to_dict(),
            "metadata": dict(self.metadata),
            "entities": [entity.to_dict() for entity in self.entities],
            "relationships": [relationship.to_dict() for relationship in self.relationships],
            "confidence": self.confidence,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> Self:
        payload = normalize_life_event_payload(value)
        return cls(
            id=str(payload["id"]),
            event_type=EventType(str(payload["event_type"])),
            occurred_at=datetime.fromisoformat(str(payload["occurred_at"])),
            title=str(payload["title"]),
            summary=str(payload["summary"]),
            source=Evidence.from_dict(payload["source"]),
            metadata=dict(payload.get("metadata", {})),
            entities=tuple(EntityRef.from_dict(item) for item in payload.get("entities", [])),
            relationships=tuple(
                Relationship.from_dict(item) for item in payload.get("relationships", [])
            ),
            confidence=float(payload.get("confidence", 1.0)),
        )
