from __future__ import annotations

import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from time import sleep
from urllib.parse import quote

import pytest
from chroniclex.api.jobs import ScanJobResult
from chroniclex.api.main import create_app
from chroniclex.domain.event_schema import CURRENT_LIFE_EVENT_SCHEMA_VERSION
from chroniclex.domain.events import (
    EntityRef,
    EntityType,
    EventType,
    Evidence,
    LifeEvent,
    Relationship,
    RelationshipType,
)
from chroniclex.persistence import create_schema, create_sqlite_engine, session_factory
from chroniclex.persistence.models import EventRecord
from chroniclex.settings import Settings
from fastapi.testclient import TestClient


def test_settings_reads_and_normalizes_local_api_network_boundary(
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.setenv("CHRONICLEX_DB", str(tmp_path / "api.sqlite3"))
    monkeypatch.setenv("CHRONICLEX_API_BIND_HOST", "localhost")
    monkeypatch.setenv(
        "CHRONICLEX_API_ALLOWED_HOSTS",
        "LOCALHOST,127.0.0.1,[::1]:8000,testserver",
    )
    monkeypatch.setenv(
        "CHRONICLEX_API_ALLOWED_ORIGINS",
        "http://LOCALHOST:5173/,http://[::1]:8000",
    )

    settings = Settings.from_environment()

    assert settings.api_bind_host == "localhost"
    assert settings.api_allowed_hosts == (
        "localhost",
        "127.0.0.1",
        "::1",
        "testserver",
    )
    assert settings.api_allowed_origins == (
        "http://localhost:5173",
        "http://[::1]:8000",
    )


def test_settings_reads_collector_sandbox_contract(
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.setenv("CHRONICLEX_DB", str(tmp_path / "api.sqlite3"))
    monkeypatch.setenv("CHRONICLEX_COLLECTOR_PLUGIN_SANDBOX_BACKEND", "python_runtime_guards")
    monkeypatch.setenv("CHRONICLEX_COLLECTOR_PLUGIN_REQUIRE_OS_SANDBOX", "true")

    settings = Settings.from_environment()
    plugin_config = settings.collector_plugin_config()

    assert settings.collector_plugin_sandbox_backend == "python_runtime_guards"
    assert settings.collector_plugin_require_os_sandbox is True
    assert plugin_config.sandbox_backend_name == "python_runtime_guards"
    assert plugin_config.require_os_sandbox is True


def test_settings_rejects_invalid_collector_sandbox_boolean(
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.setenv("CHRONICLEX_DB", str(tmp_path / "api.sqlite3"))
    monkeypatch.setenv("CHRONICLEX_COLLECTOR_PLUGIN_REQUIRE_OS_SANDBOX", "sometimes")

    with pytest.raises(ValueError, match="CHRONICLEX_COLLECTOR_PLUGIN_REQUIRE_OS_SANDBOX"):
        Settings.from_environment()


@pytest.mark.parametrize(
    "setting_overrides",
    [
        {"api_bind_host": "0.0.0.0"},
        {"api_allowed_hosts": ("*",)},
        {"api_allowed_hosts": ("192.168.1.10",)},
        {"api_allowed_origins": ("*",)},
        {"api_allowed_origins": ("http://example.com:5173",)},
        {"api_allowed_origins": ("http://127.0.0.1:5173/path",)},
    ],
)
def test_settings_rejects_non_local_api_network_boundaries(
    setting_overrides,
    tmp_path,
) -> None:
    with pytest.raises(ValueError, match="CHRONICLEX_API"):
        Settings(database_path=tmp_path / "api.sqlite3", **setting_overrides)


@pytest.mark.parametrize(
    "host",
    [
        "testserver",
        "127.0.0.1",
        "127.0.0.1:8000",
        "localhost",
        "localhost:8000",
        "[::1]",
        "[::1]:8000",
    ],
)
def test_api_accepts_allowed_local_host_headers(host, tmp_path) -> None:
    with TestClient(create_app(Settings(database_path=tmp_path / "api.sqlite3"))) as client:
        response = client.get("/health", headers={"Host": host})

    assert response.status_code == 200


@pytest.mark.parametrize(
    "host",
    [
        "evil.example",
        "192.168.1.10:8000",
        "0.0.0.0:8000",
        "localhost.evil.example",
        "127.0.0.1.evil.example",
        "[::1]evil",
    ],
)
def test_api_rejects_non_local_host_headers(host, tmp_path) -> None:
    with TestClient(create_app(Settings(database_path=tmp_path / "api.sqlite3"))) as client:
        response = client.get("/health", headers={"Host": host})

    assert response.status_code == 400
    assert response.text == "Invalid host header"


def test_api_cors_allows_explicit_loopback_origins(tmp_path) -> None:
    with TestClient(create_app(Settings(database_path=tmp_path / "api.sqlite3"))) as client:
        response = client.options(
            "/health",
            headers={
                "Host": "testserver",
                "Origin": "http://127.0.0.1:5173",
                "Access-Control-Request-Method": "GET",
            },
        )
        ipv6_response = client.options(
            "/health",
            headers={
                "Host": "[::1]:8000",
                "Origin": "http://[::1]:5173",
                "Access-Control-Request-Method": "GET",
            },
        )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://127.0.0.1:5173"
    assert response.headers.get("access-control-allow-credentials") != "true"
    assert ipv6_response.status_code == 200
    assert ipv6_response.headers["access-control-allow-origin"] == "http://[::1]:5173"


def test_api_cors_rejects_non_loopback_origins(tmp_path) -> None:
    with TestClient(create_app(Settings(database_path=tmp_path / "api.sqlite3"))) as client:
        response = client.options(
            "/health",
            headers={
                "Host": "testserver",
                "Origin": "http://evil.example:5173",
                "Access-Control-Request-Method": "GET",
            },
        )

    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers


def test_api_rejects_bad_host_before_cors_preflight(tmp_path) -> None:
    with TestClient(create_app(Settings(database_path=tmp_path / "api.sqlite3"))) as client:
        response = client.options(
            "/health",
            headers={
                "Host": "evil.example",
                "Origin": "http://127.0.0.1:5173",
                "Access-Control-Request-Method": "GET",
            },
        )

    assert response.status_code == 400
    assert response.text == "Invalid host header"
    assert "access-control-allow-origin" not in response.headers


def test_cli_serve_api_uses_validated_loopback_bind_host(monkeypatch, tmp_path) -> None:
    import chroniclex.cli as cli_module

    calls = {}

    def fake_run(app, *, host, port) -> None:
        calls["host"] = host
        calls["port"] = port
        calls["database_path"] = app.state.settings.database_path

    monkeypatch.setenv("CHRONICLEX_DB", str(tmp_path / "api.sqlite3"))
    monkeypatch.setenv("CHRONICLEX_API_BIND_HOST", "localhost")
    monkeypatch.setattr(sys, "argv", ["chroniclex", "serve-api", "--port", "8787"])
    monkeypatch.setattr("uvicorn.run", fake_run)

    cli_module.main()

    assert calls == {
        "host": "localhost",
        "port": 8787,
        "database_path": tmp_path / "api.sqlite3",
    }


def test_cli_serve_api_rejects_non_loopback_bind_host(monkeypatch, tmp_path) -> None:
    import chroniclex.cli as cli_module

    monkeypatch.setenv("CHRONICLEX_DB", str(tmp_path / "api.sqlite3"))
    monkeypatch.setattr(sys, "argv", ["chroniclex", "serve-api", "--host", "0.0.0.0"])

    with pytest.raises(SystemExit, match=r"serve-api: .*loopback"):
        cli_module.main()

def test_api_health_and_collector_manifest(tmp_path) -> None:
    client = TestClient(create_app(Settings(database_path=tmp_path / "api.sqlite3")))

    health = client.get("/health")
    collectors = client.get("/collectors")

    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert health.json()["persisted_events"] == 0
    assert collectors.status_code == 200
    assert {collector["name"] for collector in collectors.json()} >= {
        "filesystem",
        "development_sources",
        "documents",
        "photo_exif",
    }


def test_api_collects_explicit_filesystem_root(tmp_path) -> None:
    (tmp_path / "note.md").write_text("hello", encoding="utf-8")
    client = TestClient(create_app(Settings(database_path=tmp_path / "api.sqlite3")))

    response = client.post(
        "/collect/filesystem",
        json={"roots": [str(tmp_path)], "max_depth": 1, "include_development_sources": False},
    )
    summary = client.get("/graph/summary")

    assert response.status_code == 200
    assert response.json()["events_collected"] >= 1
    assert summary.json()["events"] >= 1

    listed_events = client.get("/events").json()
    event_id = listed_events[0]["id"]
    detail = client.get(f"/events/{event_id}")
    missing = client.get("/events/not-a-real-event")

    assert detail.status_code == 200
    assert detail.json()["id"] == event_id
    assert detail.json()["source"]["collector"] == "filesystem"
    assert missing.status_code == 404


def test_api_rehydrates_graph_from_persisted_events_after_restart(tmp_path) -> None:
    db_path = tmp_path / "chroniclex.sqlite3"
    scan_root = tmp_path / "scan-root"
    scan_root.mkdir()
    observed_file = scan_root / "memory.md"
    observed_file.write_text("# remembered", encoding="utf-8")

    settings = Settings(database_path=db_path)
    first_client = TestClient(create_app(settings))

    collect_response = first_client.post(
        "/collect/filesystem",
        json={
            "roots": [str(scan_root)],
            "max_depth": 1,
            "include_development_sources": False,
        },
    )
    first_health = first_client.get("/health")
    first_summary = first_client.get("/graph/summary")

    assert collect_response.status_code == 200
    assert collect_response.json()["events_collected"] >= 1
    persisted_count = first_health.json()["persisted_events"]
    graph_event_count = first_summary.json()["events"]
    assert persisted_count >= 1
    assert graph_event_count == persisted_count

    restarted_client = TestClient(create_app(settings))
    restarted_health = restarted_client.get("/health")
    restarted_summary = restarted_client.get("/graph/summary")
    restarted_events = restarted_client.get("/events")

    assert restarted_health.status_code == 200
    assert restarted_summary.status_code == 200
    assert restarted_events.status_code == 200
    assert restarted_health.json()["persisted_events"] == persisted_count
    assert restarted_summary.json()["events"] == graph_event_count
    assert any(
        event["metadata"].get("path") == str(observed_file.resolve())
        for event in restarted_events.json()
    )


def test_api_reads_legacy_unversioned_payloads_through_schema_adapter(tmp_path) -> None:
    db_path = tmp_path / "legacy-api.sqlite3"
    engine = create_sqlite_engine(db_path)
    create_schema(engine)
    sessions = session_factory(engine)
    legacy_payload = {
        "id": "legacy-api-event",
        "event_type": EventType.FILE_OBSERVED.value,
        "occurred_at": "2026-01-01T00:00:00+00:00",
        "title": "File observed: legacy-api.md",
        "summary": "A legacy API payload without schema_version.",
        "source": {
            "source_uri": "file:///tmp/legacy-api.md",
            "collector": "filesystem",
            "observed_at": "2026-01-01T00:00:01+00:00",
        },
        "entities": [
            {
                "kind": EntityType.FILE.value,
                "key": "file:/tmp/legacy-api.md",
                "label": "legacy-api.md",
            }
        ],
    }
    with sessions() as session:
        session.merge(
            EventRecord(
                id=str(legacy_payload["id"]),
                event_type=str(legacy_payload["event_type"]),
                occurred_at=datetime(2026, 1, 1, tzinfo=UTC),
                source_uri="file:///tmp/legacy-api.md",
                collector="filesystem",
                confidence=1.0,
                payload=legacy_payload,
            )
        )
        session.commit()

    client = TestClient(create_app(Settings(database_path=db_path)))
    listed_events = client.get("/events")
    detail = client.get("/events/legacy-api-event")
    entity_key = quote("file:/tmp/legacy-api.md", safe="")
    entity_events = client.get(f"/graph/entities/{entity_key}/events")

    assert listed_events.status_code == 200
    assert detail.status_code == 200
    assert entity_events.status_code == 200
    assert listed_events.json()[0]["schema_version"] == CURRENT_LIFE_EVENT_SCHEMA_VERSION
    assert detail.json()["schema_version"] == CURRENT_LIFE_EVENT_SCHEMA_VERSION
    assert detail.json()["metadata"] == {}
    assert detail.json()["source"]["confidence"] == 1.0
    assert entity_events.json()["items"][0]["id"] == "legacy-api-event"
    assert "schema_version" not in legacy_payload


def test_api_filesystem_scan_job_reports_progress_and_completion(tmp_path) -> None:
    db_path = tmp_path / "chroniclex.sqlite3"
    scan_root = tmp_path / "scan-root"
    scan_root.mkdir()
    (scan_root / "journal.txt").write_text("metadata only", encoding="utf-8")
    client = TestClient(create_app(Settings(database_path=db_path)))

    started = client.post(
        "/collect/filesystem/jobs",
        json={
            "roots": [str(scan_root)],
            "max_depth": 1,
            "include_development_sources": False,
        },
    )

    assert started.status_code == 202
    job = started.json()
    assert job["status"] in {"queued", "running", "succeeded"}
    assert job["roots"] == [str(scan_root.resolve())]

    for _ in range(50):
        current = client.get(f"/collect/filesystem/jobs/{job['id']}")
        assert current.status_code == 200
        job = current.json()
        if job["status"] in {"succeeded", "failed"}:
            break
        sleep(0.05)

    assert job["status"] == "succeeded"
    assert job["stage"] == "completed"
    assert job["events_collected"] >= 1
    assert job["visited_paths"] >= 1
    assert "filesystem" in job["collectors"]

    health = client.get("/health").json()
    summary = client.get("/graph/summary").json()
    assert health["persisted_events"] == job["events_collected"]
    assert summary["events"] == job["events_collected"]


def test_api_collects_explicit_browser_history_root(tmp_path) -> None:
    profile = tmp_path / "Chrome" / "Default"
    history_path = profile / "History"
    _write_chromium_history(history_path)
    client = TestClient(create_app(Settings(database_path=tmp_path / "api.sqlite3")))

    response = client.post(
        "/collect/browser-history",
        json={"roots": [str(profile)], "max_events_per_profile": 10},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["collectors"] == ["browser_history"]
    assert payload["events_collected"] == 1
    event = client.get("/events").json()[0]
    assert event["event_type"] == "WebsiteVisited"
    assert event["source"]["attributes"]["copied_before_read"] is True
    assert client.get("/health").json()["persisted_events"] == 1


def test_api_previews_standard_browser_profiles_without_collecting(tmp_path) -> None:
    history_path = (
        tmp_path
        / "AppData"
        / "Local"
        / "Google"
        / "Chrome"
        / "User Data"
        / "Default"
        / "History"
    )
    _write_chromium_history(history_path)
    client = TestClient(create_app(Settings(database_path=tmp_path / "api.sqlite3")))

    response = client.get(
        "/collect/browser-history/profiles",
        params={"home": str(tmp_path), "platform_label": "windows"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload == [
        {
            "browser": "Chrome",
            "profile_name": "Default",
            "profile_path": str(history_path.parent),
            "history_path": str(history_path),
            "history_kind": "chromium",
            "root_for_collection": str(history_path.parent),
            "history_size_bytes": history_path.stat().st_size,
            "history_modified_at": payload[0]["history_modified_at"],
        }
    ]
    assert payload[0]["history_modified_at"].endswith("+00:00")
    assert client.get("/health").json()["persisted_events"] == 0


def test_api_collects_explicit_document_root_with_bounded_preview(tmp_path) -> None:
    document = tmp_path / "memo.md"
    document.write_text("private document preview text", encoding="utf-8")
    client = TestClient(create_app(Settings(database_path=tmp_path / "api.sqlite3")))

    response = client.post(
        "/collect/documents",
        json={
            "roots": [str(tmp_path)],
            "max_depth": 1,
            "content_preview_bytes": 14,
            "max_documents": 10,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["collectors"] == ["documents"]
    assert payload["events_collected"] == 1
    event = client.get("/events").json()[0]
    assert event["event_type"] == "DocumentObserved"
    assert event["source"]["collector"] == "documents"
    assert event["source"]["attributes"]["preview_stored"] is True
    assert len(event["metadata"]["content_preview"].encode("utf-8")) <= 14
    assert event["metadata"]["content_preview_redaction_policy"]["name"] == "default"
    assert event["metadata"]["parser_provenance"]["parser_name"] == "chroniclex_builtin"
    assert client.get("/health").json()["persisted_events"] == 1


def test_api_applies_document_redaction_policy_and_validates_rules(tmp_path) -> None:
    document = tmp_path / "callback.md"
    query_secret = "abcDEF123456"
    document.write_text(
        f"Open https://user:pass@example.test/callback?token={query_secret}",
        encoding="utf-8",
    )
    client = TestClient(create_app(Settings(database_path=tmp_path / "api.sqlite3")))

    response = client.post(
        "/collect/documents",
        json={
            "roots": [str(tmp_path)],
            "max_depth": 1,
            "content_preview_bytes": 256,
            "redaction_policy": "strict",
        },
    )
    invalid_policy = client.post(
        "/collect/documents",
        json={
            "roots": [str(tmp_path)],
            "redaction_policy": "none",
        },
    )
    invalid_rules = client.post(
        "/collect/documents",
        json={
            "roots": [str(tmp_path)],
            "redaction_policy": "custom",
        },
    )

    assert response.status_code == 200
    event = client.get("/events").json()[0]
    preview = event["metadata"]["content_preview"]
    assert "user:pass" not in preview
    assert query_secret not in preview
    assert event["metadata"]["content_preview_redaction_policy"]["name"] == "strict"
    assert "url_sensitive_query" in event["metadata"]["content_preview_redaction_kinds"]
    assert invalid_policy.status_code == 422
    assert invalid_rules.status_code == 422


def test_api_collects_explicit_photo_exif_root(tmp_path) -> None:
    photo = tmp_path / "snapshot.jpg"
    _write_minimal_jpeg(photo)
    client = TestClient(create_app(Settings(database_path=tmp_path / "api.sqlite3")))

    response = client.post(
        "/collect/photos/exif",
        json={"roots": [str(tmp_path)], "max_depth": 1, "include_geolocation": False},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["collectors"] == ["photo_exif"]
    assert payload["events_collected"] == 1
    event = client.get("/events").json()[0]
    assert event["event_type"] == "PhotoCaptured"
    assert event["source"]["collector"] == "photo_exif"
    assert event["source"]["attributes"]["image_body_read"] is False
    assert event["source"]["attributes"]["parser_provenance"]["parser_kind"] == "jpeg"
    assert event["metadata"]["name"] == photo.name
    assert event["metadata"]["photo_format"] == "jpeg"
    assert event["metadata"]["parser_provenance"]["external_dependency"] is False
    assert event["metadata"]["geolocation_included"] is False
    assert client.get("/health").json()["persisted_events"] == 1


def test_api_detects_and_persists_life_chapters(tmp_path) -> None:
    app = create_app(Settings(database_path=tmp_path / "api.sqlite3"))
    source_events = (
        _chapter_source_event(datetime(2026, 1, 1, tzinfo=UTC), "alpha", "Python", 1),
        _chapter_source_event(datetime(2026, 1, 2, tzinfo=UTC), "alpha", "Python", 2),
        _chapter_source_event(datetime(2026, 1, 3, tzinfo=UTC), "beta", "Rust", 3),
        _chapter_source_event(datetime(2026, 1, 4, tzinfo=UTC), "beta", "Rust", 4),
    )
    app.state.repository.add_events(source_events)
    app.state.graph.add_events(source_events)

    with TestClient(app) as client:
        response = client.post(
            "/infer/chapters",
            json={
                "min_events_per_chapter": 2,
                "max_gap_days": 30,
                "max_source_events": 100,
            },
        )
        chapter_search = client.get(
            "/events/search",
            params={"event_type": "LifeChapterDetected", "newest_first": False},
        )
        graph_summary = client.get("/graph/summary")

    assert response.status_code == 200
    payload = response.json()
    assert payload["chapters_detected"] == 2
    assert payload["events_persisted"] == 2
    assert payload["warnings"] == []
    assert payload["chapters"][0]["source"]["collector"] == "chapter_detector"
    assert "project_transition" in payload["chapters"][0]["metadata"]["boundary_reasons"]["end"]
    assert chapter_search.status_code == 200
    persisted_chapters = chapter_search.json()["items"]
    assert len(persisted_chapters) == 2
    assert persisted_chapters[0]["metadata"]["primary_projects"][0]["key"] == "project:alpha"
    assert graph_summary.json()["events"] == 6


def test_api_can_preview_life_chapters_without_persisting(tmp_path) -> None:
    app = create_app(Settings(database_path=tmp_path / "api.sqlite3"))
    source_events = (
        _chapter_source_event(datetime(2026, 2, 1, tzinfo=UTC), "alpha", "Python", 1),
        _chapter_source_event(datetime(2026, 2, 2, tzinfo=UTC), "alpha", "Python", 2),
    )
    app.state.repository.add_events(source_events)
    app.state.graph.add_events(source_events)

    with TestClient(app) as client:
        response = client.post(
            "/infer/chapters",
            json={"persist": False, "min_events_per_chapter": 2},
        )
        health = client.get("/health")
        chapter_search = client.get(
            "/events/search",
            params={"event_type": "LifeChapterDetected"},
        )

    assert response.status_code == 200
    assert response.json()["chapters_detected"] == 1
    assert response.json()["events_persisted"] == 0
    assert health.json()["persisted_events"] == 2
    assert chapter_search.json()["total"] == 0


def test_api_detects_and_persists_project_dormancy(tmp_path) -> None:
    app = create_app(Settings(database_path=tmp_path / "api.sqlite3"))
    source_events = (
        _project_dormancy_source_event(datetime(2026, 1, 1, tzinfo=UTC), "alpha", 1),
        _project_dormancy_source_event(datetime(2026, 2, 1, tzinfo=UTC), "alpha", 2),
    )
    app.state.repository.add_events(source_events)
    app.state.graph.add_events(source_events)

    with TestClient(app) as client:
        response = client.post(
            "/infer/projects/dormancy",
            json={
                "reference_at": "2026-06-01T00:00:00Z",
                "dormant_after_days": 60,
                "abandoned_after_days": 365,
                "max_source_events": 100,
            },
        )
        dormancy_search = client.get(
            "/events/search",
            params={"event_type": "ProjectDormancyDetected", "newest_first": False},
        )
        graph_summary = client.get("/graph/summary")

    assert response.status_code == 200
    payload = response.json()
    assert payload["projects_detected"] == 1
    assert payload["events_persisted"] == 1
    assert payload["warnings"] == []
    assert payload["projects"][0]["source"]["collector"] == "project_dormancy_detector"
    assert payload["projects"][0]["metadata"]["state"] == "dormant"
    assert payload["projects"][0]["metadata"]["source_event_ids"] == [
        event.id for event in source_events
    ]
    assert dormancy_search.status_code == 200
    persisted_projects = dormancy_search.json()["items"]
    assert len(persisted_projects) == 1
    assert persisted_projects[0]["metadata"]["project"]["key"] == "project:alpha"
    assert graph_summary.json()["events"] == 3


def test_api_can_preview_project_dormancy_without_persisting(tmp_path) -> None:
    app = create_app(Settings(database_path=tmp_path / "api.sqlite3"))
    source_event = _project_dormancy_source_event(
        datetime(2026, 1, 1, tzinfo=UTC),
        "alpha",
        1,
    )
    app.state.repository.add_events((source_event,))
    app.state.graph.add_events((source_event,))

    with TestClient(app) as client:
        response = client.post(
            "/infer/projects/dormancy",
            json={
                "persist": False,
                "reference_at": "2026-06-01T00:00:00Z",
                "dormant_after_days": 30,
            },
        )
        health = client.get("/health")
        dormancy_search = client.get(
            "/events/search",
            params={"event_type": "ProjectDormancyDetected"},
        )

    assert response.status_code == 200
    assert response.json()["projects_detected"] == 1
    assert response.json()["events_persisted"] == 0
    assert health.json()["persisted_events"] == 1
    assert dormancy_search.json()["total"] == 0


def test_api_searches_events_with_filters_and_page_metadata(tmp_path) -> None:
    app = create_app(Settings(database_path=tmp_path / "api.sqlite3"))
    older = _api_event(
        event_type=EventType.FILE_OBSERVED,
        occurred_at=datetime(2026, 1, 1, tzinfo=UTC),
        collector="filesystem",
        source_uri="file:///evidence/archive.txt",
        confidence=0.65,
    )
    middle = _api_event(
        event_type=EventType.DOCUMENT_OBSERVED,
        occurred_at=datetime(2026, 2, 1, tzinfo=UTC),
        collector="documents",
        source_uri="file:///evidence/memo.md",
        confidence=0.8,
    )
    newer = _api_event(
        event_type=EventType.WEBSITE_VISITED,
        occurred_at=datetime(2026, 3, 1, tzinfo=UTC),
        collector="browser_history",
        source_uri="https://example.com/research",
        confidence=0.95,
    )
    app.state.repository.add_events((older, middle, newer))

    with TestClient(app) as client:
        first_page = client.get(
            "/events/search",
            params={"limit": 1, "offset": 0, "newest_first": "false"},
        )
        document_filter = client.get(
            "/events/search",
            params={"event_type": "DocumentObserved", "collector": "documents"},
        )
        source_filter = client.get(
            "/events/search",
            params={"source_contains": "example.com", "min_confidence": 0.9},
        )
        time_filter = client.get(
            "/events/search",
            params={
                "occurred_after": "2026-01-15T00:00:00Z",
                "occurred_before": "2026-02-15T00:00:00Z",
            },
        )
        naive_time = client.get(
            "/events/search",
            params={"occurred_after": "2026-01-01T00:00:00"},
        )

    assert first_page.status_code == 200
    first_payload = first_page.json()
    assert first_payload["total"] == 3
    assert first_payload["has_more"] is True
    assert [item["id"] for item in first_payload["items"]] == [older.id]

    assert document_filter.status_code == 200
    document_payload = document_filter.json()
    assert document_payload["total"] == 1
    assert document_payload["has_more"] is False
    assert document_payload["items"][0]["id"] == middle.id

    assert source_filter.status_code == 200
    assert [item["id"] for item in source_filter.json()["items"]] == [newer.id]

    assert time_filter.status_code == 200
    assert [item["id"] for item in time_filter.json()["items"]] == [middle.id]

    assert naive_time.status_code == 422


def test_api_browses_normalized_graph_indexes(tmp_path) -> None:
    app = create_app(Settings(database_path=tmp_path / "api.sqlite3"))
    project = EntityRef(
        kind=EntityType.PROJECT,
        key="project:/tmp/api/app",
        label="app",
    )
    technology = EntityRef(
        kind=EntityType.TECHNOLOGY,
        key="technology:python",
        label="Python",
    )
    event = LifeEvent.create(
        event_type=EventType.TECHNOLOGY_OBSERVED,
        occurred_at=datetime(2026, 4, 1, tzinfo=UTC),
        title="Python observed in app",
        summary="Python evidence was observed in app.",
        source=Evidence(
            source_uri="file:///tmp/api/app/pyproject.toml",
            collector="development_sources",
            observed_at=datetime(2026, 4, 2, tzinfo=UTC),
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
    app.state.repository.add_events((event,))
    encoded_project_key = quote(project.key, safe="")

    with TestClient(app) as client:
        health = client.get("/graph/index/health")
        entities = client.get("/graph/entities", params={"kind": "Project"})
        entity_events = client.get(
            f"/graph/entities/{encoded_project_key}/events",
            params={"newest_first": "false"},
        )
        relationships = client.get(
            f"/graph/entities/{encoded_project_key}/relationships",
            params={"relationship_type": "has_technology"},
        )
        missing_entity_events = client.get("/graph/entities/not-present/events")
        invalid_kind = client.get("/graph/entities", params={"kind": "Unknown"})
        invalid_relationship = client.get(
            f"/graph/entities/{encoded_project_key}/relationships",
            params={"relationship_type": "not_a_relationship"},
        )

    assert health.status_code == 200
    assert health.json()["is_current"] is True
    assert health.json()["expected_event_entity_count"] == 2
    assert health.json()["expected_relationship_count"] == 1

    assert entities.status_code == 200
    entities_payload = entities.json()
    assert entities_payload["total"] == 1
    assert entities_payload["items"] == [project.to_dict()]
    assert entities_payload["index_health"]["is_current"] is True

    assert entity_events.status_code == 200
    entity_events_payload = entity_events.json()
    assert entity_events_payload["total"] == 1
    assert entity_events_payload["items"][0]["id"] == event.id

    assert relationships.status_code == 200
    relationships_payload = relationships.json()
    assert relationships_payload["total"] == 1
    assert relationships_payload["items"][0]["event_id"] == event.id
    assert relationships_payload["items"][0]["relationship"]["target"] == technology.to_dict()

    assert missing_entity_events.status_code == 404
    assert invalid_kind.status_code == 422
    assert invalid_relationship.status_code == 422


def test_api_returns_evidence_preserving_analytics_timeline(tmp_path) -> None:
    app = create_app(Settings(database_path=tmp_path / "api.sqlite3"))
    older = _chapter_source_event(datetime(2025, 1, 1, tzinfo=UTC), "alpha", "Python", 1)
    newer = _chapter_source_event(datetime(2026, 1, 1, tzinfo=UTC), "beta", "Rust", 2)
    inferred = LifeEvent.create(
        event_type=EventType.LIFE_CHAPTER_DETECTED,
        occurred_at=datetime(2026, 2, 1, tzinfo=UTC),
        title="Prior chapter",
        summary="Already inferred.",
        source=Evidence(
            source_uri="chroniclex://inference/chapters/prior",
            collector="chapter_detector",
            observed_at=datetime(2026, 2, 2, tzinfo=UTC),
        ),
    )
    app.state.repository.add_events((older, newer, inferred))

    with TestClient(app) as client:
        response = client.get(
            "/analytics/timeline",
            params={"max_source_events": 10, "top_limit": 2},
        )
        filtered = client.get(
            "/analytics/timeline",
            params={"occurred_after": "2026-01-01T00:00:00Z", "include_inferred": "true"},
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["analytics"] == "chroniclex_yearly_timeline"
    assert payload["stats"]["source_events_considered"] == 3
    assert payload["stats"]["source_events_used"] == 2
    assert payload["stats"]["inferred_events_excluded"] == 1
    assert [year["year"] for year in payload["years"]] == [2025, 2026]
    assert payload["years"][0]["source_event_ids"] == [older.id]
    assert payload["years"][0]["top_projects"][0]["key"] == "project:alpha"
    assert payload["totals"]["source_event_ids"] == [older.id, newer.id]
    assert filtered.status_code == 200
    assert filtered.json()["stats"]["source_events_used"] == 2


def test_api_cancels_queued_scan_job(tmp_path) -> None:
    app = create_app(Settings(database_path=tmp_path / "api.sqlite3"))
    manager = app.state.scan_jobs
    blocker_started = Event()
    release_blocker = Event()
    scan_root = tmp_path / "scan-root"
    scan_root.mkdir()

    def blocking_worker(_progress_sink, _cancellation_check) -> ScanJobResult:
        blocker_started.set()
        release_blocker.wait(timeout=5)
        return ScanJobResult(
            collectors=(),
            events_collected=0,
            warnings=(),
            stats={},
        )

    try:
        manager.submit(
            roots=(str(tmp_path),),
            max_depth=0,
            include_development_sources=False,
            worker=blocking_worker,
        )
        assert blocker_started.wait(timeout=2)

        with TestClient(app) as client:
            started = client.post(
                "/collect/filesystem/jobs",
                json={
                    "roots": [str(scan_root)],
                    "max_depth": 1,
                    "include_development_sources": False,
                },
            )
            assert started.status_code == 202
            queued_job = started.json()
            assert queued_job["status"] == "queued"

            cancelled = client.delete(f"/collect/filesystem/jobs/{queued_job['id']}")

            assert cancelled.status_code == 200
            assert cancelled.json()["status"] == "cancelled"
            assert cancelled.json()["stage"] == "cancelled"
    finally:
        release_blocker.set()
        manager.shutdown()


def _api_event(
    *,
    event_type: EventType,
    occurred_at: datetime,
    collector: str,
    source_uri: str,
    confidence: float,
) -> LifeEvent:
    return LifeEvent.create(
        event_type=event_type,
        occurred_at=occurred_at,
        title=f"{event_type.value}: {source_uri}",
        summary=f"{collector} observed {source_uri}.",
        source=Evidence(
            source_uri=source_uri,
            collector=collector,
            observed_at=datetime(2026, 6, 1, tzinfo=UTC),
        ),
        confidence=confidence,
    )


def _write_chromium_history(history_path: Path) -> None:
    visited_at = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)
    epoch = datetime(1601, 1, 1, tzinfo=UTC)
    chromium_timestamp = int((visited_at - epoch).total_seconds() * 1_000_000)
    history_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(history_path)
    try:
        connection.executescript(
            """
            CREATE TABLE urls (
              id INTEGER PRIMARY KEY,
              url LONGVARCHAR,
              title LONGVARCHAR,
              visit_count INTEGER DEFAULT 0,
              last_visit_time INTEGER
            );
            """
        )
        connection.execute(
            """
            INSERT INTO urls (id, url, title, visit_count, last_visit_time)
            VALUES (1, 'https://example.com', 'Example', 1, ?)
            """,
            (chromium_timestamp,),
        )
        connection.commit()
    finally:
        connection.close()


def _write_minimal_jpeg(path: Path) -> None:
    sof_payload = b"\x08" + (480).to_bytes(2, "big") + (640).to_bytes(2, "big") + b"\x03"
    path.write_bytes(
        b"\xff\xd8"
        + b"\xff\xc0"
        + (len(sof_payload) + 2).to_bytes(2, "big")
        + sof_payload
        + b"\xff\xda"
        + b"\xff\xd9"
    )


def _chapter_source_event(
    occurred_at: datetime,
    project_name: str,
    technology_name: str,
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
            source_uri=f"file:///api/{project_name}/{index}.toml",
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


def _project_dormancy_source_event(
    occurred_at: datetime,
    project_name: str,
    index: int,
) -> LifeEvent:
    project = EntityRef(
        kind=EntityType.PROJECT,
        key=f"project:{project_name}",
        label=project_name,
    )
    return LifeEvent.create(
        event_type=EventType.PROJECT_DETECTED,
        occurred_at=occurred_at,
        title=f"Project detected: {project_name} {index}",
        summary=f"Project evidence was found for {project_name}.",
        source=Evidence(
            source_uri=f"file:///api/{project_name}/{index}",
            collector="development_sources",
            observed_at=datetime(2026, 1, 1, tzinfo=UTC),
        ),
        entities=(project,),
        confidence=0.92,
    )
