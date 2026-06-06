from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta

from chroniclex import cli as cli_module
from chroniclex.domain.events import (
    EntityRef,
    EntityType,
    EventType,
    Evidence,
    LifeEvent,
    Relationship,
    RelationshipType,
)
from chroniclex.inference import (
    CHAPTER_DETECTOR_COLLECTOR,
    ChapterDetectionConfig,
    ChapterDetector,
)
from chroniclex.persistence import (
    EventRepository,
    create_schema,
    create_sqlite_engine,
    session_factory,
)


def test_chapter_detector_splits_dense_activity_drop_with_source_evidence() -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    events = (
        _project_event(start, "alpha", "Python", index=1),
        _project_event(start + timedelta(hours=1), "alpha", "Python", index=2),
        _project_event(start + timedelta(hours=2), "alpha", "Python", index=3),
        _project_event(start + timedelta(hours=12), "alpha", "Python", index=4),
        _project_event(start + timedelta(hours=13), "alpha", "Python", index=5),
    )
    detector = ChapterDetector(
        ChapterDetectionConfig(
            min_events_per_chapter=2,
            max_gap=timedelta(days=30),
            min_density_gap=timedelta(hours=3),
            density_gap_multiplier=3.0,
        )
    )

    result = detector.detect(events, observed_at=datetime(2026, 2, 1, tzinfo=UTC))

    assert result.warnings == ()
    assert result.stats["source_events_considered"] == 5
    assert result.stats["source_events_used"] == 5
    assert len(result.chapters) == 2

    first, second = result.chapters
    assert first.event_type == EventType.LIFE_CHAPTER_DETECTED
    assert first.source.collector == CHAPTER_DETECTOR_COLLECTOR
    assert first.metadata["event_count"] == 3
    assert first.metadata["source_event_ids"] == [event.id for event in events[:3]]
    assert "density_drop" in first.metadata["boundary_reasons"]["end"]
    assert "density_drop" in second.metadata["boundary_reasons"]["start"]
    assert first.source.attributes["source_event_ids"] == [event.id for event in events[:3]]
    assert any(entity.kind == EntityType.CHAPTER for entity in first.entities)
    assert any(entity.key == "project:alpha" for entity in first.entities)
    assert "Python" in first.summary


def test_chapter_detector_splits_project_transition_and_records_topics() -> None:
    start = datetime(2026, 3, 1, tzinfo=UTC)
    events = (
        _project_event(start, "alpha", "Python", index=1),
        _project_event(start + timedelta(days=1), "alpha", "Python", index=2),
        _project_event(start + timedelta(days=2), "beta", "Rust", index=3),
        _project_event(start + timedelta(days=3), "beta", "Rust", index=4),
    )

    result = ChapterDetector(
        ChapterDetectionConfig(min_events_per_chapter=2, max_gap=timedelta(days=30))
    ).detect(events)

    assert len(result.chapters) == 2
    first, second = result.chapters
    assert "project_transition" in first.metadata["boundary_reasons"]["end"]
    assert "project_transition" in second.metadata["boundary_reasons"]["start"]
    assert first.metadata["primary_projects"][0]["key"] == "project:alpha"
    assert second.metadata["primary_projects"][0]["key"] == "project:beta"
    assert first.metadata["detector"]["strategy"] == "density_topic_project_segmentation"


def test_chapter_detector_ignores_existing_inferred_events() -> None:
    source = _project_event(datetime(2026, 4, 1, tzinfo=UTC), "alpha", "Python", index=1)
    prior_chapter = LifeEvent.create(
        event_type=EventType.LIFE_CHAPTER_DETECTED,
        occurred_at=datetime(2026, 4, 1, tzinfo=UTC),
        title="Prior chapter",
        summary="Already inferred.",
        source=Evidence(
            source_uri="chroniclex://inference/chapters/prior",
            collector=CHAPTER_DETECTOR_COLLECTOR,
            observed_at=datetime(2026, 4, 2, tzinfo=UTC),
        ),
    )

    result = ChapterDetector(ChapterDetectionConfig(min_events_per_chapter=2)).detect(
        (source, prior_chapter)
    )

    assert result.chapters == ()
    assert result.stats["source_events_considered"] == 1
    assert any("fewer source events" in warning for warning in result.warnings)


def test_detect_chapters_cli_can_preview_without_persisting(tmp_path, monkeypatch, capsys) -> None:
    database_path = tmp_path / "chroniclex.sqlite3"
    engine = create_sqlite_engine(database_path)
    create_schema(engine)
    repository = EventRepository(session_factory(engine))
    repository.add_events(
        (
            _project_event(datetime(2026, 5, 1, tzinfo=UTC), "alpha", "Python", index=1),
            _project_event(datetime(2026, 5, 2, tzinfo=UTC), "alpha", "Python", index=2),
        )
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "chroniclex",
            "detect-chapters",
            "--database",
            str(database_path),
            "--no-persist",
        ],
    )

    cli_module.main()

    payload = json.loads(capsys.readouterr().out)
    assert payload["detector"] == "chapter_detector"
    assert payload["chapters_detected"] == 1
    assert payload["events_persisted"] == 0
    assert payload["chapters"][0]["event_type"] == "LifeChapterDetected"
    assert repository.count() == 2


def _project_event(
    occurred_at: datetime,
    project_name: str,
    technology_name: str,
    *,
    index: int,
) -> LifeEvent:
    project = EntityRef(
        kind=EntityType.PROJECT,
        key=f"project:{project_name}",
        label=project_name,
    )
    technology = EntityRef(
        kind=EntityType.TECHNOLOGY,
        key=f"technology:{technology_name.lower()}",
        label=technology_name,
    )
    return LifeEvent.create(
        event_type=EventType.TECHNOLOGY_OBSERVED,
        occurred_at=occurred_at,
        title=f"{technology_name} observed in {project_name}",
        summary=f"{technology_name} was observed in {project_name}.",
        source=Evidence(
            source_uri=f"file:///workspace/{project_name}/{index}.toml",
            collector="development_sources",
            observed_at=datetime(2026, 1, 1, tzinfo=UTC),
        ),
        entities=(project, technology),
        relationships=(
            Relationship(
                source=project,
                target=technology,
                relationship_type=RelationshipType.HAS_TECHNOLOGY,
                confidence=0.9,
            ),
        ),
        confidence=0.9,
    )
