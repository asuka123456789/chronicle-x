"""FastAPI surface for local Chronicle X clients."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Self

from fastapi import FastAPI, HTTPException, Query, status
from pydantic import BaseModel, Field, model_validator

from chroniclex.analytics import TimelineAnalyticsConfig, TimelineAnalyticsService
from chroniclex.api.jobs import ScanJobManager, ScanJobResult, ScanJobSnapshot
from chroniclex.collectors import (
    BrowserProfile,
    DocumentRedactionPolicyName,
    DocumentRedactionRule,
    build_collector_registry,
    discover_browser_profiles,
)
from chroniclex.collectors.base import (
    CancellationCheck,
    CollectionContext,
    ProgressSink,
)
from chroniclex.core.time import ensure_utc, utc_from_timestamp
from chroniclex.domain.events import EntityType, RelationshipType
from chroniclex.domain.graph import EventGraph
from chroniclex.inference import (
    ChapterDetectionConfig,
    ChapterDetector,
    ProjectDormancyDetectionConfig,
    ProjectDormancyDetector,
)
from chroniclex.ingestion import IngestionService
from chroniclex.local_api_security import configure_local_api_security
from chroniclex.narrative import ReportGenerationConfig, ReportGenerator
from chroniclex.persistence import (
    EventQuery,
    EventRepository,
    GraphIndexHealth,
    create_schema,
    create_sqlite_engine,
    session_factory,
)
from chroniclex.search import (
    SemanticSearchConfig,
    SemanticVectorIndex,
    SemanticVectorIndexHealth,
)
from chroniclex.settings import Settings


class ScanRequest(BaseModel):
    """Explicit local scan request."""

    roots: list[str] = Field(..., min_length=1)
    max_depth: int = Field(default=6, ge=0, le=32)
    include_hidden: bool = False
    follow_symlinks: bool = False
    include_development_sources: bool = True


class BrowserHistoryRequest(BaseModel):
    """Explicit browser history collection request."""

    roots: list[str] = Field(..., min_length=1)
    max_events_per_profile: int = Field(default=500, ge=1, le=5000)


class DocumentCollectionRequest(BaseModel):
    """Explicit document metadata/content-preview collection request."""

    roots: list[str] = Field(..., min_length=1)
    max_depth: int = Field(default=6, ge=0, le=32)
    include_hidden: bool = False
    follow_symlinks: bool = False
    content_preview_bytes: int = Field(default=0, ge=0, le=8192)
    max_documents: int = Field(default=1000, ge=1, le=10000)
    redaction_policy: DocumentRedactionPolicyName = DocumentRedactionPolicyName.DEFAULT
    redaction_rules: list[DocumentRedactionRule] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_redaction_policy(self) -> Self:
        if self.redaction_policy == DocumentRedactionPolicyName.CUSTOM:
            if not self.redaction_rules:
                raise ValueError(
                    "redaction_policy=custom requires at least one built-in redaction rule"
                )
            return self
        if self.redaction_rules:
            raise ValueError("redaction_rules can only be used with redaction_policy=custom")
        return self


class PhotoExifRequest(BaseModel):
    """Explicit photo metadata collection request with opt-in precise geolocation."""

    roots: list[str] = Field(..., min_length=1)
    max_depth: int = Field(default=6, ge=0, le=32)
    include_hidden: bool = False
    follow_symlinks: bool = False
    include_geolocation: bool = False
    max_photos: int = Field(default=1000, ge=1, le=10000)


class GenericCollectorRequest(BaseModel):
    """Generic collection request for trusted plugin collectors."""

    roots: list[str] = Field(..., min_length=1)
    max_depth: int = Field(default=6, ge=0, le=32)
    max_events_per_source: int = Field(default=1000, ge=1, le=10000)
    include_hidden: bool = False
    follow_symlinks: bool = False
    content_preview_bytes: int = Field(default=0, ge=0, le=8192)
    redaction_policy: DocumentRedactionPolicyName = DocumentRedactionPolicyName.DEFAULT
    redaction_rules: list[DocumentRedactionRule] = Field(default_factory=list)
    include_precise_locations: bool = False

    @model_validator(mode="after")
    def validate_redaction_policy(self) -> Self:
        if self.redaction_policy == DocumentRedactionPolicyName.CUSTOM:
            if not self.redaction_rules:
                raise ValueError(
                    "redaction_policy=custom requires at least one built-in redaction rule"
                )
            return self
        if self.redaction_rules:
            raise ValueError("redaction_rules can only be used with redaction_policy=custom")
        return self


class CollectionResponse(BaseModel):
    """API response for collector runs."""

    collectors: list[str]
    events_collected: int
    warnings: list[str]
    stats: dict[str, Any]


class BrowserProfileResponse(BaseModel):
    """Safe browser profile discovery preview."""

    browser: str
    profile_name: str
    profile_path: str
    history_path: str
    history_kind: str
    root_for_collection: str
    history_size_bytes: int | None
    history_modified_at: str | None


class ScanJobResponse(BaseModel):
    """API response for asynchronous filesystem scan progress."""

    id: str
    status: str
    roots: list[str]
    max_depth: int
    include_development_sources: bool
    started_at: str
    updated_at: str
    finished_at: str | None
    current_collector: str | None
    stage: str
    current_path: str | None
    visited_paths: int
    events_collected: int
    collectors: list[str]
    warnings: list[str]
    stats: dict[str, Any]
    error: str | None


class EventPageResponse(BaseModel):
    """Bounded event browsing response with total count metadata."""

    items: list[dict[str, Any]]
    limit: int
    offset: int
    total: int
    has_more: bool


class GraphIndexHealthResponse(BaseModel):
    """Diagnostics for normalized graph indexes derived from canonical events."""

    event_count: int
    indexed_event_count: int
    entity_count: int
    event_entity_count: int
    relationship_count: int
    expected_event_entity_count: int
    expected_relationship_count: int
    is_current: bool


class GraphEntityPageResponse(BaseModel):
    """Bounded normalized entity index browsing response."""

    items: list[dict[str, str]]
    limit: int
    offset: int
    total: int
    has_more: bool
    index_health: GraphIndexHealthResponse


class GraphRelationshipPageResponse(BaseModel):
    """Bounded normalized relationship index browsing response."""

    items: list[dict[str, Any]]
    limit: int
    offset: int
    total: int
    has_more: bool
    index_health: GraphIndexHealthResponse


class ChapterDetectionRequest(BaseModel):
    """Deterministic chapter detection over already persisted local events."""

    occurred_after: datetime | None = None
    occurred_before: datetime | None = None
    max_source_events: int = Field(default=5000, ge=1, le=100000)
    min_events_per_chapter: int = Field(default=2, ge=1, le=1000)
    max_gap_days: int = Field(default=14, ge=1, le=3650)
    topic_shift_threshold: float = Field(default=0.72, ge=0.0, le=1.0)
    density_gap_multiplier: float = Field(default=3.0, ge=1.0, le=100.0)
    min_density_gap_hours: int = Field(default=24, ge=1, le=24 * 365)
    max_chapters: int = Field(default=100, ge=1, le=10000)
    persist: bool = True


class ChapterDetectionResponse(BaseModel):
    """Detected chapter events and diagnostics."""

    chapters_detected: int
    events_persisted: int
    warnings: list[str]
    stats: dict[str, Any]
    chapters: list[dict[str, Any]]


class ProjectDormancyDetectionRequest(BaseModel):
    """Deterministic project dormancy detection over already persisted local events."""

    occurred_after: datetime | None = None
    occurred_before: datetime | None = None
    reference_at: datetime | None = None
    max_source_events: int = Field(default=5000, ge=1, le=100000)
    dormant_after_days: int = Field(default=90, ge=1, le=36500)
    abandoned_after_days: int = Field(default=365, ge=1, le=36500)
    min_project_events: int = Field(default=1, ge=1, le=10000)
    min_source_confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    max_projects: int = Field(default=100, ge=1, le=10000)
    persist: bool = True

    @model_validator(mode="after")
    def validate_thresholds(self) -> Self:
        if self.abandoned_after_days < self.dormant_after_days:
            raise ValueError(
                "abandoned_after_days must be greater than or equal to dormant_after_days"
            )
        return self


class ProjectDormancyDetectionResponse(BaseModel):
    """Detected project dormancy events and diagnostics."""

    projects_detected: int
    events_persisted: int
    warnings: list[str]
    stats: dict[str, Any]
    projects: list[dict[str, Any]]


class AnalyticsTimelineResponse(BaseModel):
    """Evidence-preserving yearly analytics timeline."""

    analytics: str
    analytics_version: str
    generated_at: str
    years: list[dict[str, Any]]
    totals: dict[str, Any]
    warnings: list[str]
    stats: dict[str, Any]


class SemanticSearchResponse(BaseModel):
    """Evidence-preserving semantic search response."""

    search: str
    search_version: str
    generated_at: str
    query: str
    embedding_provider: dict[str, Any]
    results: list[dict[str, Any]]
    warnings: list[str]
    stats: dict[str, Any]


class SemanticVectorIndexHealthResponse(BaseModel):
    """Diagnostics for persisted semantic vector indexes derived from canonical events."""

    index_key: str
    config_fingerprint: str
    search_name: str
    search_version: str
    provider: dict[str, Any]
    source_event_count: int
    indexable_event_count: int
    indexed_event_count: int
    missing_event_count: int
    stale_event_count: int
    orphaned_event_count: int
    document_previews_embedded: int
    document_previews_rejected: int
    document_preview_rejection_reasons: dict[str, int]
    is_current: bool


class ReportGenerationRequest(BaseModel):
    """Deterministic report generation over already persisted local events."""

    title: str | None = Field(default=None, min_length=1, max_length=200)
    occurred_after: datetime | None = None
    occurred_before: datetime | None = None
    max_source_events: int = Field(default=5000, ge=1, le=100000)
    max_citations: int = Field(default=40, ge=1, le=500)
    max_timeline_events: int = Field(default=8, ge=1, le=100)
    include_inferred: bool = False
    include_document_preview_snippets: bool = False
    preview_excerpt_chars: int = Field(default=240, ge=32, le=1000)
    persist: bool = False


class ReportGenerationResponse(BaseModel):
    """Generated report, optional persisted narrative event, and diagnostics."""

    report_generator: str
    report_generator_version: str
    generated_at: str
    events_persisted: int
    report: dict[str, Any]
    narrative_event: dict[str, Any]
    warnings: list[str]
    stats: dict[str, Any]


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved_settings = settings or Settings.from_environment()
    engine = create_sqlite_engine(resolved_settings.database_path)
    create_schema(engine)
    sessions = session_factory(engine)
    repository = EventRepository(sessions)
    repository.ensure_graph_indexes()
    graph = EventGraph()
    graph.add_events(repository.all_events())

    registry_build = build_collector_registry(resolved_settings.collector_plugin_config())
    registry = registry_build.registry
    ingestion = IngestionService(registry=registry, graph=graph, repository=repository)
    scan_jobs = ScanJobManager()

    @asynccontextmanager
    async def lifespan(_api: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            scan_jobs.shutdown()

    api = FastAPI(
        title=resolved_settings.api_title,
        version=resolved_settings.api_version,
        description="Local-first API for digital life reconstruction.",
        lifespan=lifespan,
    )
    configure_local_api_security(
        api,
        allowed_hosts=resolved_settings.api_allowed_hosts,
        allowed_origins=resolved_settings.api_allowed_origins,
    )
    api.state.settings = resolved_settings
    api.state.repository = repository
    api.state.sessions = sessions
    api.state.graph = graph
    api.state.ingestion = ingestion
    api.state.collector_catalog = registry_build.catalog
    api.state.scan_jobs = scan_jobs

    @api.get("/health")
    def health() -> dict[str, int | str]:
        return {
            "status": "ok",
            "service": "chroniclex-api",
            "persisted_events": repository.count(),
        }

    @api.get("/collectors")
    def collectors() -> list[dict[str, Any]]:
        return [entry.to_dict() for entry in registry_build.catalog]

    @api.post("/collectors/{collector_name}/collect", response_model=CollectionResponse)
    def collect_trusted_collector(
        collector_name: str,
        request: GenericCollectorRequest,
    ) -> CollectionResponse:
        try:
            collector = registry.get(collector_name)
        except KeyError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=(
                    "collector is not registered; installed plugins must be explicitly "
                    "trusted and not disabled before they can run"
                ),
            ) from exc
        if not collector.manifest.supports_current_platform():
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="collector does not support the current platform",
            )
        context = CollectionContext(
            roots=_request_roots(request),
            max_depth=request.max_depth,
            max_events_per_source=request.max_events_per_source,
            include_hidden=request.include_hidden,
            follow_symlinks=request.follow_symlinks,
            content_preview_bytes=request.content_preview_bytes,
            document_redaction_policy=request.redaction_policy.value,
            document_redaction_rules=tuple(rule.value for rule in request.redaction_rules),
            include_precise_locations=request.include_precise_locations,
        )
        result = ingestion.collect(collector_name, context)
        return CollectionResponse(
            collectors=[result.collector_name],
            events_collected=result.event_count,
            warnings=list(result.warnings),
            stats={result.collector_name: result.stats},
        )

    @api.post("/collect/filesystem", response_model=CollectionResponse)
    def collect_filesystem(request: ScanRequest) -> CollectionResponse:
        return _run_filesystem_collection(
            ingestion=ingestion,
            request=request,
            progress_sink=None,
        )

    @api.post("/collect/browser-history", response_model=CollectionResponse)
    def collect_browser_history(request: BrowserHistoryRequest) -> CollectionResponse:
        context = CollectionContext(
            roots=_request_roots(request),
            max_events_per_source=request.max_events_per_profile,
        )
        result = ingestion.collect("browser_history", context)
        return CollectionResponse(
            collectors=[result.collector_name],
            events_collected=result.event_count,
            warnings=list(result.warnings),
            stats={result.collector_name: result.stats},
        )

    @api.get(
        "/collect/browser-history/profiles",
        response_model=list[BrowserProfileResponse],
    )
    def browser_history_profiles(
        home: Annotated[str | None, Query(max_length=4096)] = None,
        platform_label: Annotated[
            str | None,
            Query(pattern="^(windows|macos|linux)$"),
        ] = None,
    ) -> list[BrowserProfileResponse]:
        home_path = Path(home).expanduser() if home else None
        return [
            _browser_profile_response(profile)
            for profile in discover_browser_profiles(
                home=home_path,
                platform_label=platform_label,
            )
        ]

    @api.post("/collect/documents", response_model=CollectionResponse)
    def collect_documents(request: DocumentCollectionRequest) -> CollectionResponse:
        context = CollectionContext(
            roots=_request_roots(request),
            max_depth=request.max_depth,
            max_events_per_source=request.max_documents,
            include_hidden=request.include_hidden,
            follow_symlinks=request.follow_symlinks,
            content_preview_bytes=request.content_preview_bytes,
            document_redaction_policy=request.redaction_policy.value,
            document_redaction_rules=tuple(rule.value for rule in request.redaction_rules),
        )
        result = ingestion.collect("documents", context)
        return CollectionResponse(
            collectors=[result.collector_name],
            events_collected=result.event_count,
            warnings=list(result.warnings),
            stats={result.collector_name: result.stats},
        )

    @api.post("/collect/photos/exif", response_model=CollectionResponse)
    def collect_photo_exif(request: PhotoExifRequest) -> CollectionResponse:
        context = CollectionContext(
            roots=_request_roots(request),
            max_depth=request.max_depth,
            max_events_per_source=request.max_photos,
            include_hidden=request.include_hidden,
            follow_symlinks=request.follow_symlinks,
            include_precise_locations=request.include_geolocation,
        )
        result = ingestion.collect("photo_exif", context)
        return CollectionResponse(
            collectors=[result.collector_name],
            events_collected=result.event_count,
            warnings=list(result.warnings),
            stats={result.collector_name: result.stats},
        )

    @api.post(
        "/collect/filesystem/jobs",
        response_model=ScanJobResponse,
        status_code=status.HTTP_202_ACCEPTED,
    )
    def start_filesystem_job(request: ScanRequest) -> ScanJobResponse:
        roots = _request_roots(request)
        snapshot = scan_jobs.submit(
            roots=tuple(str(root) for root in roots),
            max_depth=request.max_depth,
            include_development_sources=request.include_development_sources,
            worker=lambda progress_sink, cancellation_check: _collection_response_to_job_result(
                _run_filesystem_collection(
                    ingestion=ingestion,
                    request=request,
                    progress_sink=progress_sink,
                    cancellation_check=cancellation_check,
                )
            ),
        )
        return _job_response(snapshot)

    @api.get("/collect/filesystem/jobs/{job_id}", response_model=ScanJobResponse)
    def filesystem_job(job_id: str) -> ScanJobResponse:
        try:
            snapshot = scan_jobs.snapshot(job_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="scan job not found") from exc
        return _job_response(snapshot)

    @api.delete("/collect/filesystem/jobs/{job_id}", response_model=ScanJobResponse)
    def cancel_filesystem_job(job_id: str) -> ScanJobResponse:
        try:
            snapshot = scan_jobs.cancel(job_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="scan job not found") from exc
        return _job_response(snapshot)

    @api.get("/events")
    def events(
        limit: Annotated[int, Query(ge=1, le=1000)] = 100,
        offset: Annotated[int, Query(ge=0)] = 0,
        newest_first: bool = True,
    ) -> list[dict[str, Any]]:
        return [
            event.to_dict()
            for event in repository.list_events(
                limit=limit,
                offset=offset,
                descending=newest_first,
            )
        ]

    @api.get("/events/search", response_model=EventPageResponse)
    def search_events(
        limit: Annotated[int, Query(ge=1, le=1000)] = 100,
        offset: Annotated[int, Query(ge=0)] = 0,
        newest_first: bool = True,
        event_type: Annotated[str | None, Query(min_length=1, max_length=80)] = None,
        collector: Annotated[str | None, Query(min_length=1, max_length=160)] = None,
        source_contains: Annotated[str | None, Query(min_length=1, max_length=512)] = None,
        min_confidence: Annotated[float | None, Query(ge=0.0, le=1.0)] = None,
        occurred_after: Annotated[datetime | None, Query()] = None,
        occurred_before: Annotated[datetime | None, Query()] = None,
    ) -> EventPageResponse:
        query = _event_query_from_params(
            limit=limit,
            offset=offset,
            newest_first=newest_first,
            event_type=event_type,
            collector=collector,
            source_contains=source_contains,
            min_confidence=min_confidence,
            occurred_after=occurred_after,
            occurred_before=occurred_before,
        )
        items = [event.to_dict() for event in repository.query_events(query)]
        total = repository.count_events(query)
        return EventPageResponse(
            items=items,
            limit=limit,
            offset=offset,
            total=total,
            has_more=offset + len(items) < total,
        )

    @api.get("/events/{event_id}")
    def event_detail(event_id: str) -> dict[str, Any]:
        event = repository.get_event(event_id)
        if event is None:
            raise HTTPException(status_code=404, detail="event not found")
        return event.to_dict()

    @api.get("/graph/index/health", response_model=GraphIndexHealthResponse)
    def graph_index_health() -> GraphIndexHealthResponse:
        return _graph_index_health_response(repository.graph_index_health())

    @api.get("/graph/entities", response_model=GraphEntityPageResponse)
    def graph_entities(
        limit: Annotated[int, Query(ge=1, le=1000)] = 100,
        offset: Annotated[int, Query(ge=0)] = 0,
        kind: Annotated[str | None, Query(min_length=1, max_length=80)] = None,
    ) -> GraphEntityPageResponse:
        try:
            normalized_kind = EntityType(kind) if kind else None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="invalid entity kind") from exc
        items = [
            entity.to_dict()
            for entity in repository.list_entities(
                kind=normalized_kind,
                limit=limit,
                offset=offset,
            )
        ]
        total = repository.count_entities(kind=normalized_kind)
        return GraphEntityPageResponse(
            items=items,
            limit=limit,
            offset=offset,
            total=total,
            has_more=offset + len(items) < total,
            index_health=_graph_index_health_response(repository.graph_index_health()),
        )

    @api.get(
        "/graph/entities/{entity_key:path}/events",
        response_model=EventPageResponse,
    )
    def graph_entity_events(
        entity_key: str,
        limit: Annotated[int, Query(ge=1, le=1000)] = 100,
        offset: Annotated[int, Query(ge=0)] = 0,
        newest_first: bool = True,
        include_relationships: bool = True,
    ) -> EventPageResponse:
        if repository.get_entity(entity_key) is None:
            raise HTTPException(status_code=404, detail="entity not found")
        items = [
            event.to_dict()
            for event in repository.events_for_entity(
                entity_key,
                limit=limit,
                offset=offset,
                descending=newest_first,
                include_relationships=include_relationships,
            )
        ]
        total = repository.count_events_for_entity(
            entity_key,
            include_relationships=include_relationships,
        )
        return EventPageResponse(
            items=items,
            limit=limit,
            offset=offset,
            total=total,
            has_more=offset + len(items) < total,
        )

    @api.get(
        "/graph/entities/{entity_key:path}/relationships",
        response_model=GraphRelationshipPageResponse,
    )
    def graph_entity_relationships(
        entity_key: str,
        limit: Annotated[int, Query(ge=1, le=1000)] = 100,
        offset: Annotated[int, Query(ge=0)] = 0,
        newest_first: bool = True,
        relationship_type: Annotated[str | None, Query(min_length=1, max_length=120)] = None,
    ) -> GraphRelationshipPageResponse:
        if repository.get_entity(entity_key) is None:
            raise HTTPException(status_code=404, detail="entity not found")
        try:
            normalized_relationship_type = (
                RelationshipType(relationship_type) if relationship_type else None
            )
            rows = repository.relationships_for_entity(
                entity_key,
                relationship_type=normalized_relationship_type,
                limit=limit,
                offset=offset,
                descending=newest_first,
            )
            total = repository.count_relationships(
                entity_key=entity_key,
                relationship_type=normalized_relationship_type,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="invalid relationship type") from exc
        return GraphRelationshipPageResponse(
            items=[
                {
                    "event_id": row.event_id,
                    "position": row.position,
                    "relationship": row.relationship.to_dict(),
                }
                for row in rows
            ],
            limit=limit,
            offset=offset,
            total=total,
            has_more=offset + len(rows) < total,
            index_health=_graph_index_health_response(repository.graph_index_health()),
        )

    @api.get("/analytics/timeline", response_model=AnalyticsTimelineResponse)
    def analytics_timeline(
        max_source_events: Annotated[int, Query(ge=1, le=100000)] = 5000,
        top_limit: Annotated[int, Query(ge=1, le=50)] = 8,
        include_inferred: bool = False,
        occurred_after: Annotated[datetime | None, Query()] = None,
        occurred_before: Annotated[datetime | None, Query()] = None,
    ) -> AnalyticsTimelineResponse:
        source_query = EventQuery(
            limit=max_source_events,
            descending=False,
            occurred_after=_normalize_request_datetime(
                occurred_after,
                "occurred_after",
            ),
            occurred_before=_normalize_request_datetime(
                occurred_before,
                "occurred_before",
            ),
        )
        result = TimelineAnalyticsService(
            TimelineAnalyticsConfig(
                top_limit=top_limit,
                include_inferred=include_inferred,
            )
        ).summarize(repository.query_events(source_query))
        return AnalyticsTimelineResponse(**result.to_dict())

    @api.get("/search/semantic", response_model=SemanticSearchResponse)
    def semantic_search(
        query: Annotated[str, Query(min_length=1, max_length=512)],
        limit: Annotated[int, Query(ge=1, le=50)] = 10,
        max_source_events: Annotated[int, Query(ge=1, le=100000)] = 5000,
        min_score: Annotated[float, Query(ge=0.0, le=1.0)] = 0.05,
        include_inferred: bool = False,
        include_document_previews: bool = True,
        occurred_after: Annotated[datetime | None, Query()] = None,
        occurred_before: Annotated[datetime | None, Query()] = None,
    ) -> SemanticSearchResponse:
        source_query = EventQuery(
            limit=max_source_events,
            descending=False,
            occurred_after=_normalize_request_datetime(
                occurred_after,
                "occurred_after",
            ),
            occurred_before=_normalize_request_datetime(
                occurred_before,
                "occurred_before",
            ),
        )
        try:
            result = SemanticVectorIndex(
                sessions,
                _semantic_search_config(
                    limit=limit,
                    min_score=min_score,
                    include_inferred=include_inferred,
                    include_document_previews=include_document_previews,
                ),
            ).search(query, repository.query_events(source_query))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return SemanticSearchResponse(**result.to_dict())

    @api.get(
        "/search/semantic/index/health",
        response_model=SemanticVectorIndexHealthResponse,
    )
    def semantic_search_index_health(
        max_source_events: Annotated[int, Query(ge=1, le=100000)] = 5000,
        include_inferred: bool = False,
        include_document_previews: bool = True,
        occurred_after: Annotated[datetime | None, Query()] = None,
        occurred_before: Annotated[datetime | None, Query()] = None,
    ) -> SemanticVectorIndexHealthResponse:
        source_query = EventQuery(
            limit=max_source_events,
            descending=False,
            occurred_after=_normalize_request_datetime(
                occurred_after,
                "occurred_after",
            ),
            occurred_before=_normalize_request_datetime(
                occurred_before,
                "occurred_before",
            ),
        )
        health = SemanticVectorIndex(
            sessions,
            _semantic_search_config(
                include_inferred=include_inferred,
                include_document_previews=include_document_previews,
            ),
        ).health(repository.query_events(source_query))
        return _semantic_vector_index_health_response(health)

    @api.post(
        "/search/semantic/index/rebuild",
        response_model=SemanticVectorIndexHealthResponse,
    )
    def rebuild_semantic_search_index(
        max_source_events: Annotated[int, Query(ge=1, le=100000)] = 100000,
        include_inferred: bool = False,
        include_document_previews: bool = True,
        occurred_after: Annotated[datetime | None, Query()] = None,
        occurred_before: Annotated[datetime | None, Query()] = None,
    ) -> SemanticVectorIndexHealthResponse:
        source_query = EventQuery(
            limit=max_source_events,
            descending=False,
            occurred_after=_normalize_request_datetime(
                occurred_after,
                "occurred_after",
            ),
            occurred_before=_normalize_request_datetime(
                occurred_before,
                "occurred_before",
            ),
        )
        health = SemanticVectorIndex(
            sessions,
            _semantic_search_config(
                include_inferred=include_inferred,
                include_document_previews=include_document_previews,
            ),
        ).rebuild(repository.query_events(source_query))
        return _semantic_vector_index_health_response(health)

    @api.post("/generate/report", response_model=ReportGenerationResponse)
    def generate_report(request: ReportGenerationRequest) -> ReportGenerationResponse:
        source_query = EventQuery(
            limit=request.max_source_events,
            descending=False,
            occurred_after=_normalize_request_datetime(
                request.occurred_after,
                "occurred_after",
            ),
            occurred_before=_normalize_request_datetime(
                request.occurred_before,
                "occurred_before",
            ),
        )
        try:
            result = ReportGenerator(
                ReportGenerationConfig(
                    max_citations=request.max_citations,
                    max_timeline_events=request.max_timeline_events,
                    include_inferred=request.include_inferred,
                    include_document_preview_snippets=(
                        request.include_document_preview_snippets
                    ),
                    preview_excerpt_chars=request.preview_excerpt_chars,
                )
            ).generate(
                repository.query_events(source_query),
                title=request.title,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if request.persist:
            repository.add_events((result.narrative_event,))
            graph.add_events((result.narrative_event,))
        return ReportGenerationResponse(
            **result.to_dict(),
            events_persisted=1 if request.persist else 0,
        )

    @api.post("/infer/chapters", response_model=ChapterDetectionResponse)
    def infer_chapters(request: ChapterDetectionRequest) -> ChapterDetectionResponse:
        source_query = EventQuery(
            limit=request.max_source_events,
            descending=False,
            occurred_after=_normalize_request_datetime(
                request.occurred_after,
                "occurred_after",
            ),
            occurred_before=_normalize_request_datetime(
                request.occurred_before,
                "occurred_before",
            ),
        )
        config = ChapterDetectionConfig(
            min_events_per_chapter=request.min_events_per_chapter,
            max_gap=timedelta(days=request.max_gap_days),
            topic_shift_threshold=request.topic_shift_threshold,
            density_gap_multiplier=request.density_gap_multiplier,
            min_density_gap=timedelta(hours=request.min_density_gap_hours),
            max_chapters=request.max_chapters,
        )
        result = ChapterDetector(config).detect(repository.query_events(source_query))
        if request.persist and result.chapters:
            repository.add_events(result.chapters)
            graph.add_events(result.chapters)
        return ChapterDetectionResponse(
            chapters_detected=len(result.chapters),
            events_persisted=len(result.chapters) if request.persist else 0,
            warnings=list(result.warnings),
            stats=dict(result.stats),
            chapters=[chapter.to_dict() for chapter in result.chapters],
        )

    @api.post(
        "/infer/projects/dormancy",
        response_model=ProjectDormancyDetectionResponse,
    )
    def infer_project_dormancy(
        request: ProjectDormancyDetectionRequest,
    ) -> ProjectDormancyDetectionResponse:
        source_query = EventQuery(
            limit=request.max_source_events,
            descending=False,
            occurred_after=_normalize_request_datetime(
                request.occurred_after,
                "occurred_after",
            ),
            occurred_before=_normalize_request_datetime(
                request.occurred_before,
                "occurred_before",
            ),
        )
        config = ProjectDormancyDetectionConfig(
            dormant_after=timedelta(days=request.dormant_after_days),
            abandoned_after=timedelta(days=request.abandoned_after_days),
            min_project_events=request.min_project_events,
            min_source_confidence=request.min_source_confidence,
            max_projects=request.max_projects,
        )
        result = ProjectDormancyDetector(config).detect(
            repository.query_events(source_query),
            reference_at=_normalize_request_datetime(request.reference_at, "reference_at"),
        )
        if request.persist and result.projects:
            repository.add_events(result.projects)
            graph.add_events(result.projects)
        return ProjectDormancyDetectionResponse(
            projects_detected=len(result.projects),
            events_persisted=len(result.projects) if request.persist else 0,
            warnings=list(result.warnings),
            stats=dict(result.stats),
            projects=[project.to_dict() for project in result.projects],
        )

    @api.get("/graph/summary")
    def graph_summary() -> dict[str, int]:
        return {
            "events": len(graph.events()),
            "entities": len(graph.entities()),
            "relationships": graph.relationship_count(),
        }

    return api


app = create_app()


def _graph_index_health_response(health: GraphIndexHealth) -> GraphIndexHealthResponse:
    return GraphIndexHealthResponse(
        event_count=health.event_count,
        indexed_event_count=health.indexed_event_count,
        entity_count=health.entity_count,
        event_entity_count=health.event_entity_count,
        relationship_count=health.relationship_count,
        expected_event_entity_count=health.expected_event_entity_count,
        expected_relationship_count=health.expected_relationship_count,
        is_current=health.is_current,
    )


def _semantic_search_config(
    *,
    limit: int = 10,
    min_score: float = 0.05,
    include_inferred: bool = False,
    include_document_previews: bool = True,
) -> SemanticSearchConfig:
    return SemanticSearchConfig(
        limit=limit,
        min_score=min_score,
        include_inferred=include_inferred,
        include_document_previews=include_document_previews,
    )


def _semantic_vector_index_health_response(
    health: SemanticVectorIndexHealth,
) -> SemanticVectorIndexHealthResponse:
    return SemanticVectorIndexHealthResponse(**health.to_dict())


def _event_query_from_params(
    *,
    limit: int,
    offset: int,
    newest_first: bool,
    event_type: str | None,
    collector: str | None,
    source_contains: str | None,
    min_confidence: float | None,
    occurred_after: datetime | None,
    occurred_before: datetime | None,
) -> EventQuery:
    try:
        return EventQuery(
            limit=limit,
            offset=offset,
            descending=newest_first,
            event_type=_normalize_optional_text(event_type),
            collector=_normalize_optional_text(collector),
            source_contains=_normalize_optional_text(source_contains),
            min_confidence=min_confidence,
            occurred_after=_normalize_query_datetime(occurred_after, "occurred_after"),
            occurred_before=_normalize_query_datetime(occurred_before, "occurred_before"),
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc


def _normalize_optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _normalize_query_datetime(value: datetime | None, name: str) -> datetime | None:
    if value is None:
        return None
    try:
        return ensure_utc(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be timezone-aware") from exc


def _normalize_request_datetime(value: datetime | None, name: str) -> datetime | None:
    try:
        return _normalize_query_datetime(value, name)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _browser_profile_response(profile: BrowserProfile) -> BrowserProfileResponse:
    try:
        history_stat = profile.history_path.stat()
    except OSError:
        history_size_bytes = None
        history_modified_at = None
    else:
        history_size_bytes = history_stat.st_size
        history_modified_at = utc_from_timestamp(history_stat.st_mtime).isoformat()

    return BrowserProfileResponse(
        browser=profile.browser,
        profile_name=profile.profile_name,
        profile_path=str(profile.profile_path),
        history_path=str(profile.history_path),
        history_kind=profile.history_kind.value,
        root_for_collection=str(profile.profile_path),
        history_size_bytes=history_size_bytes,
        history_modified_at=history_modified_at,
    )


def _request_roots(
    request: (
        ScanRequest
        | BrowserHistoryRequest
        | DocumentCollectionRequest
        | PhotoExifRequest
        | GenericCollectorRequest
    ),
) -> tuple[Path, ...]:
    roots = tuple(Path(root).expanduser() for root in request.roots)
    if not roots:
        raise HTTPException(status_code=400, detail="at least one root is required")
    return roots


def _run_filesystem_collection(
    *,
    ingestion: IngestionService,
    request: ScanRequest,
    progress_sink: ProgressSink | None,
    cancellation_check: CancellationCheck | None = None,
) -> CollectionResponse:
    context = CollectionContext(
        roots=_request_roots(request),
        max_depth=request.max_depth,
        include_hidden=request.include_hidden,
        follow_symlinks=request.follow_symlinks,
        progress_sink=progress_sink,
        cancellation_check=cancellation_check,
    )

    results = [ingestion.collect("filesystem", context)]
    if request.include_development_sources:
        results.append(ingestion.collect("development_sources", context))

    return CollectionResponse(
        collectors=[result.collector_name for result in results],
        events_collected=sum(result.event_count for result in results),
        warnings=[warning for result in results for warning in result.warnings],
        stats={result.collector_name: result.stats for result in results},
    )


def _collection_response_to_job_result(response: CollectionResponse) -> ScanJobResult:
    return ScanJobResult(
        collectors=tuple(response.collectors),
        events_collected=response.events_collected,
        warnings=tuple(response.warnings),
        stats=response.stats,
    )


def _job_response(snapshot: ScanJobSnapshot) -> ScanJobResponse:
    return ScanJobResponse(
        id=snapshot.id,
        status=snapshot.status.value,
        roots=list(snapshot.roots),
        max_depth=snapshot.max_depth,
        include_development_sources=snapshot.include_development_sources,
        started_at=snapshot.started_at.isoformat(),
        updated_at=snapshot.updated_at.isoformat(),
        finished_at=snapshot.finished_at.isoformat() if snapshot.finished_at else None,
        current_collector=snapshot.current_collector,
        stage=snapshot.stage,
        current_path=snapshot.current_path,
        visited_paths=snapshot.visited_paths,
        events_collected=snapshot.events_collected,
        collectors=list(snapshot.collectors),
        warnings=list(snapshot.warnings),
        stats=snapshot.stats,
        error=snapshot.error,
    )
