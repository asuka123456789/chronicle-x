from __future__ import annotations

from chroniclex.collectors import CollectionContext, DevelopmentSourceCollector
from chroniclex.domain.events import EventType, RelationshipType


def test_development_collector_detects_projects_and_technologies(tmp_path) -> None:
    project = tmp_path / "chronicle-lab"
    project.mkdir()
    (project / ".git").mkdir()
    (project / "package.json").write_text('{"name":"chronicle-lab"}', encoding="utf-8")
    (project / "pyproject.toml").write_text("[project]\nname='chronicle-lab'\n", encoding="utf-8")

    result = DevelopmentSourceCollector().collect(CollectionContext(roots=(tmp_path,), max_depth=2))

    project_events = [
        event for event in result.events if event.event_type == EventType.PROJECT_DETECTED
    ]
    technology_events = [
        event for event in result.events if event.event_type == EventType.TECHNOLOGY_OBSERVED
    ]
    technologies = {event.metadata["technology"] for event in technology_events}

    assert len(project_events) == 1
    assert {"JavaScript", "TypeScript", "Python"}.issubset(technologies)
    assert any(
        relationship.relationship_type == RelationshipType.HAS_TECHNOLOGY
        for event in technology_events
        for relationship in event.relationships
    )
