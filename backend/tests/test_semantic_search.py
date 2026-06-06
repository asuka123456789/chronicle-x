from __future__ import annotations

import json
import sys
from datetime import UTC, datetime

from chroniclex import cli as cli_module
from chroniclex.api.main import create_app
from chroniclex.collectors import CollectionContext, DocumentCollector
from chroniclex.domain.events import EventType, Evidence, LifeEvent
from chroniclex.persistence import (
    EventRepository,
    create_schema,
    create_sqlite_engine,
    session_factory,
)
from chroniclex.persistence.models import SemanticVectorIndexRecord
from chroniclex.search import (
    DocumentPreviewGateConfig,
    HashingEmbeddingProvider,
    SemanticSearchConfig,
    SemanticSearchService,
    SemanticVectorIndex,
    evaluate_document_preview_gate,
)
from chroniclex.settings import Settings
from fastapi.testclient import TestClient
from sqlalchemy import func, select


def test_semantic_search_embeds_safe_document_preview_and_preserves_evidence(tmp_path) -> None:
    document = tmp_path / "roadmap.md"
    document.write_text(
        "Orion migration plan with durable provenance gates and source identifiers.",
        encoding="utf-8",
    )
    event = DocumentCollector().collect(
        CollectionContext(roots=(tmp_path,), max_depth=1, content_preview_bytes=512)
    ).events[0]

    result = SemanticSearchService(
        SemanticSearchConfig(limit=3, min_score=0.05),
    ).search("orion provenance", (event,), generated_at=datetime(2026, 6, 1, tzinfo=UTC))

    payload = result.to_dict()
    assert payload["search"] == "chroniclex_semantic_search"
    assert payload["embedding_provider"]["local"] is True
    assert payload["stats"]["document_previews_embedded"] == 1
    assert payload["stats"]["document_previews_rejected"] == 0
    assert len(payload["results"]) == 1
    hit = payload["results"][0]
    assert hit["event_id"] == event.id
    assert hit["source_event_ids"] == [event.id]
    assert "document_preview" in hit["indexed_fields"]
    assert hit["safety"]["document_preview_embedded"] is True
    assert hit["safety"]["document_preview_gate"]["eligible"] is True
    assert hit["safety"]["document_preview_gate"]["policy_name"] == "default"
    assert hit["source"]["collector"] == "documents"


def test_semantic_search_refuses_preview_without_parser_provenance() -> None:
    event = _unsafe_document_event(
        content_preview="zqxvneedle should not be embedded without provenance"
    )

    decision = evaluate_document_preview_gate(event, DocumentPreviewGateConfig())
    result = SemanticSearchService(SemanticSearchConfig(min_score=0.2)).search(
        "zqxvneedle",
        (event,),
    )

    assert decision.eligible is False
    assert decision.reason == "missing_parser_provenance"
    assert result.to_dict()["results"] == []
    assert result.stats["document_previews_embedded"] == 0
    assert result.stats["document_previews_rejected"] == 1
    assert result.stats["document_preview_rejection_reasons"] == {
        "missing_parser_provenance": 1
    }


def test_semantic_search_excludes_inferred_events_by_default() -> None:
    source = LifeEvent.create(
        event_type=EventType.DOCUMENT_OBSERVED,
        occurred_at=datetime(2026, 1, 1, tzinfo=UTC),
        title="Document observed: local search notes",
        summary="Local semantic search evidence.",
        source=Evidence(
            source_uri="file:///search/source.md",
            collector="documents",
            observed_at=datetime(2026, 1, 2, tzinfo=UTC),
        ),
    )
    inferred = LifeEvent.create(
        event_type=EventType.NARRATIVE_GENERATED,
        occurred_at=datetime(2026, 1, 3, tzinfo=UTC),
        title="Narrative generated: hidden semantic search",
        summary="Narrative result.",
        source=Evidence(
            source_uri="chroniclex://narrative/1",
            collector="narrative_generator",
            observed_at=datetime(2026, 1, 4, tzinfo=UTC),
        ),
    )

    excluded = SemanticSearchService(SemanticSearchConfig(min_score=0.01)).search(
        "semantic search",
        (source, inferred),
    )
    included = SemanticSearchService(
        SemanticSearchConfig(min_score=0.01, include_inferred=True)
    ).search("semantic search", (source, inferred))

    assert excluded.stats["source_events_considered"] == 2
    assert excluded.stats["inferred_events_excluded"] == 1
    assert {hit.event.id for hit in excluded.hits} == {source.id}
    assert included.stats["inferred_events_excluded"] == 0
    assert {hit.event.id for hit in included.hits} == {source.id, inferred.id}


def test_api_returns_semantic_search_results_with_safety_metadata(tmp_path) -> None:
    document = tmp_path / "memo.md"
    document.write_text("Project Atlas semantic recall notes.", encoding="utf-8")
    event = DocumentCollector().collect(
        CollectionContext(roots=(tmp_path,), max_depth=1, content_preview_bytes=512)
    ).events[0]
    app = create_app(Settings(database_path=tmp_path / "api.sqlite3"))
    app.state.repository.add_events((event,))
    app.state.graph.add_events((event,))

    with TestClient(app) as client:
        response = client.get(
            "/search/semantic",
            params={"query": "atlas recall", "limit": 5, "min_score": 0.01},
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["search"] == "chroniclex_semantic_search"
    assert payload["stats"]["source_events_indexed"] == 1
    assert payload["stats"]["document_previews_embedded"] == 1
    assert payload["stats"]["vector_index"]["persistent"] is True
    assert payload["stats"]["vector_index"]["health"]["is_current"] is True
    assert payload["results"][0]["event_id"] == event.id
    assert payload["results"][0]["source_event_ids"] == [event.id]
    assert payload["results"][0]["safety"]["document_preview_gate"]["eligible"] is True


def test_persisted_vector_index_embeds_safe_preview_without_storing_raw_text(tmp_path) -> None:
    preview_text = "Orion persistent vector index stores only hashes and vectors."
    document = tmp_path / "persistent-vector.md"
    document.write_text(preview_text, encoding="utf-8")
    event = DocumentCollector().collect(
        CollectionContext(roots=(tmp_path,), max_depth=1, content_preview_bytes=512)
    ).events[0]
    sessions = _repository_sessions(tmp_path / "vectors.sqlite3")
    repository = EventRepository(sessions)
    repository.add_events((event,))

    result = SemanticVectorIndex(
        sessions,
        SemanticSearchConfig(min_score=0.01),
    ).search("orion vector", (event,))

    assert result.to_dict()["results"][0]["event_id"] == event.id
    assert result.stats["vector_index"]["rows_rebuilt"] == 1
    with sessions() as session:
        row = session.execute(select(SemanticVectorIndexRecord)).scalar_one()

    assert row.event_id == event.id
    assert row.document_preview_embedded is True
    assert row.document_preview_gate is not None
    assert row.document_preview_gate["eligible"] is True
    assert "document_preview" in row.indexed_fields
    assert len(row.vector) == HashingEmbeddingProvider().dimensions
    stored_payload = {
        "indexed_fields": row.indexed_fields,
        "document_preview_gate": row.document_preview_gate,
        "vector": row.vector,
        "text_hash": row.text_hash,
        "payload_hash": row.payload_hash,
    }
    assert preview_text not in json.dumps(stored_payload, ensure_ascii=False)


def test_persisted_vector_index_rejects_unsafe_preview_and_hides_preview_text(tmp_path) -> None:
    unsafe_preview = "zqxvneedle must not be embedded or persisted"
    event = _unsafe_document_event(content_preview=unsafe_preview)
    sessions = _repository_sessions(tmp_path / "unsafe-vectors.sqlite3")
    repository = EventRepository(sessions)
    repository.add_events((event,))

    result = SemanticVectorIndex(
        sessions,
        SemanticSearchConfig(min_score=0.2),
    ).search("zqxvneedle", (event,))

    assert result.to_dict()["results"] == []
    assert result.stats["document_previews_embedded"] == 0
    assert result.stats["document_previews_rejected"] == 1
    with sessions() as session:
        row = session.execute(select(SemanticVectorIndexRecord)).scalar_one()

    assert row.document_preview_embedded is False
    assert row.document_preview_gate is not None
    assert row.document_preview_gate["reason"] == "missing_parser_provenance"
    assert "document_preview" not in row.indexed_fields
    assert unsafe_preview not in json.dumps(
        {
            "indexed_fields": row.indexed_fields,
            "document_preview_gate": row.document_preview_gate,
            "vector": row.vector,
            "text_hash": row.text_hash,
        },
        ensure_ascii=False,
    )


def test_persisted_vector_index_uses_provider_and_config_identity(tmp_path) -> None:
    event = _plain_event(title="Atlas local search note", summary="Atlas semantic recall.")
    sessions = _repository_sessions(tmp_path / "provider-vectors.sqlite3")
    repository = EventRepository(sessions)
    repository.add_events((event,))

    default_index = SemanticVectorIndex(sessions, SemanticSearchConfig())
    small_index = SemanticVectorIndex(
        sessions,
        SemanticSearchConfig(),
        provider=HashingEmbeddingProvider(dimensions=64),
    )

    default_index.ensure_current((event,))
    small_index.ensure_current((event,))

    assert default_index.identity.index_key != small_index.identity.index_key
    with sessions() as session:
        rows = session.execute(select(SemanticVectorIndexRecord)).scalars().all()
    assert {row.provider_dimensions for row in rows} == {64, 256}
    assert len({row.index_key for row in rows}) == 2


def test_event_replacement_invalidates_persisted_vector_rows(tmp_path) -> None:
    original = _plain_event(
        title="Legacy semantic topic",
        summary="Original vector text.",
        event_id="evt-replace-vector",
    )
    replacement = _plain_event(
        title="Durable semantic topic",
        summary="Replacement vector text.",
        event_id=original.id,
    )
    sessions = _repository_sessions(tmp_path / "replace-vectors.sqlite3")
    repository = EventRepository(sessions)
    repository.add_events((original,))
    index = SemanticVectorIndex(sessions, SemanticSearchConfig(min_score=0.01))

    index.ensure_current((original,))
    assert _semantic_vector_row_count(sessions) == 1

    repository.add_events((replacement,))

    assert _semantic_vector_row_count(sessions) == 0
    result = index.search("durable replacement", (replacement,))
    assert result.to_dict()["results"][0]["event_id"] == replacement.id
    assert _semantic_vector_row_count(sessions) == 1


def test_api_reports_semantic_vector_index_health_and_rebuilds(tmp_path) -> None:
    document = tmp_path / "health.md"
    document.write_text("Semantic vector health endpoint body.", encoding="utf-8")
    event = DocumentCollector().collect(
        CollectionContext(roots=(tmp_path,), max_depth=1, content_preview_bytes=512)
    ).events[0]
    app = create_app(Settings(database_path=tmp_path / "api-health.sqlite3"))
    app.state.repository.add_events((event,))
    app.state.graph.add_events((event,))

    with TestClient(app) as client:
        missing = client.get("/search/semantic/index/health")
        rebuilt = client.post("/search/semantic/index/rebuild")
        current = client.get("/search/semantic/index/health")

    assert missing.status_code == 200
    assert missing.json()["missing_event_count"] == 1
    assert missing.json()["is_current"] is False
    assert rebuilt.status_code == 200
    assert rebuilt.json()["is_current"] is True
    assert rebuilt.json()["indexable_event_count"] == 1
    assert current.json()["is_current"] is True


def test_semantic_search_cli_outputs_json(tmp_path, monkeypatch, capsys) -> None:
    document = tmp_path / "cli-search.md"
    document.write_text("CLI semantic search preview body.", encoding="utf-8")
    event = DocumentCollector().collect(
        CollectionContext(roots=(tmp_path,), max_depth=1, content_preview_bytes=512)
    ).events[0]
    database = tmp_path / "semantic.sqlite3"
    engine = create_sqlite_engine(database)
    create_schema(engine)
    EventRepository(session_factory(engine)).add_events((event,))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "chroniclex",
            "semantic-search",
            "--database",
            str(database),
            "--query",
            "semantic preview",
            "--min-score",
            "0.01",
        ],
    )

    cli_module.main()

    payload = json.loads(capsys.readouterr().out)
    assert payload["search"] == "chroniclex_semantic_search"
    assert payload["stats"]["vector_index"]["persistent"] is True
    assert payload["results"][0]["event_id"] == event.id
    assert payload["results"][0]["source_event_ids"] == [event.id]


def test_semantic_vector_index_cli_health_and_rebuild(tmp_path, monkeypatch, capsys) -> None:
    event = _plain_event(
        title="CLI vector index health",
        summary="CLI rebuilds semantic vectors.",
    )
    database = tmp_path / "semantic-index.sqlite3"
    sessions = _repository_sessions(database)
    EventRepository(sessions).add_events((event,))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "chroniclex",
            "semantic-index-rebuild",
            "--database",
            str(database),
        ],
    )

    cli_module.main()

    rebuilt = json.loads(capsys.readouterr().out)
    assert rebuilt["is_current"] is True
    assert rebuilt["indexable_event_count"] == 1

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "chroniclex",
            "semantic-index-health",
            "--database",
            str(database),
        ],
    )

    cli_module.main()

    health = json.loads(capsys.readouterr().out)
    assert health["is_current"] is True
    assert health["indexed_event_count"] == 1


def _repository_sessions(database):
    engine = create_sqlite_engine(database)
    create_schema(engine)
    return session_factory(engine)


def _semantic_vector_row_count(sessions) -> int:
    with sessions() as session:
        return int(
            session.scalar(select(func.count()).select_from(SemanticVectorIndexRecord))
            or 0
        )


def _plain_event(
    *,
    title: str,
    summary: str,
    event_id: str | None = None,
) -> LifeEvent:
    return LifeEvent.create(
        event_type=EventType.FILE_OBSERVED,
        occurred_at=datetime(2026, 1, 1, tzinfo=UTC),
        title=title,
        summary=summary,
        source=Evidence(
            source_uri=f"file:///plain/{event_id or title}.txt",
            collector="filesystem",
            observed_at=datetime(2026, 1, 2, tzinfo=UTC),
        ),
        event_id=event_id,
    )


def _unsafe_document_event(*, content_preview: str) -> LifeEvent:
    return LifeEvent.create(
        event_type=EventType.DOCUMENT_OBSERVED,
        occurred_at=datetime(2026, 1, 1, tzinfo=UTC),
        title="Document observed: bland.md",
        summary="A bland document was observed.",
        source=Evidence(
            source_uri="file:///unsafe/bland.md",
            collector="documents",
            observed_at=datetime(2026, 1, 2, tzinfo=UTC),
            attributes={
                "redaction_applied_before_storage": True,
                "preview_redaction_policy": {
                    "name": "default",
                    "rules": [
                        "private_key",
                        "jwt",
                        "bearer_token",
                        "secret_assignment",
                        "email",
                    ],
                    "custom_regex_allowed": False,
                },
            },
        ),
        metadata={
            "name": "bland.md",
            "content_preview": content_preview,
            "content_preview_available": True,
            "content_preview_returned_bytes": len(content_preview.encode("utf-8")),
            "content_preview_effective_bytes": 512,
            "redaction_applied_before_storage": True,
            "content_preview_redaction_policy": {
                "name": "default",
                "rules": [
                    "private_key",
                    "jwt",
                    "bearer_token",
                    "secret_assignment",
                    "email",
                ],
                "custom_regex_allowed": False,
            },
        },
    )
