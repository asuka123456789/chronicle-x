"""Explainable project-dormancy detection over persisted Chronicle X events.

The detector treats "abandoned" as a cautious, evidence-scored state rather than a fact.
It never reads repositories or files directly; it only groups already persisted events by
project entities and project-path evidence, then emits ordinary ``LifeEvent`` records with
source event IDs and user-overridable thresholds.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import unquote, urlparse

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

PROJECT_DORMANCY_DETECTOR_NAME = "chroniclex_project_dormancy_detector"
PROJECT_DORMANCY_DETECTOR_VERSION = "0.1.0"
PROJECT_DORMANCY_DETECTOR_COLLECTOR = "project_dormancy_detector"

_DORMANCY_STRATEGY = "project_entity_path_recency_thresholds"
_DORMANT_STATE = "dormant"
_POSSIBLY_ABANDONED_STATE = "possibly_abandoned"
_INFERRED_EVENT_TYPES = {
    EventType.LIFE_CHAPTER_DETECTED,
    EventType.PROJECT_DORMANCY_DETECTED,
    EventType.NARRATIVE_GENERATED,
}


@dataclass(frozen=True, slots=True)
class ProjectDormancyDetectionConfig:
    """Tunable recency thresholds for project dormancy inference."""

    dormant_after: timedelta = timedelta(days=90)
    abandoned_after: timedelta = timedelta(days=365)
    min_project_events: int = 1
    min_source_confidence: float = 0.0
    max_projects: int = 100

    def __post_init__(self) -> None:
        if self.dormant_after <= timedelta(0):
            raise ValueError("dormant_after must be positive")
        if self.abandoned_after < self.dormant_after:
            raise ValueError("abandoned_after must be greater than or equal to dormant_after")
        if self.min_project_events < 1:
            raise ValueError("min_project_events must be positive")
        if not 0.0 <= self.min_source_confidence <= 1.0:
            raise ValueError("min_source_confidence must be between 0.0 and 1.0")
        if self.max_projects < 1:
            raise ValueError("max_projects must be positive")

    def to_dict(self) -> dict[str, int | float]:
        return {
            "dormant_after_seconds": int(self.dormant_after.total_seconds()),
            "abandoned_after_seconds": int(self.abandoned_after.total_seconds()),
            "min_project_events": self.min_project_events,
            "min_source_confidence": self.min_source_confidence,
            "max_projects": self.max_projects,
        }


@dataclass(frozen=True, slots=True)
class ProjectDormancyDetectionResult:
    """Detected project-dormancy events plus diagnostics."""

    projects: tuple[LifeEvent, ...]
    warnings: tuple[str, ...]
    stats: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class _ProjectSignal:
    key: str
    label: str
    path: str | None


@dataclass(frozen=True, slots=True)
class _ActivityEvidence:
    event: LifeEvent
    project: _ProjectSignal
    evidence_kind: str
    match_reasons: tuple[str, ...]


class ProjectDormancyDetector:
    """Detect projects whose latest persisted activity is older than configured thresholds."""

    def __init__(self, config: ProjectDormancyDetectionConfig | None = None) -> None:
        self.config = config or ProjectDormancyDetectionConfig()

    def detect(
        self,
        events: Iterable[LifeEvent],
        *,
        observed_at: datetime | None = None,
        reference_at: datetime | None = None,
    ) -> ProjectDormancyDetectionResult:
        observed = ensure_utc(observed_at) if observed_at else utc_now()
        reference = ensure_utc(reference_at) if reference_at else observed
        source_events = tuple(
            sorted(
                (
                    event
                    for event in events
                    if event.event_type not in _INFERRED_EVENT_TYPES
                    and event.confidence >= self.config.min_source_confidence
                ),
                key=lambda event: (event.occurred_at, event.id),
            )
        )
        warnings: list[str] = []
        project_signals = _project_signals(source_events)
        if not project_signals:
            warnings.append("project dormancy detection skipped: no project evidence found")
            return ProjectDormancyDetectionResult(
                projects=(),
                warnings=tuple(warnings),
                stats=self._stats(
                    reference_at=reference,
                    source_events_considered=len(source_events),
                    source_events_used=0,
                    projects_considered=0,
                    projects_skipped_insufficient_evidence=0,
                    projects_skipped_recent=0,
                    projects_detected=0,
                ),
            )

        grouped_activities = _activities_by_project(source_events, project_signals)
        candidate_events: list[LifeEvent] = []
        projects_skipped_insufficient_evidence = 0
        projects_skipped_recent = 0

        for project_key in sorted(project_signals):
            activities = tuple(
                sorted(
                    grouped_activities.get(project_key, ()),
                    key=lambda activity: (activity.event.occurred_at, activity.event.id),
                )
            )
            if len(activities) < self.config.min_project_events:
                projects_skipped_insufficient_evidence += 1
                continue

            latest_activity_at = activities[-1].event.occurred_at
            inactive_for = reference - latest_activity_at
            if inactive_for < self.config.dormant_after:
                projects_skipped_recent += 1
                continue

            candidate_events.append(
                _dormancy_event(
                    project=project_signals[project_key],
                    activities=activities,
                    config=self.config,
                    observed_at=observed,
                    reference_at=reference,
                )
            )

        candidate_events.sort(key=_dormancy_sort_key)
        projects = tuple(candidate_events[: self.config.max_projects])
        if len(candidate_events) > self.config.max_projects:
            warnings.append(
                "project dormancy detection truncated after reaching "
                f"max_projects={self.config.max_projects}"
            )

        return ProjectDormancyDetectionResult(
            projects=projects,
            warnings=tuple(warnings),
            stats=self._stats(
                reference_at=reference,
                source_events_considered=len(source_events),
                source_events_used=sum(
                    int(project.metadata.get("source_event_count", 0)) for project in projects
                ),
                projects_considered=len(project_signals),
                projects_skipped_insufficient_evidence=projects_skipped_insufficient_evidence,
                projects_skipped_recent=projects_skipped_recent,
                projects_detected=len(projects),
            ),
        )

    def _stats(
        self,
        *,
        reference_at: datetime,
        source_events_considered: int,
        source_events_used: int,
        projects_considered: int,
        projects_skipped_insufficient_evidence: int,
        projects_skipped_recent: int,
        projects_detected: int,
    ) -> dict[str, Any]:
        return {
            "detector": PROJECT_DORMANCY_DETECTOR_NAME,
            "detector_version": PROJECT_DORMANCY_DETECTOR_VERSION,
            "strategy": _DORMANCY_STRATEGY,
            "reference_at": reference_at.isoformat(),
            "source_events_considered": source_events_considered,
            "source_events_used": source_events_used,
            "projects_considered": projects_considered,
            "projects_skipped_insufficient_evidence": projects_skipped_insufficient_evidence,
            "projects_skipped_recent": projects_skipped_recent,
            "projects_detected": projects_detected,
            "config": self.config.to_dict(),
        }


def _project_signals(events: tuple[LifeEvent, ...]) -> dict[str, _ProjectSignal]:
    signals: dict[str, _ProjectSignal] = {}
    for event in events:
        declared_paths = _declared_project_paths(event)
        declared_path = declared_paths[0] if declared_paths else None
        for entity in _project_entities(event):
            _upsert_project_signal(
                signals,
                _ProjectSignal(key=entity.key, label=entity.label, path=declared_path),
            )
        if not _project_entities(event):
            for path in declared_paths:
                _upsert_project_signal(
                    signals,
                    _ProjectSignal(
                        key=_project_key_for_path(path),
                        label=_label_from_path(path),
                        path=path,
                    ),
                )
    return signals


def _upsert_project_signal(
    signals: dict[str, _ProjectSignal],
    candidate: _ProjectSignal,
) -> None:
    existing = signals.get(candidate.key)
    if existing is None:
        signals[candidate.key] = candidate
        return
    if existing.path is None and candidate.path is not None:
        signals[candidate.key] = _ProjectSignal(
            key=existing.key,
            label=existing.label,
            path=candidate.path,
        )


def _activities_by_project(
    events: tuple[LifeEvent, ...],
    project_signals: Mapping[str, _ProjectSignal],
) -> dict[str, tuple[_ActivityEvidence, ...]]:
    activities_by_project: dict[str, dict[str, _ActivityEvidence]] = {
        project_key: {} for project_key in project_signals
    }
    path_backed_projects = tuple(
        project for project in project_signals.values() if project.path is not None
    )

    for event in events:
        match_reasons: dict[str, set[str]] = {}
        for entity in _project_entities(event):
            if entity.key in project_signals:
                match_reasons.setdefault(entity.key, set()).add("explicit_project_entity")

        for declared_path in _declared_project_paths(event):
            declared_key = _project_key_for_path(declared_path)
            if declared_key in project_signals:
                match_reasons.setdefault(declared_key, set()).add("declared_project_path")
            for project in path_backed_projects:
                if project.path is not None and _path_is_within(declared_path, project.path):
                    match_reasons.setdefault(project.key, set()).add("declared_project_path")

        for activity_path in _activity_paths(event):
            for project in path_backed_projects:
                if project.path is not None and _path_is_within(activity_path, project.path):
                    match_reasons.setdefault(project.key, set()).add("path_under_project")

        for project_key, reasons in match_reasons.items():
            project = project_signals[project_key]
            activities_by_project[project_key][event.id] = _ActivityEvidence(
                event=event,
                project=project,
                evidence_kind=_evidence_kind(event),
                match_reasons=tuple(sorted(reasons)),
            )

    return {
        project_key: tuple(activities.values())
        for project_key, activities in activities_by_project.items()
    }


def _dormancy_event(
    *,
    project: _ProjectSignal,
    activities: tuple[_ActivityEvidence, ...],
    config: ProjectDormancyDetectionConfig,
    observed_at: datetime,
    reference_at: datetime,
) -> LifeEvent:
    source_events = tuple(activity.event for activity in activities)
    first_activity_at = source_events[0].occurred_at
    latest_activity_event = source_events[-1]
    latest_activity_at = latest_activity_event.occurred_at
    inactive_seconds = max(0, int((reference_at - latest_activity_at).total_seconds()))
    state = _project_state(inactive_seconds, config)
    dormant_since = latest_activity_at + config.dormant_after
    possibly_abandoned_since = latest_activity_at + config.abandoned_after
    status_since = (
        possibly_abandoned_since if state == _POSSIBLY_ABANDONED_STATE else dormant_since
    )
    reasons = _dormancy_reasons(
        state=state,
        activities=activities,
        config=config,
        inactive_seconds=inactive_seconds,
    )
    confidence = _dormancy_confidence(
        state=state,
        activities=activities,
        config=config,
        inactive_seconds=inactive_seconds,
    )
    project_entity = EntityRef(kind=EntityType.PROJECT, key=project.key, label=project.label)
    related_entities = _related_entities(project_entity, source_events)
    source_event_ids = [event.id for event in source_events]
    metadata = _dormancy_metadata(
        project=project,
        activities=activities,
        state=state,
        reference_at=reference_at,
        first_activity_at=first_activity_at,
        latest_activity_at=latest_activity_at,
        dormant_since=dormant_since,
        possibly_abandoned_since=possibly_abandoned_since,
        inactive_seconds=inactive_seconds,
        reasons=reasons,
        config=config,
    )
    event_id = stable_event_id(
        "project-dormancy",
        project.key,
        state,
        latest_activity_at.isoformat(),
        tuple(source_event_ids),
        config.to_dict(),
    )
    return LifeEvent.create(
        event_id=event_id,
        event_type=EventType.PROJECT_DORMANCY_DETECTED,
        occurred_at=status_since,
        title=_dormancy_title(project, state),
        summary=_dormancy_summary(project, state, latest_activity_at, inactive_seconds),
        source=Evidence(
            source_uri=f"chroniclex://inference/projects/dormancy/{event_id}",
            collector=PROJECT_DORMANCY_DETECTOR_COLLECTOR,
            observed_at=observed_at,
            confidence=confidence,
            attributes={
                "kind": "project_dormancy_inference",
                "source_event_ids": source_event_ids,
                "source_event_count": len(source_event_ids),
                "detector": PROJECT_DORMANCY_DETECTOR_NAME,
                "detector_version": PROJECT_DORMANCY_DETECTOR_VERSION,
                "strategy": _DORMANCY_STRATEGY,
                "config": config.to_dict(),
                "project_key": project.key,
                "state": state,
                "reference_at": reference_at.isoformat(),
                "latest_activity_at": latest_activity_at.isoformat(),
                "inactive_seconds": inactive_seconds,
                "reasons": list(reasons),
            },
        ),
        metadata=metadata,
        entities=(project_entity, *related_entities),
        relationships=_related_relationships(project_entity, related_entities),
        confidence=confidence,
    )


def _dormancy_metadata(
    *,
    project: _ProjectSignal,
    activities: tuple[_ActivityEvidence, ...],
    state: str,
    reference_at: datetime,
    first_activity_at: datetime,
    latest_activity_at: datetime,
    dormant_since: datetime,
    possibly_abandoned_since: datetime,
    inactive_seconds: int,
    reasons: tuple[str, ...],
    config: ProjectDormancyDetectionConfig,
) -> dict[str, Any]:
    source_events = tuple(activity.event for activity in activities)
    collector_counts = Counter(event.source.collector for event in source_events)
    event_type_counts = Counter(event.event_type.value for event in source_events)
    evidence_kind_counts = Counter(activity.evidence_kind for activity in activities)
    return {
        "kind": "project_dormancy",
        "project": _project_row(project),
        "state": state,
        "reference_at": reference_at.isoformat(),
        "first_activity_at": first_activity_at.isoformat(),
        "latest_activity_at": latest_activity_at.isoformat(),
        "dormant_since": dormant_since.isoformat(),
        "possibly_abandoned_since": possibly_abandoned_since.isoformat(),
        "inactive_seconds": inactive_seconds,
        "inactive_days": round(inactive_seconds / 86_400, 4),
        "source_event_ids": [event.id for event in source_events],
        "source_event_count": len(source_events),
        "source_event_types": _counter_rows(event_type_counts),
        "dominant_collectors": _counter_rows(collector_counts),
        "evidence_kinds": _counter_rows(evidence_kind_counts),
        "activity_evidence": [_activity_row(activity) for activity in activities],
        "reasons": list(reasons),
        "detector": {
            "name": PROJECT_DORMANCY_DETECTOR_NAME,
            "version": PROJECT_DORMANCY_DETECTOR_VERSION,
            "strategy": _DORMANCY_STRATEGY,
            "config": config.to_dict(),
        },
    }


def _project_state(inactive_seconds: int, config: ProjectDormancyDetectionConfig) -> str:
    if inactive_seconds >= int(config.abandoned_after.total_seconds()):
        return _POSSIBLY_ABANDONED_STATE
    return _DORMANT_STATE


def _dormancy_reasons(
    *,
    state: str,
    activities: tuple[_ActivityEvidence, ...],
    config: ProjectDormancyDetectionConfig,
    inactive_seconds: int,
) -> tuple[str, ...]:
    reasons = ["latest_activity_older_than_dormant_after"]
    if state == _POSSIBLY_ABANDONED_STATE:
        reasons.append("inactivity_exceeds_abandoned_after")
    if len(activities) >= max(2, config.min_project_events):
        reasons.append("multiple_project_evidence_events")
    if len({activity.event.source.collector for activity in activities}) > 1:
        reasons.append("multiple_evidence_collectors")
    if any(activity.event.event_type == EventType.PROJECT_DETECTED for activity in activities):
        reasons.append("explicit_project_detected")
    if inactive_seconds >= int(config.dormant_after.total_seconds()):
        reasons.append("no_recent_activity_within_threshold")
    return tuple(dict.fromkeys(reasons))


def _dormancy_confidence(
    *,
    state: str,
    activities: tuple[_ActivityEvidence, ...],
    config: ProjectDormancyDetectionConfig,
    inactive_seconds: int,
) -> float:
    average_source_confidence = sum(activity.event.confidence for activity in activities) / len(
        activities
    )
    confidence = 0.38
    dormancy_ratio = inactive_seconds / max(1.0, config.dormant_after.total_seconds())
    confidence += min(0.16, dormancy_ratio * 0.04)
    if state == _POSSIBLY_ABANDONED_STATE:
        confidence += 0.08
    confidence += min(0.14, max(0, len(activities) - 1) * 0.035)
    confidence += min(0.08, max(0, len({a.event.source.collector for a in activities}) - 1) * 0.04)
    if any(activity.event.event_type == EventType.PROJECT_DETECTED for activity in activities):
        confidence += 0.05
    confidence = (confidence + average_source_confidence) / 2
    return min(0.95, round(confidence, 4))


def _project_entities(event: LifeEvent) -> tuple[EntityRef, ...]:
    return tuple(entity for entity in event.entities if entity.kind == EntityType.PROJECT)


def _declared_project_paths(event: LifeEvent) -> tuple[str, ...]:
    paths: list[str] = []
    if event.event_type == EventType.PROJECT_DETECTED:
        _append_mapping_path(paths, event.metadata, "path")
    _append_mapping_path(paths, event.metadata, "project_path")
    _append_mapping_path(paths, event.metadata, "project")
    _append_mapping_path(paths, event.source.attributes, "project")
    return _unique_paths(paths)


def _activity_paths(event: LifeEvent) -> tuple[str, ...]:
    paths = list(_declared_project_paths(event))
    for key in ("path", "directory"):
        _append_mapping_path(paths, event.metadata, key)
    source_uri_path = _coerce_path(event.source.source_uri)
    if source_uri_path is not None:
        paths.append(source_uri_path)
    return _unique_paths(paths)


def _append_mapping_path(paths: list[str], mapping: Mapping[str, Any], key: str) -> None:
    value = mapping.get(key)
    if isinstance(value, str):
        path = _coerce_path(value)
        if path is not None:
            paths.append(path)


def _unique_paths(paths: Iterable[str]) -> tuple[str, ...]:
    unique: dict[str, str] = {}
    for path in paths:
        normalized = _normalize_path(path)
        if normalized:
            unique.setdefault(normalized, path)
    return tuple(unique.values())


def _coerce_path(value: str) -> str | None:
    stripped = value.strip()
    if not stripped:
        return None
    if "://" not in stripped:
        return stripped
    parsed = urlparse(stripped)
    if parsed.scheme != "file":
        return None
    path = unquote(parsed.path)
    if parsed.netloc:
        path = f"{parsed.netloc}{path}"
    if len(path) >= 3 and path[0] == "/" and path[2] == ":":
        path = path[1:]
    return path or None


def _path_is_within(candidate: str, root: str) -> bool:
    normalized_candidate = _normalize_path(candidate)
    normalized_root = _normalize_path(root)
    if not normalized_candidate or not normalized_root:
        return False
    return normalized_candidate == normalized_root or normalized_candidate.startswith(
        f"{normalized_root}/"
    )


def _normalize_path(path: str) -> str:
    return path.replace("\\", "/").rstrip("/").lower()


def _project_key_for_path(path: str) -> str:
    return f"project:{path}"


def _label_from_path(path: str) -> str:
    normalized = path.replace("\\", "/").rstrip("/")
    if not normalized:
        return path
    return normalized.rsplit("/", 1)[-1] or normalized


def _evidence_kind(event: LifeEvent) -> str:
    if event.event_type == EventType.PROJECT_DETECTED:
        return "project_detected"
    if event.event_type == EventType.TECHNOLOGY_OBSERVED:
        return "technology_observed"
    if event.event_type == EventType.FILE_OBSERVED:
        return "file_activity"
    if event.event_type == EventType.DOCUMENT_OBSERVED:
        return "document_activity"
    if event.event_type == EventType.WEBSITE_VISITED:
        return "browser_activity"
    return event.event_type.value


def _related_entities(
    project_entity: EntityRef,
    source_events: tuple[LifeEvent, ...],
) -> tuple[EntityRef, ...]:
    counts: Counter[EntityRef] = Counter()
    for event in source_events:
        for entity in event.entities:
            if entity.key != project_entity.key:
                counts[entity] += 1
    return tuple(
        entity
        for entity, _count in sorted(
            counts.items(),
            key=lambda item: (-item[1], item[0].kind.value, item[0].label.lower(), item[0].key),
        )[:5]
    )


def _related_relationships(
    project_entity: EntityRef,
    related_entities: tuple[EntityRef, ...],
) -> tuple[Relationship, ...]:
    return tuple(
        Relationship(
            source=project_entity,
            target=entity,
            relationship_type=RelationshipType.RELATED_TO,
            confidence=0.72,
        )
        for entity in related_entities
    )


def _dormancy_title(project: _ProjectSignal, state: str) -> str:
    if state == _POSSIBLY_ABANDONED_STATE:
        return f"Project possibly abandoned: {project.label}"
    return f"Project dormant: {project.label}"


def _dormancy_summary(
    project: _ProjectSignal,
    state: str,
    latest_activity_at: datetime,
    inactive_seconds: int,
) -> str:
    inactive_days = round(inactive_seconds / 86_400, 1)
    qualifier = "possibly abandoned" if state == _POSSIBLY_ABANDONED_STATE else "dormant"
    return (
        f"{project.label} appears {qualifier}: the latest persisted project-linked activity "
        f"was at {latest_activity_at.isoformat()}, about {inactive_days} days before the "
        "configured reference time."
    )


def _project_row(project: _ProjectSignal) -> dict[str, str]:
    row = {"kind": EntityType.PROJECT.value, "key": project.key, "label": project.label}
    if project.path is not None:
        row["path"] = project.path
    return row


def _activity_row(activity: _ActivityEvidence) -> dict[str, Any]:
    return {
        "event_id": activity.event.id,
        "event_type": activity.event.event_type.value,
        "occurred_at": activity.event.occurred_at.isoformat(),
        "collector": activity.event.source.collector,
        "confidence": activity.event.confidence,
        "evidence_kind": activity.evidence_kind,
        "match_reasons": list(activity.match_reasons),
    }


def _counter_rows(counter: Counter[str]) -> list[dict[str, int | str]]:
    return [
        {"value": value, "count": count}
        for value, count in sorted(counter.items(), key=lambda item: (-item[1], item[0]))
    ]


def _dormancy_sort_key(event: LifeEvent) -> tuple[int, str]:
    inactive_seconds = int(event.metadata.get("inactive_seconds", 0))
    project = event.metadata.get("project")
    project_key = ""
    if isinstance(project, Mapping):
        raw_project_key = project.get("key")
        if isinstance(raw_project_key, str):
            project_key = raw_project_key
    return (-inactive_seconds, project_key)
