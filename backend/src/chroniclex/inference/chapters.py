"""Explainable life-chapter detection over persisted Chronicle X events.

The detector intentionally uses deterministic metadata/graph signals instead of opaque LLM
summaries. It can therefore run locally, be regression-tested, and attach every inferred chapter
to the source event identifiers that caused it.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from statistics import median
from typing import Any

from chroniclex.core.ids import stable_event_id
from chroniclex.core.time import ensure_utc, utc_now
from chroniclex.domain.events import (
    EntityRef,
    EntityType,
    EventType,
    Evidence,
    LifeEvent,
    Relationship,
    RelationshipType,
)

CHAPTER_DETECTOR_NAME = "chroniclex_chapter_detector"
CHAPTER_DETECTOR_VERSION = "0.1.0"
CHAPTER_DETECTOR_COLLECTOR = "chapter_detector"
_INFERRED_EVENT_TYPES = {
    EventType.LIFE_CHAPTER_DETECTED,
    EventType.PROJECT_DORMANCY_DETECTED,
    EventType.NARRATIVE_GENERATED,
}
_PROJECT_ENTITY_TYPES = {EntityType.PROJECT}
_TOPIC_ENTITY_TYPES = {
    EntityType.TOPIC,
    EntityType.TECHNOLOGY,
    EntityType.WEBSITE,
    EntityType.DOCUMENT,
}


@dataclass(frozen=True, slots=True)
class ChapterDetectionConfig:
    """Tunable, deterministic segmentation thresholds."""

    min_events_per_chapter: int = 2
    max_gap: timedelta = timedelta(days=14)
    topic_shift_threshold: float = 0.72
    density_gap_multiplier: float = 3.0
    min_density_gap: timedelta = timedelta(hours=24)
    max_chapters: int = 100

    def __post_init__(self) -> None:
        if self.min_events_per_chapter < 1:
            raise ValueError("min_events_per_chapter must be positive")
        if self.max_gap <= timedelta(0):
            raise ValueError("max_gap must be positive")
        if not 0.0 <= self.topic_shift_threshold <= 1.0:
            raise ValueError("topic_shift_threshold must be between 0.0 and 1.0")
        if self.density_gap_multiplier < 1.0:
            raise ValueError("density_gap_multiplier must be at least 1.0")
        if self.min_density_gap <= timedelta(0):
            raise ValueError("min_density_gap must be positive")
        if self.max_chapters < 1:
            raise ValueError("max_chapters must be positive")

    def to_dict(self) -> dict[str, int | float]:
        return {
            "min_events_per_chapter": self.min_events_per_chapter,
            "max_gap_seconds": int(self.max_gap.total_seconds()),
            "topic_shift_threshold": self.topic_shift_threshold,
            "density_gap_multiplier": self.density_gap_multiplier,
            "min_density_gap_seconds": int(self.min_density_gap.total_seconds()),
            "max_chapters": self.max_chapters,
        }


@dataclass(frozen=True, slots=True)
class ChapterDetectionResult:
    """Detected chapter events plus non-destructive diagnostics."""

    chapters: tuple[LifeEvent, ...]
    warnings: tuple[str, ...]
    stats: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class _EntitySignal:
    key: str
    label: str
    kind: EntityType


@dataclass(frozen=True, slots=True)
class _EventFeatures:
    event: LifeEvent
    project_signals: tuple[_EntitySignal, ...]
    topic_signals: tuple[_EntitySignal, ...]

    @property
    def project_keys(self) -> frozenset[str]:
        return frozenset(signal.key for signal in self.project_signals)

    @property
    def topic_keys(self) -> frozenset[str]:
        return frozenset(signal.key for signal in self.topic_signals)


@dataclass(frozen=True, slots=True)
class _ChapterSegment:
    features: tuple[_EventFeatures, ...]
    start_boundary_reasons: tuple[str, ...]
    end_boundary_reasons: tuple[str, ...]


class ChapterDetector:
    """Segment events into explainable life chapters."""

    def __init__(self, config: ChapterDetectionConfig | None = None) -> None:
        self.config = config or ChapterDetectionConfig()

    def detect(
        self,
        events: Iterable[LifeEvent],
        *,
        observed_at: datetime | None = None,
    ) -> ChapterDetectionResult:
        observed = ensure_utc(observed_at) if observed_at else utc_now()
        source_events = tuple(
            sorted(
                (event for event in events if event.event_type not in _INFERRED_EVENT_TYPES),
                key=lambda event: (event.occurred_at, event.id),
            )
        )
        features = tuple(_features_for_event(event) for event in source_events)
        warnings: list[str] = []
        if len(features) < self.config.min_events_per_chapter:
            warnings.append(
                "chapter detection skipped: fewer source events than min_events_per_chapter"
            )
            return ChapterDetectionResult(
                chapters=(),
                warnings=tuple(warnings),
                stats=self._stats(
                    source_events_considered=len(source_events),
                    source_events_used=0,
                    chapters_detected=0,
                ),
            )

        segments = _segments_from_features(features, self.config)
        if len(segments) > self.config.max_chapters:
            warnings.append(
                "chapter detection truncated after reaching "
                f"max_chapters={self.config.max_chapters}"
            )
            segments = segments[: self.config.max_chapters]

        chapters = tuple(_chapter_event(segment, self.config, observed) for segment in segments)
        return ChapterDetectionResult(
            chapters=chapters,
            warnings=tuple(warnings),
            stats=self._stats(
                source_events_considered=len(source_events),
                source_events_used=sum(
                    len(segment.features)
                    for segment in segments
                    if len(segment.features) >= self.config.min_events_per_chapter
                ),
                chapters_detected=len(chapters),
            ),
        )

    def _stats(
        self,
        *,
        source_events_considered: int,
        source_events_used: int,
        chapters_detected: int,
    ) -> dict[str, Any]:
        return {
            "detector": CHAPTER_DETECTOR_NAME,
            "detector_version": CHAPTER_DETECTOR_VERSION,
            "source_events_considered": source_events_considered,
            "source_events_used": source_events_used,
            "chapters_detected": chapters_detected,
            "config": self.config.to_dict(),
        }


def _segments_from_features(
    features: tuple[_EventFeatures, ...],
    config: ChapterDetectionConfig,
) -> tuple[_ChapterSegment, ...]:
    segments: list[_ChapterSegment] = []
    current: list[_EventFeatures] = []
    start_boundary_reasons: tuple[str, ...] = ("start_of_timeline",)

    for feature in features:
        reasons = _boundary_reasons(current, feature, config)
        if reasons and len(current) >= config.min_events_per_chapter:
            segments.append(
                _ChapterSegment(
                    features=tuple(current),
                    start_boundary_reasons=start_boundary_reasons,
                    end_boundary_reasons=reasons,
                )
            )
            current = [feature]
            start_boundary_reasons = reasons
            continue
        current.append(feature)

    if len(current) >= config.min_events_per_chapter:
        segments.append(
            _ChapterSegment(
                features=tuple(current),
                start_boundary_reasons=start_boundary_reasons,
                end_boundary_reasons=("end_of_timeline",),
            )
        )
    return tuple(segments)


def _boundary_reasons(
    current: list[_EventFeatures],
    candidate: _EventFeatures,
    config: ChapterDetectionConfig,
) -> tuple[str, ...]:
    if not current:
        return ()

    reasons: list[str] = []
    previous = current[-1]
    gap = candidate.event.occurred_at - previous.event.occurred_at
    if gap > config.max_gap:
        reasons.append("time_gap")
    if _density_drop(current, gap, config):
        reasons.append("density_drop")

    current_projects = _combined_project_keys(current)
    if (
        len(current) >= config.min_events_per_chapter
        and current_projects
        and candidate.project_keys
        and current_projects.isdisjoint(candidate.project_keys)
    ):
        reasons.append("project_transition")

    current_topics = _combined_topic_keys(current)
    if current_topics and candidate.topic_keys:
        topic_distance = _jaccard_distance(current_topics, candidate.topic_keys)
        if topic_distance >= config.topic_shift_threshold:
            reasons.append("topic_transition")

    return tuple(dict.fromkeys(reasons))


def _density_drop(
    current: list[_EventFeatures],
    candidate_gap: timedelta,
    config: ChapterDetectionConfig,
) -> bool:
    if len(current) < 3:
        return False
    gaps = [
        current[index].event.occurred_at - current[index - 1].event.occurred_at
        for index in range(1, len(current))
    ]
    median_gap_seconds = float(median(gap.total_seconds() for gap in gaps))
    threshold_seconds = max(
        config.min_density_gap.total_seconds(),
        median_gap_seconds * config.density_gap_multiplier,
    )
    return candidate_gap.total_seconds() >= threshold_seconds


def _combined_project_keys(features: list[_EventFeatures]) -> frozenset[str]:
    return frozenset(key for feature in features for key in feature.project_keys)


def _combined_topic_keys(features: list[_EventFeatures]) -> frozenset[str]:
    return frozenset(key for feature in features for key in feature.topic_keys)


def _jaccard_distance(left: frozenset[str], right: frozenset[str]) -> float:
    union = left | right
    if not union:
        return 0.0
    return 1.0 - (len(left & right) / len(union))


def _features_for_event(event: LifeEvent) -> _EventFeatures:
    project_signals = tuple(
        _signal_from_entity(entity)
        for entity in event.entities
        if entity.kind in _PROJECT_ENTITY_TYPES
    )
    topic_signals = tuple(
        _signal_from_entity(entity)
        for entity in event.entities
        if entity.kind in _TOPIC_ENTITY_TYPES
    )
    synthetic_topics = _synthetic_topic_signals(event)
    return _EventFeatures(
        event=event,
        project_signals=project_signals,
        topic_signals=tuple(dict.fromkeys((*topic_signals, *synthetic_topics))),
    )


def _signal_from_entity(entity: EntityRef) -> _EntitySignal:
    return _EntitySignal(key=entity.key, label=entity.label, kind=entity.kind)


def _synthetic_topic_signals(event: LifeEvent) -> tuple[_EntitySignal, ...]:
    signals = [
        _EntitySignal(
            key=f"event-type:{event.event_type.value}",
            label=event.event_type.value,
            kind=EntityType.TOPIC,
        ),
        _EntitySignal(
            key=f"collector:{event.source.collector}",
            label=event.source.collector,
            kind=EntityType.TOPIC,
        ),
    ]
    for key in ("category", "document_kind", "photo_format", "browser", "domain"):
        value = event.metadata.get(key)
        if isinstance(value, str) and value:
            signals.append(
                _EntitySignal(
                    key=f"metadata:{key}:{value.lower()}",
                    label=value,
                    kind=EntityType.TOPIC,
                )
            )
    return tuple(signals)


def _chapter_event(
    segment: _ChapterSegment,
    config: ChapterDetectionConfig,
    observed_at: datetime,
) -> LifeEvent:
    source_events = tuple(feature.event for feature in segment.features)
    start_at = source_events[0].occurred_at
    end_at = source_events[-1].occurred_at
    topic_counts = _signal_counts(feature.topic_signals for feature in segment.features)
    project_counts = _signal_counts(feature.project_signals for feature in segment.features)
    primary_topics = _ranked_signals(topic_counts, limit=5)
    primary_projects = _ranked_signals(project_counts, limit=5)
    chapter_label = _chapter_label(start_at, end_at, primary_projects, primary_topics)
    chapter_entity = EntityRef(
        kind=EntityType.CHAPTER,
        key=_chapter_entity_key(start_at, end_at, source_events),
        label=chapter_label,
    )
    confidence = _chapter_confidence(source_events, primary_projects, primary_topics, segment)
    related_entities = _related_entities(primary_projects, primary_topics)
    metadata = _chapter_metadata(
        source_events=source_events,
        start_at=start_at,
        end_at=end_at,
        primary_projects=primary_projects,
        primary_topics=primary_topics,
        segment=segment,
        config=config,
    )
    event_id = stable_event_id(
        "life-chapter",
        start_at.isoformat(),
        end_at.isoformat(),
        tuple(event.id for event in source_events),
        config.to_dict(),
    )
    return LifeEvent.create(
        event_id=event_id,
        event_type=EventType.LIFE_CHAPTER_DETECTED,
        occurred_at=start_at,
        title=f"Life chapter: {chapter_label}",
        summary=_chapter_summary(start_at, end_at, source_events, primary_projects, primary_topics),
        source=Evidence(
            source_uri=f"chroniclex://inference/chapters/{event_id}",
            collector=CHAPTER_DETECTOR_COLLECTOR,
            observed_at=observed_at,
            confidence=confidence,
            attributes={
                "kind": "life_chapter_inference",
                "source_event_ids": [event.id for event in source_events],
                "source_event_count": len(source_events),
                "detector": CHAPTER_DETECTOR_NAME,
                "detector_version": CHAPTER_DETECTOR_VERSION,
                "strategy": "density_topic_project_segmentation",
                "config": config.to_dict(),
                "boundary_reasons": {
                    "start": list(segment.start_boundary_reasons),
                    "end": list(segment.end_boundary_reasons),
                },
            },
        ),
        metadata=metadata,
        entities=(chapter_entity, *related_entities),
        relationships=_chapter_relationships(chapter_entity, related_entities),
        confidence=confidence,
    )


def _chapter_metadata(
    *,
    source_events: tuple[LifeEvent, ...],
    start_at: datetime,
    end_at: datetime,
    primary_projects: tuple[_EntitySignal, ...],
    primary_topics: tuple[_EntitySignal, ...],
    segment: _ChapterSegment,
    config: ChapterDetectionConfig,
) -> dict[str, Any]:
    collector_counts = Counter(event.source.collector for event in source_events)
    event_type_counts = Counter(event.event_type.value for event in source_events)
    duration_seconds = max(0, int((end_at - start_at).total_seconds()))
    return {
        "kind": "life_chapter",
        "start_at": start_at.isoformat(),
        "end_at": end_at.isoformat(),
        "duration_seconds": duration_seconds,
        "event_count": len(source_events),
        "source_event_ids": [event.id for event in source_events],
        "source_event_types": _counter_rows(event_type_counts),
        "dominant_collectors": _counter_rows(collector_counts),
        "primary_projects": [_signal_row(signal) for signal in primary_projects],
        "primary_topics": [_signal_row(signal) for signal in primary_topics],
        "boundary_reasons": {
            "start": list(segment.start_boundary_reasons),
            "end": list(segment.end_boundary_reasons),
        },
        "detector": {
            "name": CHAPTER_DETECTOR_NAME,
            "version": CHAPTER_DETECTOR_VERSION,
            "strategy": "density_topic_project_segmentation",
            "config": config.to_dict(),
        },
    }


def _signal_counts(
    signal_groups: Iterable[tuple[_EntitySignal, ...]],
) -> Counter[_EntitySignal]:
    counts: Counter[_EntitySignal] = Counter()
    for signals in signal_groups:
        counts.update(signals)
    return counts


def _ranked_signals(
    counts: Counter[_EntitySignal],
    *,
    limit: int,
) -> tuple[_EntitySignal, ...]:
    return tuple(
        signal
        for signal, _count in sorted(
            counts.items(),
            key=lambda item: (-item[1], item[0].kind.value, item[0].label.lower(), item[0].key),
        )[:limit]
    )


def _related_entities(
    primary_projects: tuple[_EntitySignal, ...],
    primary_topics: tuple[_EntitySignal, ...],
) -> tuple[EntityRef, ...]:
    entities: list[EntityRef] = []
    seen: set[str] = set()
    for signal in (*primary_projects, *primary_topics):
        if signal.key in seen:
            continue
        seen.add(signal.key)
        entities.append(EntityRef(kind=signal.kind, key=signal.key, label=signal.label))
    return tuple(entities)


def _chapter_relationships(
    chapter_entity: EntityRef,
    related_entities: tuple[EntityRef, ...],
) -> tuple[Relationship, ...]:
    return tuple(
        Relationship(
            source=chapter_entity,
            target=entity,
            relationship_type=RelationshipType.RELATED_TO,
            confidence=0.82,
        )
        for entity in related_entities
    )


def _chapter_confidence(
    source_events: tuple[LifeEvent, ...],
    primary_projects: tuple[_EntitySignal, ...],
    primary_topics: tuple[_EntitySignal, ...],
    segment: _ChapterSegment,
) -> float:
    confidence = 0.55
    if len(source_events) >= 3:
        confidence += 0.12
    if primary_projects:
        confidence += 0.1
    if primary_topics:
        confidence += 0.08
    if segment.start_boundary_reasons or segment.end_boundary_reasons:
        confidence += 0.08
    average_source_confidence = sum(event.confidence for event in source_events) / len(
        source_events
    )
    confidence = (confidence + average_source_confidence) / 2
    return min(0.95, round(confidence, 4))


def _chapter_label(
    start_at: datetime,
    end_at: datetime,
    primary_projects: tuple[_EntitySignal, ...],
    primary_topics: tuple[_EntitySignal, ...],
) -> str:
    labels = [signal.label for signal in primary_projects[:2]]
    labels.extend(signal.label for signal in primary_topics[:2] if signal.label not in labels)
    if labels:
        return " / ".join(labels[:3])
    start_label = start_at.astimezone(UTC).strftime("%Y-%m-%d")
    end_label = end_at.astimezone(UTC).strftime("%Y-%m-%d")
    return start_label if start_label == end_label else f"{start_label} to {end_label}"


def _chapter_summary(
    start_at: datetime,
    end_at: datetime,
    source_events: tuple[LifeEvent, ...],
    primary_projects: tuple[_EntitySignal, ...],
    primary_topics: tuple[_EntitySignal, ...],
) -> str:
    start_label = start_at.astimezone(UTC).strftime("%Y-%m-%d")
    end_label = end_at.astimezone(UTC).strftime("%Y-%m-%d")
    signal_labels = [signal.label for signal in (*primary_projects[:2], *primary_topics[:2])]
    signal_text = ", ".join(dict.fromkeys(signal_labels)) or "local activity"
    return (
        f"Detected a life chapter from {start_label} to {end_label} across "
        f"{len(source_events)} source events, with strongest signals around {signal_text}."
    )


def _chapter_entity_key(
    start_at: datetime,
    end_at: datetime,
    source_events: tuple[LifeEvent, ...],
) -> str:
    fingerprint = stable_event_id(
        "chapter-entity",
        start_at.isoformat(),
        end_at.isoformat(),
        tuple(event.id for event in source_events),
    )
    return f"chapter:{fingerprint}"


def _counter_rows(counter: Counter[str]) -> list[dict[str, int | str]]:
    return [
        {"value": value, "count": count}
        for value, count in sorted(counter.items(), key=lambda item: (-item[1], item[0]))
    ]


def _signal_row(signal: _EntitySignal) -> dict[str, str]:
    return {
        "kind": signal.kind.value,
        "key": signal.key,
        "label": signal.label,
    }
