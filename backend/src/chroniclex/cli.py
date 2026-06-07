"""Command-line access to local Chronicle X collectors."""

from __future__ import annotations

import argparse
import json
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import NoReturn

from sqlalchemy.orm import Session, sessionmaker

from chroniclex.collectors import (
    BrowserHistoryCollector,
    CollectionContext,
    CollectorPluginConfig,
    DevelopmentSourceCollector,
    DocumentCollector,
    DocumentRedactionPolicyName,
    FileSystemCollector,
    PhotoExifCollector,
    build_collector_registry,
    discover_browser_profiles,
    document_redaction_policy_from_config,
    supported_document_redaction_rules,
)
from chroniclex.core.time import ensure_utc
from chroniclex.domain.events import LifeEvent
from chroniclex.inference import (
    ChapterDetectionConfig,
    ChapterDetector,
    ProjectDormancyDetectionConfig,
    ProjectDormancyDetector,
)
from chroniclex.local_api_security import normalize_api_bind_host
from chroniclex.narrative import ReportGenerationConfig, ReportGenerator
from chroniclex.persistence import (
    EventQuery,
    EventRepository,
    create_schema,
    create_sqlite_engine,
    session_factory,
)
from chroniclex.search import SemanticSearchConfig, SemanticVectorIndex
from chroniclex.settings import Settings


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="chroniclex",
        description="Chronicle X local collector CLI",
    )
    subcommands = parser.add_subparsers(dest="command", required=True)

    serve_api = subcommands.add_parser(
        "serve-api",
        help="Run the local FastAPI server on a validated loopback interface",
    )
    serve_api.add_argument(
        "--host",
        default=None,
        help=(
            "Loopback bind host; defaults to CHRONICLEX_API_BIND_HOST or 127.0.0.1. "
            "Non-loopback values fail closed."
        ),
    )
    serve_api.add_argument("--port", type=int, default=8000)
    serve_api.add_argument(
        "--database",
        default=None,
        help="SQLite database path; defaults to CHRONICLEX_DB or .chroniclex/chroniclex.sqlite3",
    )

    collectors = subcommands.add_parser(
        "collectors",
        help=(
            "List built-in and installed collector plugins without loading untrusted code; "
            "trusted plugin execution is not an OS sandbox"
        ),
    )
    collectors.add_argument(
        "--trust",
        action="append",
        default=None,
        help="Trust a collector plugin by entry-point name or package:name for this command",
    )
    collectors.add_argument(
        "--disable",
        action="append",
        default=None,
        help="Disable a collector plugin by entry-point name or package:name for this command",
    )
    collectors.add_argument(
        "--entry-point-group",
        default=None,
        help="Collector plugin entry-point group; defaults to settings/env value",
    )
    collectors.add_argument(
        "--collector-sandbox-backend",
        default=None,
        help=(
            "Collector plugin sandbox backend; defaults to "
            "CHRONICLEX_COLLECTOR_PLUGIN_SANDBOX_BACKEND"
        ),
    )
    collectors.add_argument(
        "--require-os-sandbox",
        action="store_true",
        help=(
            "List trusted plugins as unloadable unless the selected backend is "
            "OS/container enforced"
        ),
    )

    scan_collector = subcommands.add_parser(
        "scan-collector",
        help=(
            "Run a built-in or explicitly trusted collector by manifest name; "
            "plugin subprocess isolation is not an OS sandbox"
        ),
    )
    scan_collector.add_argument("collector", help="Collector manifest/entry-point name")
    scan_collector.add_argument("--root", action="append", default=None, help="Root path to scan")
    scan_collector.add_argument("--max-depth", type=int, default=6)
    scan_collector.add_argument("--max-events-per-source", type=int, default=1000)
    scan_collector.add_argument("--include-hidden", action="store_true")
    scan_collector.add_argument("--follow-symlinks", action="store_true")
    scan_collector.add_argument("--content-preview-bytes", type=int, default=0)
    scan_collector.add_argument(
        "--redaction-policy",
        choices=[policy.value for policy in DocumentRedactionPolicyName],
        default=DocumentRedactionPolicyName.DEFAULT.value,
        help="Document preview redaction policy passed to trusted collectors.",
    )
    scan_collector.add_argument(
        "--redaction-rule",
        action="append",
        choices=supported_document_redaction_rules(),
        default=None,
        help="Built-in redaction rule for --redaction-policy=custom.",
    )
    scan_collector.add_argument(
        "--include-geolocation",
        action="store_true",
        help="Allow collectors to include precise location metadata when they support it",
    )
    scan_collector.add_argument(
        "--trust",
        action="append",
        default=None,
        help="Trust a collector plugin by entry-point name or package:name for this command",
    )
    scan_collector.add_argument(
        "--disable",
        action="append",
        default=None,
        help="Disable a collector plugin by entry-point name or package:name for this command",
    )
    scan_collector.add_argument(
        "--entry-point-group",
        default=None,
        help="Collector plugin entry-point group; defaults to settings/env value",
    )
    scan_collector.add_argument(
        "--collector-sandbox-backend",
        default=None,
        help=(
            "Collector plugin sandbox backend; defaults to "
            "CHRONICLEX_COLLECTOR_PLUGIN_SANDBOX_BACKEND"
        ),
    )
    scan_collector.add_argument(
        "--require-os-sandbox",
        action="store_true",
        help="Refuse trusted plugin execution unless the selected backend is OS/container enforced",
    )

    scan_files = subcommands.add_parser("scan-files", help="Scan file and directory metadata")
    scan_files.add_argument("--root", action="append", default=None, help="Root path to scan")
    scan_files.add_argument("--max-depth", type=int, default=4)
    scan_files.add_argument("--include-hidden", action="store_true")

    scan_dev = subcommands.add_parser("scan-dev", help="Scan repositories and technology manifests")
    scan_dev.add_argument("--root", action="append", default=None, help="Root path to scan")
    scan_dev.add_argument("--max-depth", type=int, default=6)
    scan_dev.add_argument("--include-hidden", action="store_true")

    scan_browser = subcommands.add_parser(
        "scan-browser",
        help="Scan browser history from explicit profile roots",
    )
    scan_browser.add_argument(
        "--root",
        action="append",
        default=None,
        help="Browser profile directory, profile parent, or history SQLite file",
    )
    scan_browser.add_argument(
        "--discover-standard-profiles",
        action="store_true",
        help="Use common local Chrome, Edge, Brave, and Firefox profile locations as roots",
    )
    scan_browser.add_argument("--max-events-per-profile", type=int, default=500)

    scan_documents = subcommands.add_parser(
        "scan-documents",
        help="Scan document metadata with optional bounded content previews",
    )
    scan_documents.add_argument("--root", action="append", default=None, help="Root path to scan")
    scan_documents.add_argument("--max-depth", type=int, default=6)
    scan_documents.add_argument("--include-hidden", action="store_true")
    scan_documents.add_argument("--follow-symlinks", action="store_true")
    scan_documents.add_argument("--content-preview-bytes", type=int, default=0)
    scan_documents.add_argument(
        "--redaction-policy",
        choices=[policy.value for policy in DocumentRedactionPolicyName],
        default=DocumentRedactionPolicyName.DEFAULT.value,
        help=(
            "Document preview redaction policy: default redacts common secrets and email; "
            "strict also redacts URL credentials, sensitive URL query values, and long "
            "opaque tokens; custom uses repeated --redaction-rule values."
        ),
    )
    scan_documents.add_argument(
        "--redaction-rule",
        action="append",
        choices=supported_document_redaction_rules(),
        default=None,
        help="Built-in redaction rule to include when --redaction-policy=custom.",
    )
    scan_documents.add_argument("--max-documents", type=int, default=1000)

    scan_photos = subcommands.add_parser(
        "scan-photos",
        help="Scan JPEG, PNG, TIFF, and HEIC/HEIF photo metadata with opt-in geolocation",
    )
    scan_photos.add_argument("--root", action="append", default=None, help="Root path to scan")
    scan_photos.add_argument("--max-depth", type=int, default=6)
    scan_photos.add_argument("--include-hidden", action="store_true")
    scan_photos.add_argument("--follow-symlinks", action="store_true")
    scan_photos.add_argument(
        "--include-geolocation",
        action="store_true",
        help="Include precise GPS coordinates when present in EXIF",
    )
    scan_photos.add_argument("--max-photos", type=int, default=1000)

    detect_chapters = subcommands.add_parser(
        "detect-chapters",
        help="Detect explainable life chapters from persisted events",
    )
    detect_chapters.add_argument(
        "--database",
        default=None,
        help="SQLite database path; defaults to CHRONICLEX_DB or .chroniclex/chroniclex.sqlite3",
    )
    detect_chapters.add_argument("--occurred-after", default=None)
    detect_chapters.add_argument("--occurred-before", default=None)
    detect_chapters.add_argument("--max-source-events", type=int, default=5000)
    detect_chapters.add_argument("--min-events-per-chapter", type=int, default=2)
    detect_chapters.add_argument("--max-gap-days", type=int, default=14)
    detect_chapters.add_argument("--topic-shift-threshold", type=float, default=0.72)
    detect_chapters.add_argument("--density-gap-multiplier", type=float, default=3.0)
    detect_chapters.add_argument("--min-density-gap-hours", type=int, default=24)
    detect_chapters.add_argument("--max-chapters", type=int, default=100)
    detect_chapters.add_argument(
        "--no-persist",
        action="store_true",
        help="Preview chapter events without writing them back to the database",
    )

    detect_project_dormancy = subcommands.add_parser(
        "detect-project-dormancy",
        help="Detect dormant or possibly abandoned projects from persisted events",
    )
    detect_project_dormancy.add_argument(
        "--database",
        default=None,
        help="SQLite database path; defaults to CHRONICLEX_DB or .chroniclex/chroniclex.sqlite3",
    )
    detect_project_dormancy.add_argument("--occurred-after", default=None)
    detect_project_dormancy.add_argument("--occurred-before", default=None)
    detect_project_dormancy.add_argument("--reference-at", default=None)
    detect_project_dormancy.add_argument("--max-source-events", type=int, default=5000)
    detect_project_dormancy.add_argument("--dormant-after-days", type=int, default=90)
    detect_project_dormancy.add_argument("--abandoned-after-days", type=int, default=365)
    detect_project_dormancy.add_argument("--min-project-events", type=int, default=1)
    detect_project_dormancy.add_argument("--min-source-confidence", type=float, default=0.0)
    detect_project_dormancy.add_argument("--max-projects", type=int, default=100)
    detect_project_dormancy.add_argument(
        "--no-persist",
        action="store_true",
        help="Preview project dormancy events without writing them back to the database",
    )

    semantic_search = subcommands.add_parser(
        "semantic-search",
        help="Search persisted events with local embeddings and preview safety gates",
    )
    semantic_search.add_argument("--query", required=True, help="Search text")
    semantic_search.add_argument(
        "--database",
        default=None,
        help="SQLite database path; defaults to CHRONICLEX_DB or .chroniclex/chroniclex.sqlite3",
    )
    semantic_search.add_argument("--occurred-after", default=None)
    semantic_search.add_argument("--occurred-before", default=None)
    semantic_search.add_argument("--max-source-events", type=int, default=5000)
    semantic_search.add_argument("--limit", type=int, default=10)
    semantic_search.add_argument("--min-score", type=float, default=0.05)
    semantic_search.add_argument("--include-inferred", action="store_true")
    semantic_search.add_argument(
        "--exclude-document-previews",
        action="store_true",
        help="Index document titles/metadata only, even when previews pass safety gates",
    )

    semantic_index_health = subcommands.add_parser(
        "semantic-index-health",
        help="Show persisted semantic vector index health for canonical events",
    )
    semantic_index_health.add_argument(
        "--database",
        default=None,
        help="SQLite database path; defaults to CHRONICLEX_DB or .chroniclex/chroniclex.sqlite3",
    )
    semantic_index_health.add_argument("--occurred-after", default=None)
    semantic_index_health.add_argument("--occurred-before", default=None)
    semantic_index_health.add_argument("--max-source-events", type=int, default=5000)
    semantic_index_health.add_argument("--include-inferred", action="store_true")
    semantic_index_health.add_argument(
        "--exclude-document-previews",
        action="store_true",
        help="Index document titles/metadata only, even when previews pass safety gates",
    )

    semantic_index_rebuild = subcommands.add_parser(
        "semantic-index-rebuild",
        help="Rebuild persisted semantic vector rows from canonical events",
    )
    semantic_index_rebuild.add_argument(
        "--database",
        default=None,
        help="SQLite database path; defaults to CHRONICLEX_DB or .chroniclex/chroniclex.sqlite3",
    )
    semantic_index_rebuild.add_argument("--occurred-after", default=None)
    semantic_index_rebuild.add_argument("--occurred-before", default=None)
    semantic_index_rebuild.add_argument("--max-source-events", type=int, default=100000)
    semantic_index_rebuild.add_argument("--include-inferred", action="store_true")
    semantic_index_rebuild.add_argument(
        "--exclude-document-previews",
        action="store_true",
        help="Index document titles/metadata only, even when previews pass safety gates",
    )

    generate_report = subcommands.add_parser(
        "generate-report",
        help="Generate a deterministic cited report from persisted events",
    )
    generate_report.add_argument(
        "--database",
        default=None,
        help="SQLite database path; defaults to CHRONICLEX_DB or .chroniclex/chroniclex.sqlite3",
    )
    generate_report.add_argument("--title", default=None)
    generate_report.add_argument("--occurred-after", default=None)
    generate_report.add_argument("--occurred-before", default=None)
    generate_report.add_argument("--max-source-events", type=int, default=5000)
    generate_report.add_argument("--max-citations", type=int, default=40)
    generate_report.add_argument("--max-timeline-events", type=int, default=8)
    generate_report.add_argument("--include-inferred", action="store_true")
    generate_report.add_argument(
        "--include-document-preview-snippets",
        action="store_true",
        help="Quote only document previews that pass redaction/provenance gates",
    )
    generate_report.add_argument("--preview-excerpt-chars", type=int, default=240)
    generate_report.add_argument(
        "--persist",
        action="store_true",
        help="Persist the generated NarrativeGenerated event",
    )

    args = parser.parse_args()
    if args.command == "serve-api":
        _serve_api(args)
        return
    if args.command == "collectors":
        _print_json(_collector_catalog_payload(args))
        return
    if args.command == "scan-collector":
        _print_json(_scan_collector_payload(args))
        return
    if args.command == "detect-chapters":
        _print_json(_detect_chapters_payload(args))
        return
    if args.command == "detect-project-dormancy":
        _print_json(_detect_project_dormancy_payload(args))
        return
    if args.command == "semantic-search":
        _print_json(_semantic_search_payload(args))
        return
    if args.command == "semantic-index-health":
        _print_json(_semantic_index_health_payload(args))
        return
    if args.command == "semantic-index-rebuild":
        _print_json(_semantic_index_rebuild_payload(args))
        return
    if args.command == "generate-report":
        _print_json(_generate_report_payload(args))
        return

    if args.command == "scan-files":
        roots = tuple(Path(root) for root in (args.root or ["."]))
        result = FileSystemCollector().collect(
            CollectionContext(
                roots=roots,
                max_depth=args.max_depth,
                include_hidden=args.include_hidden,
            )
        )
    elif args.command == "scan-dev":
        roots = tuple(Path(root) for root in (args.root or ["."]))
        result = DevelopmentSourceCollector().collect(
            CollectionContext(
                roots=roots,
                max_depth=args.max_depth,
                include_hidden=args.include_hidden,
            )
        )
    elif args.command == "scan-browser":
        roots = _browser_roots(args.root, args.discover_standard_profiles)
        result = BrowserHistoryCollector().collect(
            CollectionContext(
                roots=roots,
                max_events_per_source=args.max_events_per_profile,
            )
        )
    elif args.command == "scan-documents":
        roots = tuple(Path(root) for root in (args.root or ["."]))
        redaction_rules = tuple(args.redaction_rule or ())
        try:
            document_redaction_policy_from_config(args.redaction_policy, redaction_rules)
        except ValueError as exc:
            raise SystemExit(f"scan-documents: {exc}") from exc
        result = DocumentCollector().collect(
            CollectionContext(
                roots=roots,
                max_depth=args.max_depth,
                max_events_per_source=args.max_documents,
                include_hidden=args.include_hidden,
                follow_symlinks=args.follow_symlinks,
                content_preview_bytes=args.content_preview_bytes,
                document_redaction_policy=args.redaction_policy,
                document_redaction_rules=redaction_rules,
            )
        )
    elif args.command == "scan-photos":
        roots = tuple(Path(root) for root in (args.root or ["."]))
        result = PhotoExifCollector().collect(
            CollectionContext(
                roots=roots,
                max_depth=args.max_depth,
                max_events_per_source=args.max_photos,
                include_hidden=args.include_hidden,
                follow_symlinks=args.follow_symlinks,
                include_precise_locations=args.include_geolocation,
            )
        )
    else:
        _unreachable(args.command)

    _print_json(
        {
            "collector": result.collector_name,
            "events": [event.to_dict() for event in result.events],
            "warnings": list(result.warnings),
            "stats": result.stats,
        }
    )


def _serve_api(args: argparse.Namespace) -> None:
    try:
        settings = Settings.from_environment()
        if args.database is not None:
            settings = replace(settings, database_path=Path(args.database))
        if args.host is not None:
            settings = replace(settings, api_bind_host=normalize_api_bind_host(args.host))
    except ValueError as exc:
        raise SystemExit(f"serve-api: {exc}") from exc

    import uvicorn

    from chroniclex.api.main import create_app

    uvicorn.run(
        create_app(settings),
        host=settings.api_bind_host,
        port=args.port,
    )


def _browser_roots(
    root_args: list[str] | None,
    discover_standard_profiles: bool,
) -> tuple[Path, ...]:
    roots = tuple(Path(root) for root in (root_args or ()))
    if roots and discover_standard_profiles:
        raise SystemExit("--root and --discover-standard-profiles are mutually exclusive")
    if roots:
        return roots
    if discover_standard_profiles:
        return tuple(profile.history_path for profile in discover_browser_profiles())
    raise SystemExit("scan-browser requires --root or --discover-standard-profiles")


def _collector_catalog_payload(args: argparse.Namespace) -> dict[str, object]:
    registry_build = build_collector_registry(_collector_plugin_config_from_args(args))
    catalog = [entry.to_dict() for entry in registry_build.catalog]
    return {
        "collectors": catalog,
        "stats": {
            "total": len(catalog),
            "loaded": sum(1 for entry in registry_build.catalog if entry.loaded),
            "plugins": sum(1 for entry in registry_build.catalog if entry.origin == "plugin"),
            "trusted_plugins": sum(
                1
                for entry in registry_build.catalog
                if entry.origin == "plugin" and entry.trusted
            ),
            "disabled_plugins": sum(1 for entry in registry_build.catalog if not entry.enabled),
        },
    }


def _scan_collector_payload(args: argparse.Namespace) -> dict[str, object]:
    if args.max_events_per_source < 1:
        raise SystemExit("scan-collector: --max-events-per-source must be positive")
    redaction_rules = tuple(args.redaction_rule or ())
    try:
        document_redaction_policy_from_config(args.redaction_policy, redaction_rules)
    except ValueError as exc:
        raise SystemExit(f"scan-collector: {exc}") from exc

    registry_build = build_collector_registry(_collector_plugin_config_from_args(args))
    try:
        collector = registry_build.registry.get(args.collector)
    except KeyError as exc:
        raise SystemExit(
            "scan-collector: collector is not registered; installed plugins must be "
            "explicitly trusted and not disabled before they can run"
        ) from exc
    if not collector.manifest.supports_current_platform():
        raise SystemExit("scan-collector: collector does not support the current platform")

    result = collector.collect(
        CollectionContext(
            roots=tuple(Path(root) for root in (args.root or ["."])),
            max_depth=args.max_depth,
            max_events_per_source=args.max_events_per_source,
            include_hidden=args.include_hidden,
            follow_symlinks=args.follow_symlinks,
            content_preview_bytes=args.content_preview_bytes,
            document_redaction_policy=args.redaction_policy,
            document_redaction_rules=redaction_rules,
            include_precise_locations=args.include_geolocation,
        )
    )
    return {
        "collector": result.collector_name,
        "events": [event.to_dict() for event in result.events],
        "warnings": list(result.warnings),
        "stats": result.stats,
    }


def _collector_plugin_config_from_args(args: argparse.Namespace) -> CollectorPluginConfig:
    settings = Settings.from_environment()
    return CollectorPluginConfig(
        entry_point_group=args.entry_point_group or settings.collector_plugin_entry_point_group,
        trusted_plugins=tuple(settings.trusted_collector_plugins) + tuple(args.trust or ()),
        disabled_plugins=tuple(settings.disabled_collector_plugins) + tuple(args.disable or ()),
        provenance_signing_key=settings.collector_plugin_provenance_key,
        isolated_timeout_seconds=settings.collector_plugin_timeout_seconds,
        sandbox_backend_name=(
            args.collector_sandbox_backend or settings.collector_plugin_sandbox_backend
        ),
        require_os_sandbox=(
            settings.collector_plugin_require_os_sandbox or args.require_os_sandbox
        ),
    )


def _detect_chapters_payload(args: argparse.Namespace) -> dict[str, object]:
    if args.max_source_events < 1:
        raise SystemExit("detect-chapters: --max-source-events must be positive")
    try:
        config = ChapterDetectionConfig(
            min_events_per_chapter=args.min_events_per_chapter,
            max_gap=timedelta(days=args.max_gap_days),
            topic_shift_threshold=args.topic_shift_threshold,
            density_gap_multiplier=args.density_gap_multiplier,
            min_density_gap=timedelta(hours=args.min_density_gap_hours),
            max_chapters=args.max_chapters,
        )
    except ValueError as exc:
        raise SystemExit(f"detect-chapters: {exc}") from exc

    database_path = (
        Path(args.database)
        if args.database
        else Settings.from_environment().database_path
    )
    engine = create_sqlite_engine(database_path)
    create_schema(engine)
    repository = EventRepository(session_factory(engine))
    source_query = EventQuery(
        limit=args.max_source_events,
        descending=False,
        occurred_after=_parse_cli_datetime(
            args.occurred_after,
            "--occurred-after",
            "detect-chapters",
        ),
        occurred_before=_parse_cli_datetime(
            args.occurred_before,
            "--occurred-before",
            "detect-chapters",
        ),
    )
    result = ChapterDetector(config).detect(repository.query_events(source_query))
    persist = not args.no_persist
    if persist and result.chapters:
        repository.add_events(result.chapters)
    return {
        "detector": "chapter_detector",
        "chapters_detected": len(result.chapters),
        "events_persisted": len(result.chapters) if persist else 0,
        "chapters": [chapter.to_dict() for chapter in result.chapters],
        "warnings": list(result.warnings),
        "stats": dict(result.stats),
    }


def _detect_project_dormancy_payload(args: argparse.Namespace) -> dict[str, object]:
    if args.max_source_events < 1:
        raise SystemExit("detect-project-dormancy: --max-source-events must be positive")
    try:
        config = ProjectDormancyDetectionConfig(
            dormant_after=timedelta(days=args.dormant_after_days),
            abandoned_after=timedelta(days=args.abandoned_after_days),
            min_project_events=args.min_project_events,
            min_source_confidence=args.min_source_confidence,
            max_projects=args.max_projects,
        )
    except ValueError as exc:
        raise SystemExit(f"detect-project-dormancy: {exc}") from exc

    database_path = (
        Path(args.database)
        if args.database
        else Settings.from_environment().database_path
    )
    engine = create_sqlite_engine(database_path)
    create_schema(engine)
    repository = EventRepository(session_factory(engine))
    source_query = EventQuery(
        limit=args.max_source_events,
        descending=False,
        occurred_after=_parse_cli_datetime(
            args.occurred_after,
            "--occurred-after",
            "detect-project-dormancy",
        ),
        occurred_before=_parse_cli_datetime(
            args.occurred_before,
            "--occurred-before",
            "detect-project-dormancy",
        ),
    )
    result = ProjectDormancyDetector(config).detect(
        repository.query_events(source_query),
        reference_at=_parse_cli_datetime(
            args.reference_at,
            "--reference-at",
            "detect-project-dormancy",
        ),
    )
    persist = not args.no_persist
    if persist and result.projects:
        repository.add_events(result.projects)
    return {
        "detector": "project_dormancy_detector",
        "projects_detected": len(result.projects),
        "events_persisted": len(result.projects) if persist else 0,
        "projects": [project.to_dict() for project in result.projects],
        "warnings": list(result.warnings),
        "stats": dict(result.stats),
    }


def _semantic_search_payload(args: argparse.Namespace) -> dict[str, object]:
    if args.max_source_events < 1:
        raise SystemExit("semantic-search: --max-source-events must be positive")
    try:
        config = SemanticSearchConfig(
            limit=args.limit,
            min_score=args.min_score,
            include_inferred=args.include_inferred,
            include_document_previews=not args.exclude_document_previews,
        )
    except ValueError as exc:
        raise SystemExit(f"semantic-search: {exc}") from exc

    database_path = (
        Path(args.database)
        if args.database
        else Settings.from_environment().database_path
    )
    engine = create_sqlite_engine(database_path)
    create_schema(engine)
    repository = EventRepository(session_factory(engine))
    source_query = EventQuery(
        limit=args.max_source_events,
        descending=False,
        occurred_after=_parse_cli_datetime(
            args.occurred_after,
            "--occurred-after",
            "semantic-search",
        ),
        occurred_before=_parse_cli_datetime(
            args.occurred_before,
            "--occurred-before",
            "semantic-search",
        ),
    )
    try:
        result = SemanticVectorIndex(session_factory(engine), config).search(
            args.query,
            repository.query_events(source_query),
        )
    except ValueError as exc:
        raise SystemExit(f"semantic-search: {exc}") from exc
    return result.to_dict()


def _semantic_index_health_payload(args: argparse.Namespace) -> dict[str, object]:
    repository, sessions = _semantic_index_repository(args, "semantic-index-health")
    health = SemanticVectorIndex(
        sessions,
        _semantic_index_config(args, "semantic-index-health"),
    ).health(_semantic_index_events(repository, args, "semantic-index-health"))
    return health.to_dict()


def _semantic_index_rebuild_payload(args: argparse.Namespace) -> dict[str, object]:
    repository, sessions = _semantic_index_repository(args, "semantic-index-rebuild")
    health = SemanticVectorIndex(
        sessions,
        _semantic_index_config(args, "semantic-index-rebuild"),
    ).rebuild(_semantic_index_events(repository, args, "semantic-index-rebuild"))
    return health.to_dict()


def _semantic_index_repository(
    args: argparse.Namespace,
    command: str,
) -> tuple[EventRepository, sessionmaker[Session]]:
    if args.max_source_events < 1:
        raise SystemExit(f"{command}: --max-source-events must be positive")
    database_path = (
        Path(args.database)
        if args.database
        else Settings.from_environment().database_path
    )
    engine = create_sqlite_engine(database_path)
    create_schema(engine)
    sessions = session_factory(engine)
    return EventRepository(sessions), sessions


def _semantic_index_config(
    args: argparse.Namespace,
    command: str,
) -> SemanticSearchConfig:
    try:
        return SemanticSearchConfig(
            include_inferred=args.include_inferred,
            include_document_previews=not args.exclude_document_previews,
        )
    except ValueError as exc:
        raise SystemExit(f"{command}: {exc}") from exc


def _semantic_index_events(
    repository: EventRepository,
    args: argparse.Namespace,
    command: str,
) -> tuple[LifeEvent, ...]:
    return repository.query_events(
        EventQuery(
            limit=args.max_source_events,
            descending=False,
            occurred_after=_parse_cli_datetime(
                args.occurred_after,
                "--occurred-after",
                command,
            ),
            occurred_before=_parse_cli_datetime(
                args.occurred_before,
                "--occurred-before",
                command,
            ),
        )
    )


def _generate_report_payload(args: argparse.Namespace) -> dict[str, object]:
    if args.max_source_events < 1:
        raise SystemExit("generate-report: --max-source-events must be positive")
    try:
        config = ReportGenerationConfig(
            max_citations=args.max_citations,
            max_timeline_events=args.max_timeline_events,
            include_inferred=args.include_inferred,
            include_document_preview_snippets=args.include_document_preview_snippets,
            preview_excerpt_chars=args.preview_excerpt_chars,
        )
    except ValueError as exc:
        raise SystemExit(f"generate-report: {exc}") from exc

    database_path = (
        Path(args.database)
        if args.database
        else Settings.from_environment().database_path
    )
    engine = create_sqlite_engine(database_path)
    create_schema(engine)
    repository = EventRepository(session_factory(engine))
    source_query = EventQuery(
        limit=args.max_source_events,
        descending=False,
        occurred_after=_parse_cli_datetime(
            args.occurred_after,
            "--occurred-after",
            "generate-report",
        ),
        occurred_before=_parse_cli_datetime(
            args.occurred_before,
            "--occurred-before",
            "generate-report",
        ),
    )
    result = ReportGenerator(config).generate(
        repository.query_events(source_query),
        title=args.title,
    )
    if args.persist:
        repository.add_events((result.narrative_event,))
    payload = result.to_dict()
    payload["events_persisted"] = 1 if args.persist else 0
    return payload


def _parse_cli_datetime(
    value: str | None,
    label: str,
    command: str,
) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return ensure_utc(parsed)
    except ValueError as exc:
        raise SystemExit(f"{command}: {label} must be timezone-aware ISO-8601") from exc


def _print_json(payload: object) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _unreachable(command: str) -> NoReturn:
    raise RuntimeError(f"unsupported command: {command}")


if __name__ == "__main__":
    main()
