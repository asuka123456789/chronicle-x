from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from chroniclex.domain.event_schema import CURRENT_LIFE_EVENT_SCHEMA_VERSION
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
from chroniclex.persistence import (
    EventQuery,
    EventRepository,
    create_schema,
    create_sqlite_engine,
    session_factory,
)
from chroniclex.persistence.models import EventRecord


def _sample_event(
    *,
    occurred_at: datetime = datetime(2026, 1, 1, tzinfo=UTC),
    technology_label: str = "Python",
    event_type: EventType = EventType.TECHNOLOGY_OBSERVED,
    collector: str = "development_sources",
    source_uri: str | None = None,
    confidence: float = 1.0,
    event_id: str | None = None,
) -> LifeEvent:
    technology_key = technology_label.lower()
    project = EntityRef(kind=EntityType.PROJECT, key="project:/tmp/app", label="app")
    technology = EntityRef(
        kind=EntityType.TECHNOLOGY,
        key=f"technology:{technology_key}",
        label=technology_label,
    )
    return LifeEvent.create(
        event_type=event_type,
        occurred_at=occurred_at,
        title=f"Technology observed: {technology_label}",
        summary=f"{technology_label} was observed in app.",
        source=Evidence(
            source_uri=source_uri or f"file:///tmp/app/{technology_key}.toml",
            collector=collector,
            observed_at=datetime(2026, 1, 1, tzinfo=UTC),
        ),
        confidence=confidence,
        entities=(project, technology),
        relationships=(
            Relationship(
                source=project,
                target=technology,
                relationship_type=RelationshipType.HAS_TECHNOLOGY,
                confidence=0.9,
            ),
        ),
        event_id=event_id,
    )


def test_event_graph_indexes_entities_and_relationships() -> None:
    event = _sample_event()
    graph = EventGraph()
    graph.add_event(event)

    assert graph.get_event(event.id) == event
    assert graph.find_entity("technology:python") is not None
    assert graph.relationship_count() == 1
    assert graph.relationships_for("project:/tmp/app")[0].target_key == "technology:python"


def test_event_graph_tolerates_concurrent_reads_during_writes() -> None:
    graph = EventGraph()
    events = tuple(
        _sample_event(
            occurred_at=datetime(2026, 1, 1 + index, tzinfo=UTC),
            technology_label=f"Tech{index}",
        )
        for index in range(10)
    )

    def add_and_read(event: LifeEvent) -> int:
        graph.add_event(event)
        return len(graph.events()) + len(graph.entities()) + graph.relationship_count()

    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(add_and_read, events))

    assert len(graph.events()) == len(events)
    assert graph.relationship_count() == len(events)


def test_sqlalchemy_repository_round_trips_events() -> None:
    engine = create_sqlite_engine()
    create_schema(engine)
    repository = EventRepository(session_factory(engine))
    event = _sample_event()

    repository.add_events((event,))
    restored = repository.list_events()

    assert repository.count() == 1
    assert repository.get_event(event.id) == event
    assert repository.get_event("missing") is None
    assert restored[0].id == event.id
    assert restored[0].relationships[0].relationship_type == RelationshipType.HAS_TECHNOLOGY
    with session_factory(engine)() as session:
        stored_payload = session.get(EventRecord, event.id).payload
    assert stored_payload["schema_version"] == CURRENT_LIFE_EVENT_SCHEMA_VERSION


def test_sqlalchemy_repository_reads_legacy_unversioned_event_payloads() -> None:
    engine = create_sqlite_engine()
    create_schema(engine)
    sessions = session_factory(engine)
    repository = EventRepository(sessions)
    legacy_payload = {
        "id": "legacy-repository-event",
        "event_type": EventType.FILE_OBSERVED.value,
        "occurred_at": "2026-01-01T00:00:00+00:00",
        "title": "File observed: legacy.py",
        "summary": "A legacy unversioned payload.",
        "source": {
            "source_uri": "file:///tmp/legacy.py",
            "collector": "filesystem",
            "observed_at": "2026-01-01T00:00:01+00:00",
        },
        "entities": [
            {
                "kind": EntityType.FILE.value,
                "key": "file:/tmp/legacy.py",
                "label": "legacy.py",
            }
        ],
    }
    with sessions() as session:
        session.merge(
            EventRecord(
                id=str(legacy_payload["id"]),
                event_type=str(legacy_payload["event_type"]),
                occurred_at=datetime(2026, 1, 1, tzinfo=UTC),
                source_uri="file:///tmp/legacy.py",
                collector="filesystem",
                confidence=1.0,
                payload=legacy_payload,
            )
        )
        session.commit()

    restored = repository.get_event("legacy-repository-event")
    health = repository.ensure_graph_indexes()

    assert restored is not None
    assert restored.to_dict()["schema_version"] == CURRENT_LIFE_EVENT_SCHEMA_VERSION
    assert restored.source.attributes == {}
    assert restored.metadata == {}
    assert repository.list_events() == (restored,)
    assert health.is_current
    assert repository.events_for_entity("file:/tmp/legacy.py") == (restored,)


def test_sqlalchemy_repository_normalizes_graph_indexes() -> None:
    engine = create_sqlite_engine()
    create_schema(engine)
    repository = EventRepository(session_factory(engine))
    event = _sample_event()

    repository.add_events((event,))

    health = repository.graph_index_health()
    relationship_rows = repository.relationships_for_entity("project:/tmp/app")

    assert health.is_current
    assert health.event_count == 1
    assert health.indexed_event_count == 1
    assert health.entity_count == 2
    assert health.event_entity_count == 2
    assert health.relationship_count == 1
    assert health.expected_event_entity_count == 2
    assert health.expected_relationship_count == 1
    assert repository.get_entity("technology:python") == EntityRef(
        kind=EntityType.TECHNOLOGY,
        key="technology:python",
        label="Python",
    )
    assert repository.count_entities(kind=EntityType.PROJECT) == 1
    assert repository.events_for_entity("technology:python") == (event,)
    assert len(relationship_rows) == 1
    assert relationship_rows[0].event_id == event.id
    assert relationship_rows[0].relationship.relationship_type == RelationshipType.HAS_TECHNOLOGY
    assert repository.count_relationships(
        relationship_type=RelationshipType.HAS_TECHNOLOGY
    ) == 1


def test_sqlalchemy_repository_finds_relationship_backed_entity_events() -> None:
    engine = create_sqlite_engine()
    create_schema(engine)
    repository = EventRepository(session_factory(engine))
    project = EntityRef(kind=EntityType.PROJECT, key="project:rel-only", label="rel-only")
    technology = EntityRef(kind=EntityType.TECHNOLOGY, key="technology:rust", label="Rust")
    event = LifeEvent.create(
        event_type=EventType.TECHNOLOGY_OBSERVED,
        occurred_at=datetime(2026, 1, 1, tzinfo=UTC),
        title="Rust observed",
        summary="Rust was linked from a relationship-only event.",
        source=Evidence(
            source_uri="file:///tmp/rel-only/Cargo.toml",
            collector="development_sources",
            observed_at=datetime(2026, 1, 1, tzinfo=UTC),
        ),
        relationships=(
            Relationship(
                source=project,
                target=technology,
                relationship_type=RelationshipType.HAS_TECHNOLOGY,
            ),
        ),
    )

    repository.add_events((event,))

    assert repository.list_entities(limit=None) == (project, technology)
    assert repository.events_for_entity("technology:rust") == (event,)
    assert repository.count_events_for_entity("technology:rust") == 1
    assert repository.events_for_entity(
        "technology:rust",
        include_relationships=False,
    ) == ()
    assert repository.graph_index_health().is_current


def test_sqlalchemy_repository_replaces_normalized_indexes_on_event_merge() -> None:
    engine = create_sqlite_engine()
    create_schema(engine)
    repository = EventRepository(session_factory(engine))
    original = _sample_event(technology_label="Python")
    replacement = _sample_event(technology_label="TypeScript", event_id=original.id)

    repository.add_events((original,))
    repository.add_events((replacement,))

    assert repository.count() == 1
    assert repository.get_event(original.id) == replacement
    assert repository.get_entity("technology:python") is None
    assert repository.get_entity("technology:typescript") is not None
    assert repository.events_for_entity("technology:python") == ()
    assert repository.events_for_entity("technology:typescript") == (replacement,)
    assert repository.count_relationships(entity_key="technology:python") == 0
    assert repository.count_relationships(entity_key="technology:typescript") == 1


def test_sqlalchemy_repository_backfills_missing_graph_indexes() -> None:
    engine = create_sqlite_engine()
    create_schema(engine)
    sessions = session_factory(engine)
    repository = EventRepository(sessions)
    event = _sample_event()
    with sessions() as session:
        session.merge(
            EventRecord(
                id=event.id,
                event_type=event.event_type.value,
                occurred_at=event.occurred_at,
                source_uri=event.source.source_uri,
                collector=event.source.collector,
                confidence=event.confidence,
                payload=event.to_dict(),
            )
        )
        session.commit()

    assert repository.graph_index_health().indexed_event_count == 0

    health = repository.ensure_graph_indexes()

    assert health.is_current
    assert repository.events_for_entity("technology:python") == (event,)


def test_sqlalchemy_repository_orders_and_paginates_events() -> None:
    engine = create_sqlite_engine()
    create_schema(engine)
    repository = EventRepository(session_factory(engine))
    older = _sample_event(
        occurred_at=datetime(2026, 1, 1, tzinfo=UTC),
        technology_label="Python",
    )
    newer = _sample_event(
        occurred_at=datetime(2026, 2, 1, tzinfo=UTC),
        technology_label="TypeScript",
    )

    repository.add_events((newer, older))

    assert [event.id for event in repository.all_events()] == [older.id, newer.id]
    assert [event.id for event in repository.list_events(descending=True)] == [
        newer.id,
        older.id,
    ]
    assert repository.list_events(limit=1, offset=1, descending=True)[0].id == older.id


def test_sqlalchemy_repository_filters_and_counts_events() -> None:
    engine = create_sqlite_engine()
    create_schema(engine)
    repository = EventRepository(session_factory(engine))
    python = _sample_event(
        occurred_at=datetime(2026, 1, 1, tzinfo=UTC),
        technology_label="Python",
        source_uri="file:///tmp/app/pyproject.toml",
        confidence=0.95,
    )
    photo = _sample_event(
        occurred_at=datetime(2026, 2, 1, tzinfo=UTC),
        technology_label="Camera",
        event_type=EventType.PHOTO_CAPTURED,
        collector="photo_exif",
        source_uri="file:///photos/vacation.jpg",
        confidence=0.75,
    )
    document = _sample_event(
        occurred_at=datetime(2026, 3, 1, tzinfo=UTC),
        technology_label="Memo",
        event_type=EventType.DOCUMENT_OBSERVED,
        collector="documents",
        source_uri="file:///docs/memo.md",
        confidence=0.55,
    )
    typescript = _sample_event(
        occurred_at=datetime(2026, 4, 1, tzinfo=UTC),
        technology_label="TypeScript",
        source_uri="file:///tmp/app/package.json",
        confidence=0.85,
    )

    repository.add_events((photo, python, typescript, document))

    assert repository.query_events(EventQuery(event_type=EventType.PHOTO_CAPTURED.value)) == (
        photo,
    )
    assert repository.query_events(EventQuery(collector="documents")) == (document,)
    assert repository.query_events(EventQuery(source_contains="photos")) == (photo,)
    assert repository.query_events(EventQuery(min_confidence=0.9)) == (python,)
    assert repository.query_events(
        EventQuery(
            occurred_after=datetime(2026, 1, 31, tzinfo=UTC),
            occurred_before=datetime(2026, 3, 15, tzinfo=UTC),
        )
    ) == (document, photo)
    assert repository.query_events(
        EventQuery(limit=1, offset=1, collector="development_sources")
    ) == (python,)
    assert repository.count_events(EventQuery(limit=1, collector="development_sources")) == 2


def test_sqlite_repository_supports_sessions_across_threads(tmp_path) -> None:
    engine = create_sqlite_engine(tmp_path / "chroniclex.sqlite3")
    create_schema(engine)
    repository = EventRepository(session_factory(engine))
    event = _sample_event()

    with ThreadPoolExecutor(max_workers=1) as executor:
        executor.submit(repository.add_events, (event,)).result()

    assert repository.count() == 1
    assert repository.list_events()[0].id == event.id
