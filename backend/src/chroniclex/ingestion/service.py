"""Collector orchestration service."""

from __future__ import annotations

from dataclasses import dataclass

from chroniclex.collectors.base import CollectionContext, CollectionResult, CollectorRegistry
from chroniclex.domain.graph import EventGraph
from chroniclex.persistence.repository import EventRepository


@dataclass(slots=True)
class IngestionService:
    """Runs collectors and writes their normalized events into indexes and storage."""

    registry: CollectorRegistry
    graph: EventGraph
    repository: EventRepository | None = None

    def collect(self, collector_name: str, context: CollectionContext) -> CollectionResult:
        collector = self.registry.get(collector_name)
        result = collector.collect(context)
        if self.repository is not None:
            self.repository.add_events(result.events)
        self.graph.add_events(result.events)
        return result
