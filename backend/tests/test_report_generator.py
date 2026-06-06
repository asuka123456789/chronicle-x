from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from chroniclex import cli as cli_module
from chroniclex.api.main import create_app
from chroniclex.domain.events import EntityRef, EntityType, EventType, Evidence, LifeEvent
from chroniclex.narrative import (
    REPORT_GENERATOR_COLLECTOR,
    ReportGenerationConfig,
    ReportGenerator,
)
from chroniclex.persistence import (
    EventRepository,
    create_schema,
    create_sqlite_engine,
    session_factory,
)
from chroniclex.settings import Settings
from fastapi.testclient import TestClient


def test_report_generator_preserves_citations_and_narrative_event() -> None:
    events = (
        _project_event(datetime(2026, 1, 1, tzinfo=UTC), "atlas", "Python"),
        _website_event(datetime(2026, 1, 2, tzinfo=UTC), "atlas.example"),
    )

    result = ReportGenerator(ReportGenerationConfig(max_citations=4)).generate(
        events,
        generated_at=datetime(2026, 2, 1, tzinfo=UTC),
        title="Atlas evidence report",
    )
    payload = result.to_dict()

    assert payload["report_generator"] == "chroniclex_report_generator"
    assert result.report.source_event_ids == tuple(event.id for event in events)
    assert result.report.citations[0].event.id == events[0].id
    assert "[E1]" in result.report.markdown
    assert "Citation appendix" in result.report.markdown
    assert result.narrative_event.event_type == EventType.NARRATIVE_GENERATED
    assert result.narrative_event.source.collector == REPORT_GENERATOR_COLLECTOR
    assert result.narrative_event.source.attributes["source_event_ids"] == [
        event.id for event in events
    ]
    assert result.narrative_event.metadata["citation_count"] == 2


def test_report_citation_payload_preserves_inferred_upstream_source_ids() -> None:
    source = _project_event(datetime(2026, 1, 1, tzinfo=UTC), "atlas", "Python")
    inferred = LifeEvent.create(
        event_type=EventType.LIFE_CHAPTER_DETECTED,
        occurred_at=datetime(2026, 1, 2, tzinfo=UTC),
        title="Chapter detected: Atlas",
        summary="A deterministic chapter was detected from Atlas evidence.",
        source=Evidence(
            source_uri="chroniclex://inference/chapters/test",
            collector="chapter_detector",
            observed_at=datetime(2026, 1, 2, tzinfo=UTC),
        ),
        metadata={"source_event_ids": [source.id]},
        confidence=0.7,
    )

    payload = ReportGenerator(
        ReportGenerationConfig(include_inferred=True)
    ).generate((inferred,), generated_at=datetime(2026, 2, 1, tzinfo=UTC)).to_dict()

    citation = payload["report"]["citations"][0]
    assert citation["event_id"] == inferred.id
    assert citation["source_event_ids"] == [inferred.id, source.id]


def test_report_generator_never_quotes_unsafe_document_preview() -> None:
    unsafe = _document_event(
        content_preview="zqxvneedle private phrase should not be quoted",
        parser_provenance=None,
    )

    result = ReportGenerator(
        ReportGenerationConfig(include_document_preview_snippets=True)
    ).generate((unsafe,), generated_at=datetime(2026, 2, 1, tzinfo=UTC))

    assert "zqxvneedle" not in result.report.markdown
    assert result.stats["document_previews_rejected"] == 1
    assert result.stats["document_preview_rejection_reasons"] == {
        "missing_parser_provenance": 1
    }
    assert result.report.omissions[0].reason == "document_preview_gate:missing_parser_provenance"
    assert result.report.omissions[0].details is not None
    assert result.report.omissions[0].details["preview_body_included"] is False


def test_report_generator_quotes_only_gated_document_preview_when_enabled() -> None:
    safe = _document_event(
        content_preview="Safe redacted preview phrase for report snippets.",
        parser_provenance=_parser_provenance(),
    )

    result = ReportGenerator(
        ReportGenerationConfig(include_document_preview_snippets=True)
    ).generate((safe,), generated_at=datetime(2026, 2, 1, tzinfo=UTC))

    assert "Safe redacted preview phrase" in result.report.markdown
    assert result.stats["document_preview_snippets_included"] == 1
    assert result.stats["document_previews_rejected"] == 0
    assert result.report.omissions == ()


def test_generate_report_api_returns_preview_without_persisting(tmp_path: Path) -> None:
    event = _project_event(datetime(2026, 1, 1, tzinfo=UTC), "atlas", "Python")
    app = create_app(Settings(database_path=tmp_path / "api.sqlite3"))
    app.state.repository.add_events((event,))
    app.state.graph.add_events((event,))

    with TestClient(app) as client:
        response = client.post(
            "/generate/report",
            json={"title": "API report", "max_citations": 4},
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["events_persisted"] == 0
    assert payload["report"]["title"] == "API report"
    assert payload["report"]["citations"][0]["event_id"] == event.id
    assert payload["narrative_event"]["event_type"] == "NarrativeGenerated"
    assert app.state.repository.count() == 1


def test_generate_report_cli_can_persist_narrative_event(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    database_path = tmp_path / "chroniclex.sqlite3"
    engine = create_sqlite_engine(database_path)
    create_schema(engine)
    repository = EventRepository(session_factory(engine))
    repository.add_events(
        (_project_event(datetime(2026, 1, 1, tzinfo=UTC), "atlas", "Python"),)
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "chroniclex",
            "generate-report",
            "--database",
            str(database_path),
            "--title",
            "CLI report",
            "--persist",
        ],
    )

    cli_module.main()

    payload = json.loads(capsys.readouterr().out)
    assert payload["report_generator"] == "chroniclex_report_generator"
    assert payload["events_persisted"] == 1
    assert payload["report"]["title"] == "CLI report"
    assert payload["narrative_event"]["event_type"] == "NarrativeGenerated"
    assert repository.count() == 2


def _project_event(occurred_at: datetime, project_name: str, technology_name: str) -> LifeEvent:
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
        confidence=0.9,
    )


def _website_event(occurred_at: datetime, domain: str) -> LifeEvent:
    website = EntityRef(kind=EntityType.WEBSITE, key=f"website:{domain}", label=domain)
    return LifeEvent.create(
        event_type=EventType.WEBSITE_VISITED,
        occurred_at=occurred_at,
        title=f"Website visited: {domain}",
        summary=f"Browser history recorded a visit to {domain}.",
        source=Evidence(
            source_uri=f"https://{domain}/notes",
            collector="browser_history",
            observed_at=datetime(2026, 1, 1, tzinfo=UTC),
        ),
        metadata={"domain": domain, "browser": "Chrome"},
        entities=(website,),
        confidence=0.85,
    )


def _document_event(
    *,
    content_preview: str,
    parser_provenance: dict[str, object] | None,
) -> LifeEvent:
    policy = {
        "name": "default",
        "rules": ["private_key", "jwt", "bearer_token", "secret_assignment", "email"],
        "custom_regex_allowed": False,
    }
    metadata: dict[str, object] = {
        "name": "report-source.md",
        "content_preview": content_preview,
        "content_preview_available": True,
        "content_preview_returned_bytes": len(content_preview.encode("utf-8")),
        "content_preview_effective_bytes": 512,
        "redaction_applied_before_storage": True,
        "content_preview_redaction_policy": policy,
        "document_kind": "markdown",
    }
    attributes: dict[str, object] = {
        "redaction_applied_before_storage": True,
        "preview_redaction_policy": policy,
    }
    if parser_provenance is not None:
        metadata["parser_provenance"] = parser_provenance
        attributes["parser_provenance"] = parser_provenance
    return LifeEvent.create(
        event_type=EventType.DOCUMENT_OBSERVED,
        occurred_at=datetime(2026, 1, 1, tzinfo=UTC),
        title="Document observed: report-source.md",
        summary="A markdown report source document was observed.",
        source=Evidence(
            source_uri="file:///workspace/report-source.md",
            collector="documents",
            observed_at=datetime(2026, 1, 2, tzinfo=UTC),
            attributes=attributes,
        ),
        metadata=metadata,
        confidence=0.95,
    )


def _parser_provenance() -> dict[str, object]:
    return {
        "parser_name": "plain_text_preview",
        "parser_version": "0.1.0",
        "parser_kind": "markdown",
        "strategy": "bounded_text_read",
        "read_limits": {"max_bytes": 512},
        "external_dependency": False,
    }
