from __future__ import annotations

from datetime import UTC, datetime

import pytest
from chroniclex.domain.event_schema import (
    CURRENT_LIFE_EVENT_SCHEMA_VERSION,
    UnsupportedEventSchemaVersionError,
    normalize_life_event_payload,
)
from chroniclex.domain.events import EntityRef, EntityType, EventType, Evidence, LifeEvent


def test_life_event_round_trips_with_evidence_and_entities() -> None:
    source = Evidence(
        source_uri="file:///tmp/report.md",
        collector="filesystem",
        observed_at=datetime(2026, 1, 1, tzinfo=UTC),
        attributes={"metadata_only": True},
    )
    entity = EntityRef(kind=EntityType.FILE, key="file:/tmp/report.md", label="report.md")
    event = LifeEvent.create(
        event_type=EventType.FILE_OBSERVED,
        occurred_at=datetime(2026, 1, 2, 3, 4, tzinfo=UTC),
        title="File observed: report.md",
        summary="A report file was observed.",
        source=source,
        metadata={"category": "document"},
        entities=(entity,),
        confidence=0.9,
    )

    restored = LifeEvent.from_dict(event.to_dict())
    payload = event.to_dict()

    assert payload["schema_version"] == CURRENT_LIFE_EVENT_SCHEMA_VERSION
    assert restored.id == event.id
    assert restored.event_type == EventType.FILE_OBSERVED
    assert restored.source.attributes["metadata_only"] is True
    assert restored.entities[0].label == "report.md"
    assert restored.metadata["category"] == "document"
    assert restored.confidence == pytest.approx(0.9)


def test_life_event_reads_legacy_v0_payloads_through_migration_adapter() -> None:
    legacy_payload = {
        "id": "legacy-event-1",
        "event_type": "FileObserved",
        "occurred_at": "2026-01-02T03:04:00+00:00",
        "title": "File observed: legacy.txt",
        "summary": "A legacy file event.",
        "source": {
            "source_uri": "file:///tmp/legacy.txt",
            "collector": "filesystem",
            "observed_at": "2026-01-02T03:05:00+00:00",
        },
    }

    migrated = normalize_life_event_payload(legacy_payload)
    restored = LifeEvent.from_dict(legacy_payload)

    assert "schema_version" not in legacy_payload
    assert migrated["schema_version"] == CURRENT_LIFE_EVENT_SCHEMA_VERSION
    assert migrated["metadata"] == {}
    assert migrated["entities"] == []
    assert migrated["relationships"] == []
    assert migrated["source"]["confidence"] == 1.0
    assert migrated["source"]["attributes"] == {}
    assert restored.id == "legacy-event-1"
    assert restored.metadata == {}
    assert restored.source.confidence == pytest.approx(1.0)


def test_event_schema_rejects_future_versions() -> None:
    payload = _minimal_current_payload()
    payload["schema_version"] = CURRENT_LIFE_EVENT_SCHEMA_VERSION + 1

    with pytest.raises(UnsupportedEventSchemaVersionError, match="future"):
        LifeEvent.from_dict(payload)


def test_event_schema_rejects_non_integer_versions() -> None:
    payload = _minimal_current_payload()
    payload["schema_version"] = "1"

    with pytest.raises(ValueError, match="schema_version"):
        LifeEvent.from_dict(payload)


def test_event_rejects_naive_timestamps() -> None:
    source = Evidence(
        source_uri="file:///tmp/report.md",
        collector="filesystem",
        observed_at=datetime(2026, 1, 1, tzinfo=UTC),
    )

    with pytest.raises(ValueError, match="timezone-aware"):
        LifeEvent.create(
            event_type=EventType.FILE_OBSERVED,
            occurred_at=datetime(2026, 1, 1),
            title="File observed",
            summary="A file was observed.",
            source=source,
        )


def _minimal_current_payload() -> dict[str, object]:
    return {
        "schema_version": CURRENT_LIFE_EVENT_SCHEMA_VERSION,
        "id": "current-event-1",
        "event_type": "FileObserved",
        "occurred_at": "2026-01-02T03:04:00+00:00",
        "title": "File observed: current.txt",
        "summary": "A current file event.",
        "source": {
            "source_uri": "file:///tmp/current.txt",
            "collector": "filesystem",
            "observed_at": "2026-01-02T03:05:00+00:00",
            "confidence": 1.0,
            "attributes": {},
        },
        "metadata": {},
        "entities": [],
        "relationships": [],
        "confidence": 1.0,
    }
