import type {
  AnalyticsTimeline,
  BrowserProfileCandidate,
  CollectionResponse,
  CollectorManifest,
  EventFilters,
  EventPage,
  GraphEntityPage,
  GraphIndexHealth,
  GraphRelationshipPage,
  GraphSummary,
  HealthResponse,
  LifeEvent,
  ReportGenerationRequest,
  ReportGenerationResponse,
  ScanJob,
  SemanticSearchQuery,
  SemanticSearchResponse,
} from "../types";

const DEFAULT_API_BASE_URL = "http://127.0.0.1:8000";

export class ApiRequestError extends Error {
  readonly status: number;
  readonly statusText: string;
  readonly body: string;

  constructor(status: number, statusText: string, body: string) {
    super(`${status} ${statusText}: ${body}`);
    this.name = "ApiRequestError";
    this.status = status;
    this.statusText = statusText;
    this.body = body;
  }
}

export class ChronicleApiClient {
  private readonly baseUrl: string;

  constructor(
    baseUrl = (typeof window !== "undefined" ? window.chroniclex?.apiBaseUrl : undefined) ??
      DEFAULT_API_BASE_URL,
  ) {
    this.baseUrl = baseUrl.replace(/\/$/, "");
  }

  async health(): Promise<HealthResponse> {
    return this.request<HealthResponse>("/health");
  }

  async collectors(): Promise<CollectorManifest[]> {
    return this.request<CollectorManifest[]>("/collectors");
  }

  async graphSummary(): Promise<GraphSummary> {
    return this.request<GraphSummary>("/graph/summary");
  }

  async graphIndexHealth(): Promise<GraphIndexHealth> {
    return this.request<GraphIndexHealth>("/graph/index/health");
  }

  async graphEntities(limit = 20, offset = 0, kind?: string): Promise<GraphEntityPage> {
    const params = new URLSearchParams({
      limit: String(limit),
      offset: String(offset),
    });
    appendOptionalParam(params, "kind", kind);
    return this.request<GraphEntityPage>(`/graph/entities?${params.toString()}`);
  }

  async graphEntityEvents(
    entityKey: string,
    limit = 10,
    offset = 0,
    includeRelationships = true,
  ): Promise<EventPage> {
    const params = new URLSearchParams({
      limit: String(limit),
      offset: String(offset),
      newest_first: "true",
      include_relationships: String(includeRelationships),
    });
    return this.request<EventPage>(
      `/graph/entities/${encodeURIComponent(entityKey)}/events?${params.toString()}`,
    );
  }

  async graphEntityRelationships(
    entityKey: string,
    limit = 10,
    offset = 0,
    relationshipType?: string,
  ): Promise<GraphRelationshipPage> {
    const params = new URLSearchParams({
      limit: String(limit),
      offset: String(offset),
      newest_first: "true",
    });
    appendOptionalParam(params, "relationship_type", relationshipType);
    return this.request<GraphRelationshipPage>(
      `/graph/entities/${encodeURIComponent(entityKey)}/relationships?${params.toString()}`,
    );
  }

  async events(limit = 20, offset = 0): Promise<LifeEvent[]> {
    const params = new URLSearchParams({
      limit: String(limit),
      offset: String(offset),
      newest_first: "true",
    });
    return this.request<LifeEvent[]>(`/events?${params.toString()}`);
  }

  async searchEvents(
    limit = 20,
    offset = 0,
    filters: EventFilters = {},
    signal?: AbortSignal,
  ): Promise<EventPage> {
    const params = new URLSearchParams({
      limit: String(limit),
      offset: String(offset),
      newest_first: String(filters.newestFirst ?? true),
    });
    appendOptionalParam(params, "event_type", filters.eventType);
    appendOptionalParam(params, "collector", filters.collector);
    appendOptionalParam(params, "source_contains", filters.sourceContains);
    if (filters.minConfidence !== undefined) {
      params.set("min_confidence", String(filters.minConfidence));
    }
    appendOptionalParam(params, "occurred_after", filters.occurredAfter);
    appendOptionalParam(params, "occurred_before", filters.occurredBefore);
    return this.request<EventPage>(
      `/events/search?${params.toString()}`,
      signal ? { signal } : undefined,
    );
  }

  async event(eventId: string, signal?: AbortSignal): Promise<LifeEvent> {
    return this.request<LifeEvent>(
      `/events/${encodeURIComponent(eventId)}`,
      signal ? { signal } : undefined,
    );
  }

  async analyticsTimeline(
    maxSourceEvents = 5000,
    topLimit = 8,
    includeInferred = false,
  ): Promise<AnalyticsTimeline> {
    const params = new URLSearchParams({
      max_source_events: String(maxSourceEvents),
      top_limit: String(topLimit),
      include_inferred: String(includeInferred),
    });
    return this.request<AnalyticsTimeline>(`/analytics/timeline?${params.toString()}`);
  }

  async semanticSearch(query: SemanticSearchQuery): Promise<SemanticSearchResponse> {
    const params = new URLSearchParams({
      query: query.query,
      limit: String(query.limit ?? 10),
      max_source_events: String(query.maxSourceEvents ?? 5000),
      min_score: String(query.minScore ?? 0.05),
      include_inferred: String(query.includeInferred ?? false),
      include_document_previews: String(query.includeDocumentPreviews ?? true),
    });
    appendOptionalParam(params, "occurred_after", query.occurredAfter);
    appendOptionalParam(params, "occurred_before", query.occurredBefore);
    return this.request<SemanticSearchResponse>(`/search/semantic?${params.toString()}`);
  }

  async generateReport(request: ReportGenerationRequest): Promise<ReportGenerationResponse> {
    return this.request<ReportGenerationResponse>("/generate/report", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        title: normalizeOptionalString(request.title),
        occurred_after: normalizeOptionalString(request.occurredAfter),
        occurred_before: normalizeOptionalString(request.occurredBefore),
        max_source_events: request.maxSourceEvents ?? 5000,
        max_citations: request.maxCitations ?? 40,
        max_timeline_events: request.maxTimelineEvents ?? 8,
        include_inferred: request.includeInferred ?? false,
        include_document_preview_snippets: request.includeDocumentPreviewSnippets ?? false,
        preview_excerpt_chars: request.previewExcerptChars ?? 240,
        persist: request.persist ?? false,
      }),
    });
  }

  async collectFilesystem(root: string, maxDepth: number): Promise<CollectionResponse> {
    return this.request<CollectionResponse>("/collect/filesystem", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        roots: [root],
        max_depth: maxDepth,
        include_hidden: false,
        follow_symlinks: false,
        include_development_sources: true,
      }),
    });
  }

  async browserHistoryProfiles(): Promise<BrowserProfileCandidate[]> {
    return this.request<BrowserProfileCandidate[]>("/collect/browser-history/profiles");
  }

  async collectBrowserHistory(
    root: string,
    maxEventsPerProfile: number,
  ): Promise<CollectionResponse> {
    return this.request<CollectionResponse>("/collect/browser-history", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        roots: [root],
        max_events_per_profile: maxEventsPerProfile,
      }),
    });
  }

  async startFilesystemScanJob(root: string, maxDepth: number): Promise<ScanJob> {
    return this.request<ScanJob>("/collect/filesystem/jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        roots: [root],
        max_depth: maxDepth,
        include_hidden: false,
        follow_symlinks: false,
        include_development_sources: true,
      }),
    });
  }

  async filesystemScanJob(jobId: string): Promise<ScanJob> {
    return this.request<ScanJob>(`/collect/filesystem/jobs/${encodeURIComponent(jobId)}`);
  }

  async cancelFilesystemScanJob(jobId: string): Promise<ScanJob> {
    return this.request<ScanJob>(`/collect/filesystem/jobs/${encodeURIComponent(jobId)}`, {
      method: "DELETE",
    });
  }

  private async request<T>(path: string, init?: RequestInit): Promise<T> {
    const response = await fetch(`${this.baseUrl}${path}`, init);
    if (!response.ok) {
      const body = await response.text();
      throw new ApiRequestError(response.status, response.statusText, body);
    }
    return (await response.json()) as T;
  }
}

function appendOptionalParam(params: URLSearchParams, key: string, value: string | undefined) {
  const normalized = value?.trim();
  if (normalized) {
    params.set(key, normalized);
  }
}

function normalizeOptionalString(value: string | undefined) {
  const normalized = value?.trim();
  return normalized || undefined;
}
