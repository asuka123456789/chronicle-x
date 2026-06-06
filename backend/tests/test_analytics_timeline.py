from __future__ import annotations

from datetime import UTC, datetime

from chroniclex.analytics import TimelineAnalyticsConfig, TimelineAnalyticsService
from chroniclex.domain.events import EntityRef, EntityType, EventType, Evidence, LifeEvent


def test_timeline_analytics_groups_years_and_preserves_source_ids() -> None:
    alpha_python = _project_technology_event(
        datetime(2025, 5, 1, tzinfo=UTC),
        "alpha",
        "Python",
        index=1,
    )
    alpha_docs = _document_event(datetime(2025, 6, 1, tzinfo=UTC), "alpha", "markdown", index=2)
    beta_rust = _project_technology_event(
        datetime(2026, 2, 1, tzinfo=UTC),
        "beta",
        "Rust",
        index=3,
    )
    browser = _website_event(datetime(2026, 3, 1, tzinfo=UTC), "docs.python.org", index=4)

    result = TimelineAnalyticsService(TimelineAnalyticsConfig(top_limit=3)).summarize(
        (beta_rust, alpha_docs, browser, alpha_python),
        generated_at=datetime(2026, 6, 1, tzinfo=UTC),
    )

    assert result.warnings == ()
    assert result.stats["source_events_used"] == 4
    assert result.totals["event_count"] == 4
    assert result.totals["source_event_ids"] == [
        alpha_python.id,
        alpha_docs.id,
        beta_rust.id,
        browser.id,
    ]
    assert [year["year"] for year in result.years] == [2025, 2026]

    first_year, second_year = result.years
    assert first_year["source_event_ids"] == [alpha_python.id, alpha_docs.id]
    assert first_year["top_projects"][0]["key"] == "project:alpha"
    assert first_year["top_projects"][0]["source_event_ids"] == [
        alpha_python.id,
        alpha_docs.id,
    ]
    assert {row["label"] for row in first_year["top_interests"]} >= {"Python", "markdown"}
    assert second_year["event_count"] == 2
    assert {row["label"] for row in second_year["top_interests"]} >= {"Rust", "docs.python.org"}


def test_timeline_analytics_excludes_inferred_events_by_default() -> None:
    source = _project_technology_event(
        datetime(2026, 1, 1, tzinfo=UTC),
        "alpha",
        "Python",
        index=1,
    )
    inferred = LifeEvent.create(
        event_type=EventType.PROJECT_DORMANCY_DETECTED,
        occurred_at=datetime(2026, 5, 1, tzinfo=UTC),
        title="Project dormant: alpha",
        summary="Inferred project state.",
        source=Evidence(
            source_uri="chroniclex://inference/projects/dormancy/alpha",
            collector="project_dormancy_detector",
            observed_at=datetime(2026, 5, 2, tzinfo=UTC),
        ),
        entities=(EntityRef(kind=EntityType.PROJECT, key="project:alpha", label="alpha"),),
    )

    excluded = TimelineAnalyticsService().summarize((source, inferred))
    included = TimelineAnalyticsService(
        TimelineAnalyticsConfig(include_inferred=True)
    ).summarize((source, inferred))

    assert excluded.stats["source_events_considered"] == 2
    assert excluded.stats["source_events_used"] == 1
    assert excluded.stats["inferred_events_excluded"] == 1
    assert excluded.totals["source_event_ids"] == [source.id]
    assert included.stats["source_events_used"] == 2
    assert included.totals["source_event_ids"] == [source.id, inferred.id]


def _project_technology_event(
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
        summary=f"{technology_name} evidence was observed in {project_name}.",
        source=Evidence(
            source_uri=f"file:///analytics/{project_name}/{index}.toml",
            collector="development_sources",
            observed_at=datetime(2026, 1, 1, tzinfo=UTC),
        ),
        metadata={"technology": technology_name},
        entities=(project, technology),
        confidence=0.9,
    )


def _document_event(
    occurred_at: datetime,
    project_name: str,
    document_kind: str,
    *,
    index: int,
) -> LifeEvent:
    project = EntityRef(
        kind=EntityType.PROJECT,
        key=f"project:{project_name}",
        label=project_name,
    )
    document = EntityRef(
        kind=EntityType.DOCUMENT,
        key=f"document:{project_name}:{index}",
        label=f"{project_name}-{index}.md",
    )
    return LifeEvent.create(
        event_type=EventType.DOCUMENT_OBSERVED,
        occurred_at=occurred_at,
        title=f"Document observed: {document.label}",
        summary="A project document was observed.",
        source=Evidence(
            source_uri=f"file:///analytics/{project_name}/{index}.md",
            collector="documents",
            observed_at=datetime(2026, 1, 1, tzinfo=UTC),
        ),
        metadata={"document_kind": document_kind},
        entities=(project, document),
        confidence=0.96,
    )


def _website_event(occurred_at: datetime, domain: str, *, index: int) -> LifeEvent:
    website = EntityRef(kind=EntityType.WEBSITE, key=f"website:{domain}", label=domain)
    return LifeEvent.create(
        event_type=EventType.WEBSITE_VISITED,
        occurred_at=occurred_at,
        title=f"Website visited: {domain}",
        summary=f"Browser history recorded a visit to {domain}.",
        source=Evidence(
            source_uri=f"https://{domain}/{index}",
            collector="browser_history",
            observed_at=datetime(2026, 1, 1, tzinfo=UTC),
        ),
        metadata={"domain": domain, "browser": "Chrome"},
        entities=(website,),
        confidence=0.92,
    )
