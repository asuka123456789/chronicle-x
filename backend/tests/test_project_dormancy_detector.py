from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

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
    PROJECT_DORMANCY_DETECTOR_COLLECTOR,
    ProjectDormancyDetectionConfig,
    ProjectDormancyDetector,
)
from chroniclex.persistence import (
    EventRepository,
    create_schema,
    create_sqlite_engine,
    session_factory,
)


def test_project_dormancy_detects_old_project_and_excludes_recent_activity() -> None:
    reference_at = datetime(2026, 6, 1, tzinfo=UTC)
    alpha_events = (
        _project_detected(datetime(2026, 1, 1, tzinfo=UTC), "alpha"),
        _technology_observed(datetime(2026, 2, 1, tzinfo=UTC), "alpha", "Python"),
    )
    beta_event = _technology_observed(datetime(2026, 5, 20, tzinfo=UTC), "beta", "Rust")

    result = ProjectDormancyDetector(
        ProjectDormancyDetectionConfig(
            dormant_after=timedelta(days=60),
            abandoned_after=timedelta(days=180),
        )
    ).detect((*alpha_events, beta_event), reference_at=reference_at)

    assert result.warnings == ()
    assert result.stats["projects_considered"] == 2
    assert result.stats["projects_skipped_recent"] == 1
    assert len(result.projects) == 1

    dormant_project = result.projects[0]
    assert dormant_project.event_type == EventType.PROJECT_DORMANCY_DETECTED
    assert dormant_project.source.collector == PROJECT_DORMANCY_DETECTOR_COLLECTOR
    assert dormant_project.metadata["state"] == "dormant"
    assert (
        dormant_project.metadata["latest_activity_at"]
        == alpha_events[-1].occurred_at.isoformat()
    )
    assert dormant_project.metadata["source_event_ids"] == [event.id for event in alpha_events]
    assert "latest_activity_older_than_dormant_after" in dormant_project.metadata["reasons"]
    assert dormant_project.source.attributes["source_event_ids"] == [
        event.id for event in alpha_events
    ]
    assert any(entity.key == "project:alpha" for entity in dormant_project.entities)
    assert "alpha appears dormant" in dormant_project.summary


def test_project_dormancy_uses_path_backed_file_and_document_evidence(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "orchid"
    source_events = (
        _path_project_detected(datetime(2025, 1, 1, tzinfo=UTC), project_root),
        _path_file_event(datetime(2025, 1, 15, tzinfo=UTC), project_root / "src" / "app.py"),
        _path_document_event(
            datetime(2025, 1, 20, tzinfo=UTC),
            project_root / "docs" / "brief.md",
        ),
    )

    result = ProjectDormancyDetector(
        ProjectDormancyDetectionConfig(
            dormant_after=timedelta(days=30),
            abandoned_after=timedelta(days=365),
        )
    ).detect(source_events, reference_at=datetime(2026, 2, 1, tzinfo=UTC))

    assert len(result.projects) == 1
    dormant_project = result.projects[0]
    assert dormant_project.metadata["state"] == "possibly_abandoned"
    assert dormant_project.metadata["source_event_count"] == 3
    assert dormant_project.metadata["project"]["path"] == str(project_root)
    assert "inactivity_exceeds_abandoned_after" in dormant_project.metadata["reasons"]
    assert {
        row["value"] for row in dormant_project.metadata["evidence_kinds"]
    } == {"document_activity", "file_activity", "project_detected"}
    assert {
        row["collector"] for row in dormant_project.metadata["activity_evidence"]
    } == {"development_sources", "documents", "filesystem"}
    assert any(
        row["event_type"] == "FileObserved" and "path_under_project" in row["match_reasons"]
        for row in dormant_project.metadata["activity_evidence"]
    )


def test_project_dormancy_ignores_prior_inferred_events() -> None:
    source = _project_detected(datetime(2026, 1, 1, tzinfo=UTC), "alpha")
    prior_dormancy = LifeEvent.create(
        event_type=EventType.PROJECT_DORMANCY_DETECTED,
        occurred_at=datetime(2026, 5, 1, tzinfo=UTC),
        title="Project dormant: alpha",
        summary="Already inferred.",
        source=Evidence(
            source_uri="chroniclex://inference/projects/dormancy/prior",
            collector=PROJECT_DORMANCY_DETECTOR_COLLECTOR,
            observed_at=datetime(2026, 5, 2, tzinfo=UTC),
        ),
        entities=(
            EntityRef(kind=EntityType.PROJECT, key="project:alpha", label="alpha"),
        ),
    )

    result = ProjectDormancyDetector(
        ProjectDormancyDetectionConfig(dormant_after=timedelta(days=30))
    ).detect((source, prior_dormancy), reference_at=datetime(2026, 6, 1, tzinfo=UTC))

    assert result.stats["source_events_considered"] == 1
    assert len(result.projects) == 1
    assert result.projects[0].metadata["source_event_ids"] == [source.id]


def test_detect_project_dormancy_cli_can_preview_without_persisting(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    database_path = tmp_path / "chroniclex.sqlite3"
    engine = create_sqlite_engine(database_path)
    create_schema(engine)
    repository = EventRepository(session_factory(engine))
    repository.add_events(
        (_project_detected(datetime(2026, 1, 1, tzinfo=UTC), "alpha"),)
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "chroniclex",
            "detect-project-dormancy",
            "--database",
            str(database_path),
            "--reference-at",
            "2026-06-01T00:00:00Z",
            "--dormant-after-days",
            "30",
            "--no-persist",
        ],
    )

    cli_module.main()

    payload = json.loads(capsys.readouterr().out)
    assert payload["detector"] == "project_dormancy_detector"
    assert payload["projects_detected"] == 1
    assert payload["events_persisted"] == 0
    assert payload["projects"][0]["event_type"] == "ProjectDormancyDetected"
    assert repository.count() == 1


def _project_detected(occurred_at: datetime, project_name: str) -> LifeEvent:
    project = EntityRef(
        kind=EntityType.PROJECT,
        key=f"project:{project_name}",
        label=project_name,
    )
    return LifeEvent.create(
        event_type=EventType.PROJECT_DETECTED,
        occurred_at=occurred_at,
        title=f"Project detected: {project_name}",
        summary=f"Project evidence was found for {project_name}.",
        source=Evidence(
            source_uri=f"file:///workspace/{project_name}",
            collector="development_sources",
            observed_at=datetime(2026, 1, 1, tzinfo=UTC),
        ),
        entities=(project,),
        confidence=0.92,
    )


def _technology_observed(
    occurred_at: datetime,
    project_name: str,
    technology_name: str,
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
        summary=f"{technology_name} evidence was observed in {project_name}.",
        source=Evidence(
            source_uri=f"file:///workspace/{project_name}/manifest.toml",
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


def _path_project_detected(occurred_at: datetime, project_root: Path) -> LifeEvent:
    project = EntityRef(
        kind=EntityType.PROJECT,
        key=f"project:{project_root}",
        label=project_root.name,
    )
    directory = EntityRef(
        kind=EntityType.DIRECTORY,
        key=f"directory:{project_root}",
        label=project_root.name,
    )
    return LifeEvent.create(
        event_type=EventType.PROJECT_DETECTED,
        occurred_at=occurred_at,
        title=f"Project detected: {project_root.name}",
        summary=f"Project evidence was found at {project_root}.",
        source=Evidence(
            source_uri=f"file:///{project_root}",
            collector="development_sources",
            observed_at=datetime(2026, 1, 1, tzinfo=UTC),
        ),
        metadata={"path": str(project_root), "has_git": True},
        entities=(project, directory),
        relationships=(
            Relationship(
                source=project,
                target=directory,
                relationship_type=RelationshipType.EVIDENCED_BY,
                confidence=1.0,
            ),
        ),
        confidence=0.95,
    )


def _path_file_event(occurred_at: datetime, path: Path) -> LifeEvent:
    file_entity = EntityRef(kind=EntityType.FILE, key=f"file:{path}", label=path.name)
    directory = EntityRef(
        kind=EntityType.DIRECTORY,
        key=f"directory:{path.parent}",
        label=path.parent.name,
    )
    return LifeEvent.create(
        event_type=EventType.FILE_OBSERVED,
        occurred_at=occurred_at,
        title=f"File observed: {path.name}",
        summary=f"Code file {path.name} was observed.",
        source=Evidence(
            source_uri=f"file:///{path}",
            collector="filesystem",
            observed_at=datetime(2026, 1, 1, tzinfo=UTC),
        ),
        metadata={"path": str(path), "directory": str(path.parent), "category": "code"},
        entities=(file_entity, directory),
        relationships=(
            Relationship(
                source=file_entity,
                target=directory,
                relationship_type=RelationshipType.LOCATED_IN,
                confidence=1.0,
            ),
        ),
    )


def _path_document_event(occurred_at: datetime, path: Path) -> LifeEvent:
    document = EntityRef(kind=EntityType.DOCUMENT, key=f"document:{path}", label=path.name)
    directory = EntityRef(
        kind=EntityType.DIRECTORY,
        key=f"directory:{path.parent}",
        label=path.parent.name,
    )
    return LifeEvent.create(
        event_type=EventType.DOCUMENT_OBSERVED,
        occurred_at=occurred_at,
        title=f"Document observed: {path.name}",
        summary=f"Document {path.name} was observed.",
        source=Evidence(
            source_uri=f"file:///{path}",
            collector="documents",
            observed_at=datetime(2026, 1, 1, tzinfo=UTC),
        ),
        metadata={"path": str(path), "directory": str(path.parent), "document_kind": "markdown"},
        entities=(document, directory),
        relationships=(
            Relationship(
                source=document,
                target=directory,
                relationship_type=RelationshipType.LOCATED_IN,
                confidence=1.0,
            ),
        ),
        confidence=0.96,
    )
