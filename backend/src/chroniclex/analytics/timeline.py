"""Evidence-preserving yearly analytics over Chronicle X events."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from chroniclex.core.time import ensure_utc, utc_now
from chroniclex.domain.events import EntityRef, EntityType, EventType, LifeEvent

ANALYTICS_TIMELINE_NAME = "chroniclex_yearly_timeline"
ANALYTICS_TIMELINE_VERSION = "0.1.0"

_INFERRED_EVENT_TYPES = {
    EventType.LIFE_CHAPTER_DETECTED,
    EventType.PROJECT_DORMANCY_DETECTED,
    EventType.NARRATIVE_GENERATED,
}
_INTEREST_ENTITY_TYPES = {
    EntityType.TECHNOLOGY,
    EntityType.TOPIC,
    EntityType.WEBSITE,
}
_SYNTHETIC_TOPIC_METADATA_KEYS = (
    "category",
    "document_kind",
    "photo_format",
    "browser",
)


@dataclass(frozen=True, slots=True)
class TimelineAnalyticsConfig:
    """Controls for bounded, deterministic timeline aggregation."""

    top_limit: int = 8
    include_inferred: bool = False

    def __post_init__(self) -> None:
        if self.top_limit < 1:
            raise ValueError("top_limit must be positive")

    def to_dict(self) -> dict[str, int | bool]:
        return {
            "top_limit": self.top_limit,
            "include_inferred": self.include_inferred,
        }


@dataclass(frozen=True, slots=True)
class TimelineAnalyticsResult:
    """Yearly timeline rows plus totals and provenance diagnostics."""

    generated_at: datetime
    years: tuple[Mapping[str, Any], ...]
    totals: Mapping[str, Any]
    warnings: tuple[str, ...]
    stats: Mapping[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "analytics": ANALYTICS_TIMELINE_NAME,
            "analytics_version": ANALYTICS_TIMELINE_VERSION,
            "generated_at": self.generated_at.isoformat(),
            "years": [dict(year) for year in self.years],
            "totals": dict(self.totals),
            "warnings": list(self.warnings),
            "stats": dict(self.stats),
        }


@dataclass(frozen=True, slots=True)
class _Signal:
    kind: str
    key: str
    label: str


@dataclass(slots=True)
class _SignalAccumulator:
    signal: _Signal
    event_ids: list[str]
    confidence_sum: float = 0.0

    def add(self, event: LifeEvent) -> None:
        self.event_ids.append(event.id)
        self.confidence_sum += event.confidence

    @property
    def event_count(self) -> int:
        return len(self.event_ids)

    @property
    def average_confidence(self) -> float:
        if not self.event_ids:
            return 0.0
        return round(self.confidence_sum / len(self.event_ids), 4)


class TimelineAnalyticsService:
    """Build yearly interest/project timelines without reading raw artifacts."""

    def __init__(self, config: TimelineAnalyticsConfig | None = None) -> None:
        self.config = config or TimelineAnalyticsConfig()

    def summarize(
        self,
        events: Iterable[LifeEvent],
        *,
        generated_at: datetime | None = None,
    ) -> TimelineAnalyticsResult:
        generated = ensure_utc(generated_at) if generated_at else utc_now()
        considered_events = tuple(
            sorted(events, key=lambda event: (event.occurred_at, event.id))
        )
        source_events = tuple(
            event
            for event in considered_events
            if self.config.include_inferred or event.event_type not in _INFERRED_EVENT_TYPES
        )
        warnings: list[str] = []
        if not source_events:
            warnings.append("timeline analytics skipped: no source events available")

        events_by_year: dict[int, list[LifeEvent]] = {}
        for event in source_events:
            events_by_year.setdefault(event.occurred_at.year, []).append(event)

        years = tuple(
            _year_row(year, tuple(events_by_year[year]), self.config)
            for year in sorted(events_by_year)
        )
        totals = _totals_row(source_events, years, self.config)
        return TimelineAnalyticsResult(
            generated_at=generated,
            years=years,
            totals=totals,
            warnings=tuple(warnings),
            stats={
                "analytics": ANALYTICS_TIMELINE_NAME,
                "analytics_version": ANALYTICS_TIMELINE_VERSION,
                "source_events_considered": len(considered_events),
                "source_events_used": len(source_events),
                "inferred_events_excluded": len(considered_events) - len(source_events),
                "years": len(years),
                "config": self.config.to_dict(),
            },
        )


def _year_row(
    year: int,
    events: tuple[LifeEvent, ...],
    config: TimelineAnalyticsConfig,
) -> dict[str, Any]:
    project_signals, interest_signals = _aggregate_signals(events)
    return {
        "year": year,
        "event_count": len(events),
        "source_event_ids": [event.id for event in events],
        "first_event_at": events[0].occurred_at.isoformat(),
        "last_event_at": events[-1].occurred_at.isoformat(),
        "average_confidence": _average_confidence(events),
        "event_type_counts": _counter_rows(Counter(event.event_type.value for event in events)),
        "collector_counts": _counter_rows(Counter(event.source.collector for event in events)),
        "top_projects": _ranked_signal_rows(project_signals, config.top_limit),
        "top_interests": _ranked_signal_rows(interest_signals, config.top_limit),
    }


def _totals_row(
    events: tuple[LifeEvent, ...],
    years: tuple[Mapping[str, Any], ...],
    config: TimelineAnalyticsConfig,
) -> dict[str, Any]:
    project_signals, interest_signals = _aggregate_signals(events)
    first_year = years[0]["year"] if years else None
    last_year = years[-1]["year"] if years else None
    return {
        "event_count": len(events),
        "year_count": len(years),
        "first_year": first_year,
        "last_year": last_year,
        "source_event_ids": [event.id for event in events],
        "average_confidence": _average_confidence(events),
        "event_type_counts": _counter_rows(Counter(event.event_type.value for event in events)),
        "collector_counts": _counter_rows(Counter(event.source.collector for event in events)),
        "top_projects": _ranked_signal_rows(project_signals, config.top_limit),
        "top_interests": _ranked_signal_rows(interest_signals, config.top_limit),
    }


def _aggregate_signals(
    events: tuple[LifeEvent, ...],
) -> tuple[dict[_Signal, _SignalAccumulator], dict[_Signal, _SignalAccumulator]]:
    project_signals: dict[_Signal, _SignalAccumulator] = {}
    interest_signals: dict[_Signal, _SignalAccumulator] = {}
    for event in events:
        for signal in _unique_signals(_project_signals_for_event(event)):
            project_signals.setdefault(
                signal,
                _SignalAccumulator(signal=signal, event_ids=[]),
            ).add(event)
        for signal in _unique_signals(_interest_signals_for_event(event)):
            interest_signals.setdefault(
                signal,
                _SignalAccumulator(signal=signal, event_ids=[]),
            ).add(event)
    return project_signals, interest_signals


def _project_signals_for_event(event: LifeEvent) -> tuple[_Signal, ...]:
    return tuple(_signal_from_entity(entity) for entity in event.entities if _is_project(entity))


def _interest_signals_for_event(event: LifeEvent) -> tuple[_Signal, ...]:
    signals = [
        _signal_from_entity(entity)
        for entity in event.entities
        if entity.kind in _INTEREST_ENTITY_TYPES
    ]
    technology = event.metadata.get("technology")
    if isinstance(technology, str) and technology:
        signals.append(
            _Signal(
                kind=EntityType.TECHNOLOGY.value,
                key=f"technology:{technology.lower()}",
                label=technology,
            )
        )
    domain = event.metadata.get("domain")
    if isinstance(domain, str) and domain:
        signals.append(
            _Signal(kind=EntityType.WEBSITE.value, key=f"website:{domain.lower()}", label=domain)
        )
    for key in _SYNTHETIC_TOPIC_METADATA_KEYS:
        value = event.metadata.get(key)
        if isinstance(value, str) and value:
            signals.append(
                _Signal(
                    kind=EntityType.TOPIC.value,
                    key=f"metadata:{key}:{value.lower()}",
                    label=value,
                )
            )
    return tuple(signals)


def _is_project(entity: EntityRef) -> bool:
    return entity.kind == EntityType.PROJECT


def _signal_from_entity(entity: EntityRef) -> _Signal:
    return _Signal(kind=entity.kind.value, key=entity.key, label=entity.label)


def _unique_signals(signals: Iterable[_Signal]) -> tuple[_Signal, ...]:
    return tuple(dict.fromkeys(signals))


def _ranked_signal_rows(
    signals: Mapping[_Signal, _SignalAccumulator],
    limit: int,
) -> list[dict[str, Any]]:
    return [
        _signal_row(accumulator)
        for accumulator in sorted(
            signals.values(),
            key=lambda item: (
                -item.event_count,
                item.signal.kind,
                item.signal.label.lower(),
                item.signal.key,
            ),
        )[:limit]
    ]


def _signal_row(accumulator: _SignalAccumulator) -> dict[str, Any]:
    return {
        "kind": accumulator.signal.kind,
        "key": accumulator.signal.key,
        "label": accumulator.signal.label,
        "event_count": accumulator.event_count,
        "source_event_ids": list(accumulator.event_ids),
        "average_confidence": accumulator.average_confidence,
    }


def _counter_rows(counter: Counter[str]) -> list[dict[str, int | str]]:
    return [
        {"value": value, "count": count}
        for value, count in sorted(counter.items(), key=lambda item: (-item[1], item[0]))
    ]


def _average_confidence(events: tuple[LifeEvent, ...]) -> float:
    if not events:
        return 0.0
    return round(sum(event.confidence for event in events) / len(events), 4)
