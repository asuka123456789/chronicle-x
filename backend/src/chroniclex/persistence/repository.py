"""Repository APIs over canonical event records."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Select, delete, func, or_, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.sql.elements import ColumnElement

from chroniclex.core.time import ensure_utc, utc_now
from chroniclex.domain.events import (
    EntityRef,
    EntityType,
    LifeEvent,
    Relationship,
    RelationshipType,
)
from chroniclex.persistence.models import (
    EntityRecord,
    EventEntityRecord,
    EventGraphIndexRecord,
    EventRecord,
    EventRelationshipRecord,
    SemanticVectorIndexRecord,
)


@dataclass(frozen=True, slots=True)
class EventQuery:
    """Repository-level event browsing query.

    The API and UI intentionally share this small query contract instead of growing ad-hoc
    arguments on every event-listing call. It keeps validation, ordering, pagination, and filter
    semantics in the persistence boundary where they can later be mapped to richer indexes.
    """

    limit: int | None = 100
    offset: int = 0
    descending: bool = True
    event_type: str | None = None
    collector: str | None = None
    source_contains: str | None = None
    min_confidence: float | None = None
    occurred_after: datetime | None = None
    occurred_before: datetime | None = None

    def __post_init__(self) -> None:
        if self.offset < 0:
            raise ValueError("offset must be non-negative")
        if self.limit is not None and self.limit < 1:
            raise ValueError("limit must be positive or None")
        if self.min_confidence is not None and not 0.0 <= self.min_confidence <= 1.0:
            raise ValueError("min_confidence must be between 0.0 and 1.0")

        occurred_after = _normalize_optional_datetime(self.occurred_after)
        occurred_before = _normalize_optional_datetime(self.occurred_before)
        object.__setattr__(self, "occurred_after", occurred_after)
        object.__setattr__(self, "occurred_before", occurred_before)

        if (
            occurred_after is not None
            and occurred_before is not None
            and occurred_after > occurred_before
        ):
            raise ValueError("occurred_after must be before or equal to occurred_before")


@dataclass(frozen=True, slots=True)
class RelationshipIndexRow:
    """A normalized relationship row linked back to the event that asserted it."""

    event_id: str
    position: int
    relationship: Relationship


@dataclass(frozen=True, slots=True)
class GraphIndexHealth:
    """Counts used to verify normalized graph indexes are populated."""

    event_count: int
    indexed_event_count: int
    entity_count: int
    event_entity_count: int
    relationship_count: int
    expected_event_entity_count: int
    expected_relationship_count: int

    @property
    def is_current(self) -> bool:
        return (
            self.event_count == self.indexed_event_count
            and self.event_entity_count == self.expected_event_entity_count
            and self.relationship_count == self.expected_relationship_count
        )


class EventRepository:
    """Store and retrieve immutable `LifeEvent` payloads."""

    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self._sessions = sessions

    def add_events(self, events: Iterable[LifeEvent]) -> None:
        with self._sessions() as session:
            for event in events:
                session.execute(
                    delete(SemanticVectorIndexRecord).where(
                        SemanticVectorIndexRecord.event_id == event.id
                    )
                )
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
                _replace_graph_indexes(session, event)
            session.commit()

    def rebuild_graph_indexes(self) -> None:
        """Rebuild normalized entity/relationship indexes from canonical event payloads."""

        with self._sessions() as session:
            session.execute(delete(EventRelationshipRecord))
            session.execute(delete(EventEntityRecord))
            session.execute(delete(EventGraphIndexRecord))
            session.execute(delete(EntityRecord))
            records = session.execute(select(EventRecord)).scalars().all()
            for record in records:
                _replace_graph_indexes(session, LifeEvent.from_dict(record.payload))
            session.commit()

    def graph_index_health(self) -> GraphIndexHealth:
        """Return normalized index counts for diagnostics and startup backfill checks."""

        with self._sessions() as session:
            return GraphIndexHealth(
                event_count=_count_table(session, EventRecord),
                indexed_event_count=_count_table(session, EventGraphIndexRecord),
                entity_count=_count_table(session, EntityRecord),
                event_entity_count=_count_table(session, EventEntityRecord),
                relationship_count=_count_table(session, EventRelationshipRecord),
                expected_event_entity_count=_sum_index_count(
                    session,
                    EventGraphIndexRecord.entity_count,
                ),
                expected_relationship_count=_sum_index_count(
                    session,
                    EventGraphIndexRecord.relationship_count,
                ),
            )

    def ensure_graph_indexes(self) -> GraphIndexHealth:
        """Backfill graph indexes if existing event rows predate normalized tables."""

        health = self.graph_index_health()
        if not health.is_current:
            self.rebuild_graph_indexes()
            return self.graph_index_health()
        return health

    def list_events(
        self,
        *,
        limit: int | None = 100,
        offset: int = 0,
        descending: bool = True,
    ) -> tuple[LifeEvent, ...]:
        """List persisted events with deterministic ordering.

        API consumers normally want newest-first paginated results. Graph rehydration uses
        oldest-first full loading so temporal queries and graph indexes are deterministic.
        """

        return self.query_events(
            EventQuery(limit=limit, offset=offset, descending=descending)
        )

    def query_events(self, query: EventQuery) -> tuple[LifeEvent, ...]:
        """Return events matching `query` with deterministic ordering and pagination."""

        statement = _event_statement(query)
        with self._sessions() as session:
            records = session.execute(statement).scalars().all()
        return tuple(LifeEvent.from_dict(record.payload) for record in records)

    def count_events(self, query: EventQuery | None = None) -> int:
        """Count events matching `query` filters, ignoring its pagination window."""

        statement = _count_statement(query or EventQuery(limit=None))
        with self._sessions() as session:
            return int(session.scalar(statement) or 0)

    def all_events(self) -> tuple[LifeEvent, ...]:
        """Load all events in chronological order for graph rehydration."""

        return self.list_events(limit=None, descending=False)

    def get_event(self, event_id: str) -> LifeEvent | None:
        """Return one persisted event by stable identifier."""

        with self._sessions() as session:
            record = session.get(EventRecord, event_id)
        if record is None:
            return None
        return LifeEvent.from_dict(record.payload)

    def count(self) -> int:
        return self.count_events(EventQuery(limit=None))

    def get_entity(self, entity_key: str) -> EntityRef | None:
        """Return one normalized graph entity by stable key."""

        with self._sessions() as session:
            record = session.get(EntityRecord, entity_key)
        return _entity_from_record(record) if record is not None else None

    def list_entities(
        self,
        *,
        kind: EntityType | str | None = None,
        limit: int | None = 100,
        offset: int = 0,
    ) -> tuple[EntityRef, ...]:
        """List normalized graph entities without scanning event JSON payloads."""

        _validate_limit_offset(limit=limit, offset=offset)
        statement = select(EntityRecord).order_by(
            EntityRecord.kind.asc(),
            EntityRecord.label.asc(),
            EntityRecord.key.asc(),
        )
        if kind is not None:
            statement = statement.where(EntityRecord.kind == EntityType(kind).value)
        statement = statement.offset(offset)
        if limit is not None:
            statement = statement.limit(limit)
        with self._sessions() as session:
            records = session.execute(statement).scalars().all()
        return tuple(_entity_from_record(record) for record in records)

    def count_entities(self, *, kind: EntityType | str | None = None) -> int:
        """Count normalized graph entities, optionally by kind."""

        statement = select(func.count()).select_from(EntityRecord)
        if kind is not None:
            statement = statement.where(EntityRecord.kind == EntityType(kind).value)
        with self._sessions() as session:
            return int(session.scalar(statement) or 0)

    def events_for_entity(
        self,
        entity_key: str,
        *,
        limit: int | None = 100,
        offset: int = 0,
        descending: bool = True,
        include_relationships: bool = True,
    ) -> tuple[LifeEvent, ...]:
        """Return events mentioning or relating to a normalized entity."""

        _validate_limit_offset(limit=limit, offset=offset)
        occurred_order = (
            EventRecord.occurred_at.desc() if descending else EventRecord.occurred_at.asc()
        )
        statement = (
            select(EventRecord)
            .where(_event_touches_entity_filter(entity_key, include_relationships))
            .order_by(occurred_order, EventRecord.id.asc())
            .offset(offset)
        )
        if limit is not None:
            statement = statement.limit(limit)
        with self._sessions() as session:
            records = session.execute(statement).scalars().all()
        return tuple(LifeEvent.from_dict(record.payload) for record in records)

    def count_events_for_entity(
        self,
        entity_key: str,
        *,
        include_relationships: bool = True,
    ) -> int:
        """Count events mentioning or relating to a normalized entity."""

        statement = (
            select(func.count())
            .select_from(EventRecord)
            .where(_event_touches_entity_filter(entity_key, include_relationships))
        )
        with self._sessions() as session:
            return int(session.scalar(statement) or 0)

    def relationships_for_entity(
        self,
        entity_key: str,
        *,
        relationship_type: RelationshipType | str | None = None,
        limit: int | None = 100,
        offset: int = 0,
        descending: bool = True,
    ) -> tuple[RelationshipIndexRow, ...]:
        """Return normalized event-backed relationships touching an entity."""

        _validate_limit_offset(limit=limit, offset=offset)
        occurred_order = (
            EventRecord.occurred_at.desc() if descending else EventRecord.occurred_at.asc()
        )
        statement = (
            select(EventRelationshipRecord)
            .join(EventRecord, EventRelationshipRecord.event_id == EventRecord.id)
            .where(
                or_(
                    EventRelationshipRecord.source_key == entity_key,
                    EventRelationshipRecord.target_key == entity_key,
                )
            )
            .order_by(
                occurred_order,
                EventRelationshipRecord.event_id.asc(),
                EventRelationshipRecord.position.asc(),
            )
            .offset(offset)
        )
        if relationship_type is not None:
            statement = statement.where(
                EventRelationshipRecord.relationship_type
                == RelationshipType(relationship_type).value
            )
        if limit is not None:
            statement = statement.limit(limit)
        with self._sessions() as session:
            records = session.execute(statement).scalars().all()
        return tuple(_relationship_index_row(record) for record in records)

    def count_relationships(
        self,
        *,
        entity_key: str | None = None,
        relationship_type: RelationshipType | str | None = None,
    ) -> int:
        """Count normalized event-backed relationships."""

        statement = select(func.count()).select_from(EventRelationshipRecord)
        if entity_key is not None:
            statement = statement.where(
                or_(
                    EventRelationshipRecord.source_key == entity_key,
                    EventRelationshipRecord.target_key == entity_key,
                )
            )
        if relationship_type is not None:
            statement = statement.where(
                EventRelationshipRecord.relationship_type
                == RelationshipType(relationship_type).value
            )
        with self._sessions() as session:
            return int(session.scalar(statement) or 0)


def _normalize_optional_datetime(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return ensure_utc(value)


def _event_filters(query: EventQuery) -> tuple[ColumnElement[bool], ...]:
    filters: list[ColumnElement[bool]] = []
    if query.event_type:
        filters.append(EventRecord.event_type == query.event_type)
    if query.collector:
        filters.append(EventRecord.collector == query.collector)
    if query.source_contains:
        filters.append(EventRecord.source_uri.contains(query.source_contains, autoescape=True))
    if query.min_confidence is not None:
        filters.append(EventRecord.confidence >= query.min_confidence)
    if query.occurred_after is not None:
        filters.append(EventRecord.occurred_at >= query.occurred_after)
    if query.occurred_before is not None:
        filters.append(EventRecord.occurred_at <= query.occurred_before)
    return tuple(filters)


def _event_statement(query: EventQuery) -> Select[tuple[EventRecord]]:
    occurred_order = (
        EventRecord.occurred_at.desc() if query.descending else EventRecord.occurred_at.asc()
    )
    statement: Select[tuple[EventRecord]] = (
        select(EventRecord)
        .where(*_event_filters(query))
        .order_by(occurred_order, EventRecord.id.asc())
        .offset(query.offset)
    )
    if query.limit is not None:
        statement = statement.limit(query.limit)
    return statement


def _count_statement(query: EventQuery) -> Select[tuple[int]]:
    return select(func.count()).select_from(EventRecord).where(*_event_filters(query))


def _event_touches_entity_filter(
    entity_key: str,
    include_relationships: bool,
) -> ColumnElement[bool]:
    direct_event_ids = select(EventEntityRecord.event_id).where(
        EventEntityRecord.entity_key == entity_key
    )
    filters: list[ColumnElement[bool]] = [EventRecord.id.in_(direct_event_ids)]
    if include_relationships:
        relationship_event_ids = select(EventRelationshipRecord.event_id).where(
            or_(
                EventRelationshipRecord.source_key == entity_key,
                EventRelationshipRecord.target_key == entity_key,
            )
        )
        filters.append(EventRecord.id.in_(relationship_event_ids))
    return or_(*filters)


def _replace_graph_indexes(session: Session, event: LifeEvent) -> None:
    old_entity_keys = _indexed_entity_keys(session, event.id)
    session.execute(
        delete(EventRelationshipRecord).where(EventRelationshipRecord.event_id == event.id)
    )
    session.execute(delete(EventEntityRecord).where(EventEntityRecord.event_id == event.id))
    session.execute(
        delete(EventGraphIndexRecord).where(EventGraphIndexRecord.event_id == event.id)
    )

    all_entities = _entities_for_index(event)
    for entity in all_entities.values():
        session.merge(
            EntityRecord(
                key=entity.key,
                kind=entity.kind.value,
                label=entity.label,
            )
        )

    direct_entities = _direct_entities_for_event(event)
    for entity in direct_entities.values():
        session.add(
            EventEntityRecord(
                event_id=event.id,
                entity_key=entity.key,
                entity_kind=entity.kind.value,
                entity_label=entity.label,
            )
        )

    for position, relationship in enumerate(event.relationships):
        session.add(
            EventRelationshipRecord(
                event_id=event.id,
                position=position,
                source_key=relationship.source.key,
                source_kind=relationship.source.kind.value,
                source_label=relationship.source.label,
                target_key=relationship.target.key,
                target_kind=relationship.target.kind.value,
                target_label=relationship.target.label,
                relationship_type=relationship.relationship_type.value,
                confidence=relationship.confidence,
            )
        )

    session.add(
        EventGraphIndexRecord(
            event_id=event.id,
            indexed_at=utc_now(),
            entity_count=len(direct_entities),
            relationship_count=len(event.relationships),
        )
    )
    _delete_orphan_entities(session, old_entity_keys - set(all_entities))


def _indexed_entity_keys(session: Session, event_id: str) -> set[str]:
    direct_keys = set(
        session.execute(
            select(EventEntityRecord.entity_key).where(EventEntityRecord.event_id == event_id)
        )
        .scalars()
        .all()
    )
    relationship_rows = session.execute(
        select(
            EventRelationshipRecord.source_key,
            EventRelationshipRecord.target_key,
        ).where(EventRelationshipRecord.event_id == event_id)
    ).all()
    for source_key, target_key in relationship_rows:
        direct_keys.add(source_key)
        direct_keys.add(target_key)
    return direct_keys


def _delete_orphan_entities(session: Session, entity_keys: set[str]) -> None:
    for entity_key in entity_keys:
        direct_count = session.scalar(
            select(func.count())
            .select_from(EventEntityRecord)
            .where(EventEntityRecord.entity_key == entity_key)
        )
        source_count = session.scalar(
            select(func.count())
            .select_from(EventRelationshipRecord)
            .where(EventRelationshipRecord.source_key == entity_key)
        )
        target_count = session.scalar(
            select(func.count())
            .select_from(EventRelationshipRecord)
            .where(EventRelationshipRecord.target_key == entity_key)
        )
        if not direct_count and not source_count and not target_count:
            session.execute(delete(EntityRecord).where(EntityRecord.key == entity_key))


def _entities_for_index(event: LifeEvent) -> dict[str, EntityRef]:
    entities = _direct_entities_for_event(event)
    for relationship in event.relationships:
        entities.setdefault(relationship.source.key, relationship.source)
        entities.setdefault(relationship.target.key, relationship.target)
    return entities


def _direct_entities_for_event(event: LifeEvent) -> dict[str, EntityRef]:
    return {entity.key: entity for entity in event.entities}


def _entity_from_record(record: EntityRecord) -> EntityRef:
    return EntityRef(
        kind=EntityType(record.kind),
        key=record.key,
        label=record.label,
    )


def _relationship_index_row(record: EventRelationshipRecord) -> RelationshipIndexRow:
    return RelationshipIndexRow(
        event_id=record.event_id,
        position=record.position,
        relationship=Relationship(
            source=EntityRef(
                kind=EntityType(record.source_kind),
                key=record.source_key,
                label=record.source_label,
            ),
            target=EntityRef(
                kind=EntityType(record.target_kind),
                key=record.target_key,
                label=record.target_label,
            ),
            relationship_type=RelationshipType(record.relationship_type),
            confidence=record.confidence,
        ),
    )


def _count_table(session: Session, model: type[object]) -> int:
    return int(session.scalar(select(func.count()).select_from(model)) or 0)


def _sum_index_count(session: Session, column: Any) -> int:
    return int(session.scalar(select(func.coalesce(func.sum(column), 0))) or 0)


def _validate_limit_offset(*, limit: int | None, offset: int) -> None:
    if offset < 0:
        raise ValueError("offset must be non-negative")
    if limit is not None and limit < 1:
        raise ValueError("limit must be positive or None")
