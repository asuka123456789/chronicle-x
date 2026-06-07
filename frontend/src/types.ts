export type CollectorManifest = {
  name: string;
  version: string;
  description: string;
  capabilities: string[];
  supported_platforms: string[];
  safety_notes: string[];
  origin: "builtin" | "plugin" | string;
  trusted: boolean;
  enabled: boolean;
  loaded: boolean;
  package_name: string | null;
  package_version: string | null;
  entry_point_group: string | null;
  entry_point_name: string | null;
  entry_point_value: string | null;
  load_error: string | null;
  provenance_verified: boolean;
  provenance_schema_version: number | null;
  provenance_path: string | null;
  module_name: string | null;
  module_path: string | null;
  module_sha256: string | null;
  package_file_count: number | null;
  package_manifest_sha256: string | null;
  signature_algorithm: string | null;
  execution_model: string;
  sandbox_backend: string;
  sandbox_backend_available: boolean;
  sandbox_backend_os_enforced: boolean;
  sandbox_backend_availability_evidence: string[];
  sandbox_required: boolean;
  sandbox_failure_reason: string | null;
  sandboxed: boolean;
  isolation_boundary: string;
  host_access: string;
  runtime_policy: string;
  allowed_path_scopes: string[];
  denied_operations: string[];
  filesystem_read_boundary: string;
  network_boundary: string;
  subprocess_boundary: string;
  import_boundary: string;
  integrity_boundary: string;
  identity_boundary: string;
  environment_boundary: string;
  bypass_resistance: string;
  residual_risks: string[];
  sandbox_upgrade_requirements: string[];
  provenance_scope: string | null;
  publisher_provenance_verified: boolean;
  publisher_statement_hmac_verified: boolean;
  publisher_identity_verified: boolean;
  external_registry_verified: boolean;
  publisher_id: string | null;
  publisher_name: string | null;
  distribution_name: string | null;
  distribution_version: string | null;
  distribution_channel: string | null;
  distribution_origin: string | null;
  distribution_metadata_sha256: string | null;
  distribution_metadata_source: string | null;
  distribution_trust_scope: string | null;
  distribution_verification_source: string | null;
  external_verification: string | null;
  supports_current_platform: boolean;
};

export type CollectionResponse = {
  collectors: string[];
  events_collected: number;
  warnings: string[];
  stats: Record<string, Record<string, number | string>>;
};

export type BrowserProfileCandidate = {
  browser: string;
  profile_name: string;
  profile_path: string;
  history_path: string;
  history_kind: string;
  root_for_collection: string;
  history_size_bytes: number | null;
  history_modified_at: string | null;
};

export type JsonValue =
  | string
  | number
  | boolean
  | null
  | JsonValue[]
  | { [key: string]: JsonValue };

export type EventEvidence = {
  source_uri: string;
  collector: string;
  observed_at: string;
  confidence: number;
  attributes: Record<string, JsonValue>;
};

export type EventEntity = {
  kind: string;
  key: string;
  label: string;
};

export type EventRelationship = {
  source: EventEntity;
  target: EventEntity;
  relationship_type: string;
  confidence: number;
};

export type LifeEvent = {
  schema_version: number;
  id: string;
  event_type: string;
  occurred_at: string;
  title: string;
  summary: string;
  source: EventEvidence;
  metadata: Record<string, JsonValue>;
  entities: EventEntity[];
  relationships: EventRelationship[];
  confidence: number;
};

export type EventFilters = {
  eventType?: string;
  collector?: string;
  sourceContains?: string;
  minConfidence?: number;
  occurredAfter?: string;
  occurredBefore?: string;
  newestFirst?: boolean;
};

export type EventPage = {
  items: LifeEvent[];
  limit: number;
  offset: number;
  total: number;
  has_more: boolean;
};

export type AnalyticsCounterRow = {
  value: string;
  count: number;
};

export type AnalyticsSignal = {
  kind: string;
  key: string;
  label: string;
  event_count: number;
  source_event_ids: string[];
  average_confidence: number;
};

export type AnalyticsYear = {
  year: number;
  event_count: number;
  source_event_ids: string[];
  first_event_at: string;
  last_event_at: string;
  average_confidence: number;
  event_type_counts: AnalyticsCounterRow[];
  collector_counts: AnalyticsCounterRow[];
  top_projects: AnalyticsSignal[];
  top_interests: AnalyticsSignal[];
};

export type AnalyticsTotals = {
  event_count: number;
  year_count: number;
  first_year: number | null;
  last_year: number | null;
  source_event_ids: string[];
  average_confidence: number;
  event_type_counts: AnalyticsCounterRow[];
  collector_counts: AnalyticsCounterRow[];
  top_projects: AnalyticsSignal[];
  top_interests: AnalyticsSignal[];
};

export type AnalyticsTimeline = {
  analytics: string;
  analytics_version: string;
  generated_at: string;
  years: AnalyticsYear[];
  totals: AnalyticsTotals;
  warnings: string[];
  stats: Record<string, JsonValue>;
};

export type SemanticSearchQuery = {
  query: string;
  limit?: number;
  maxSourceEvents?: number;
  minScore?: number;
  includeInferred?: boolean;
  includeDocumentPreviews?: boolean;
  occurredAfter?: string;
  occurredBefore?: string;
};

export type SemanticEmbeddingProvider = {
  name: string;
  version: string;
  dimensions: number;
  local: boolean;
};

export type SemanticDocumentPreviewGate = {
  eligible: boolean;
  reason: string;
  policy_name: string | null;
  parser_name: string | null;
  parser_version: string | null;
  parser_kind: string | null;
  preview_returned_bytes: number | null;
};

export type SemanticSearchHit = {
  event_id: string;
  event_type: string;
  occurred_at: string;
  title: string;
  summary: string;
  source: {
    source_uri: string;
    collector: string;
    confidence: number;
  };
  event_confidence: number;
  score: number;
  source_event_ids: string[];
  indexed_fields: string[];
  safety: {
    document_preview_embedded: boolean;
    document_preview_gate: SemanticDocumentPreviewGate | null;
  };
};

export type SemanticSearchResponse = {
  search: string;
  search_version: string;
  generated_at: string;
  query: string;
  embedding_provider: SemanticEmbeddingProvider;
  results: SemanticSearchHit[];
  warnings: string[];
  stats: Record<string, JsonValue>;
};

export type ReportGenerationRequest = {
  title?: string;
  occurredAfter?: string;
  occurredBefore?: string;
  maxSourceEvents?: number;
  maxCitations?: number;
  maxTimelineEvents?: number;
  includeInferred?: boolean;
  includeDocumentPreviewSnippets?: boolean;
  previewExcerptChars?: number;
  persist?: boolean;
};

export type ReportCitation = {
  key: string;
  event_id: string;
  source_event_ids: string[];
  event_type: string;
  occurred_at: string;
  title: string;
  summary: string;
  collector: string;
  source_uri: string;
  source_confidence: number;
  event_confidence: number;
  referenced_fields: string[];
};

export type ReportSection = {
  title: string;
  markdown: string;
  citation_keys: string[];
};

export type ReportOmission = {
  kind: string;
  reason: string;
  event_id: string | null;
  details: Record<string, JsonValue>;
};

export type GeneratedReport = {
  title: string;
  generated_at: string;
  markdown: string;
  sections: ReportSection[];
  citations: ReportCitation[];
  omissions: ReportOmission[];
  source_event_ids: string[];
};

export type ReportGenerationResponse = {
  report_generator: string;
  report_generator_version: string;
  generated_at: string;
  events_persisted: number;
  report: GeneratedReport;
  narrative_event: LifeEvent;
  warnings: string[];
  stats: Record<string, JsonValue>;
};

export type GraphIndexHealth = {
  event_count: number;
  indexed_event_count: number;
  entity_count: number;
  event_entity_count: number;
  relationship_count: number;
  expected_event_entity_count: number;
  expected_relationship_count: number;
  is_current: boolean;
};

export type GraphEntityPage = {
  items: EventEntity[];
  limit: number;
  offset: number;
  total: number;
  has_more: boolean;
  index_health: GraphIndexHealth;
};

export type GraphRelationshipIndexRow = {
  event_id: string;
  position: number;
  relationship: EventRelationship;
};

export type GraphRelationshipPage = {
  items: GraphRelationshipIndexRow[];
  limit: number;
  offset: number;
  total: number;
  has_more: boolean;
  index_health: GraphIndexHealth;
};

export type ScanJob = {
  id: string;
  status: "queued" | "running" | "succeeded" | "failed" | "cancelled";
  roots: string[];
  max_depth: number;
  include_development_sources: boolean;
  started_at: string;
  updated_at: string;
  finished_at: string | null;
  current_collector: string | null;
  stage: string;
  current_path: string | null;
  visited_paths: number;
  events_collected: number;
  collectors: string[];
  warnings: string[];
  stats: Record<string, Record<string, number | string>>;
  error: string | null;
};

export type GraphSummary = {
  events: number;
  entities: number;
  relationships: number;
};

export type HealthResponse = {
  status: string;
  service: string;
  persisted_events: number;
};

export type DirectorySelection = {
  canceled: boolean;
  path: string | null;
};

export type ChronicleBridge = {
  platform: string;
  apiBaseUrl: string;
  selectDirectory?: () => Promise<DirectorySelection>;
};

declare global {
  interface Window {
    chroniclex?: ChronicleBridge;
  }
}
