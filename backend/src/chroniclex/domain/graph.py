"""In-memory event graph index."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from threading import RLock

from chroniclex.core.time import ensure_utc
from chroniclex.domain.events import EntityRef, LifeEvent, Relationship, RelationshipType


@dataclass(frozen=True, slots=True)
class GraphEdge:
    """A relationship indexed with the event that asserted it."""

    source_key: str
    target_key: str
    relationship_type: RelationshipType
    event_id: str
    confidence: float


class EventGraph:
    """A lightweight graph index for local reasoning and tests.

    The graph stores canonical events plus derived entity and edge indexes. It deliberately
    avoids a heavy graph dependency so the storage contract can be stabilized before selecting
    a graph engine.
    """

    def __init__(self) -> None:
        self._lock = RLock()
        self._events: dict[str, LifeEvent] = {}
        self._entities: dict[str, EntityRef] = {}
        self._edges_by_source: dict[str, list[GraphEdge]] = defaultdict(list)
        self._event_edges: dict[str, list[GraphEdge]] = defaultdict(list)

    def add_event(self, event: LifeEvent) -> None:
        with self._lock:
            self._add_event_unlocked(event)

    def add_events(self, events: Iterable[LifeEvent]) -> None:
        with self._lock:
            for event in events:
                self._add_event_unlocked(event)

    def _add_event_unlocked(self, event: LifeEvent) -> None:
        self._events[event.id] = event
        for entity in event.entities:
            self._entities[entity.key] = entity
        self._replace_event_edges(event)

    def _replace_event_edges(self, event: LifeEvent) -> None:
        old_edges = self._event_edges.pop(event.id, [])
        if old_edges:
            for edge in old_edges:
                self._edges_by_source[edge.source_key] = [
                    candidate
                    for candidate in self._edges_by_source[edge.source_key]
                    if candidate.event_id != event.id
                ]

        new_edges = [
            self._edge_from_relationship(event.id, relationship)
            for relationship in event.relationships
        ]
        self._event_edges[event.id] = new_edges
        for edge in new_edges:
            self._edges_by_source[edge.source_key].append(edge)

    @staticmethod
    def _edge_from_relationship(event_id: str, relationship: Relationship) -> GraphEdge:
        return GraphEdge(
            source_key=relationship.source.key,
            target_key=relationship.target.key,
            relationship_type=relationship.relationship_type,
            event_id=event_id,
            confidence=relationship.confidence,
        )

    def get_event(self, event_id: str) -> LifeEvent | None:
        with self._lock:
            return self._events.get(event_id)

    def events(self) -> tuple[LifeEvent, ...]:
        with self._lock:
            return tuple(sorted(self._events.values(), key=lambda event: event.occurred_at))

    def query_range(self, start: datetime, end: datetime) -> tuple[LifeEvent, ...]:
        start_utc = ensure_utc(start)
        end_utc = ensure_utc(end)
        with self._lock:
            return tuple(
                event
                for event in self.events()
                if start_utc <= event.occurred_at <= end_utc
            )

    def entities(self) -> tuple[EntityRef, ...]:
        with self._lock:
            return tuple(
                sorted(
                    self._entities.values(),
                    key=lambda entity: (entity.kind.value, entity.label),
                )
            )

    def find_entity(self, key: str) -> EntityRef | None:
        with self._lock:
            return self._entities.get(key)

    def relationships_for(self, source_key: str) -> tuple[GraphEdge, ...]:
        with self._lock:
            return tuple(self._edges_by_source.get(source_key, ()))

    def relationship_count(self) -> int:
        with self._lock:
            return sum(len(edges) for edges in self._edges_by_source.values())
