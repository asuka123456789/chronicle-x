# Chronicle X architecture

Chronicle X is organized around a stable event graph contract. Collectors convert local artifacts into immutable events. Ingestion persists events and updates graph indexes. Inference, search, documentary generation, analytics, and UI layers consume the same events and retain links back to source evidence.

```mermaid
flowchart LR
  subgraph "Local artifact sources"
    FS["File system"]
    DEV["Development manifests"]
    DOC["Documents"]
    PHOTO["Photos"]
    BROWSER["Browser history"]
  end

  subgraph "Collector framework"
    CONTRACT["Collector protocol"]
    REGISTRY["Collector registry"]
    PLUGINS["Trusted entry-point plugins"]
    SAFETY["Permission and safety metadata"]
    COPY["Copy-before-read profile safety"]
    PREVIEW["Bounded preview controls"]
    GEO["Opt-in geolocation controls"]
  end

  subgraph "Chronicle core"
    EVENTS["Versioned LifeEvent payloads"]
    GRAPH["Event graph index"]
    STORE["SQLAlchemy event store"]
    NIDX["Normalized SQL graph indexes"]
    VIDX["Persisted semantic vector indexes"]
    INGEST["Ingestion service"]
    INFER["Deterministic inference services"]
    ANALYTICS["Auditable analytics"]
    SEARCH["Local semantic search"]
    REPORT["Citation-backed report generation"]
  end

  subgraph "Product surfaces"
    API["FastAPI local API"]
    CLI["CLI"]
    DESKTOP["React/Electron desktop"]
  end

  FS --> CONTRACT
  DEV --> CONTRACT
  DOC --> CONTRACT
  PHOTO --> CONTRACT
  BROWSER --> CONTRACT
  CONTRACT --> REGISTRY
  PLUGINS --> REGISTRY
  COPY --> REGISTRY
  PREVIEW --> REGISTRY
  GEO --> REGISTRY
  REGISTRY --> INGEST
  SAFETY --> REGISTRY
  INGEST --> EVENTS
  EVENTS --> GRAPH
  EVENTS --> STORE
  STORE --> NIDX
  STORE --> VIDX
  STORE --> INFER
  INFER --> EVENTS
  STORE --> ANALYTICS
  STORE --> SEARCH
  VIDX --> SEARCH
  STORE --> REPORT
  GRAPH --> API
  STORE --> API
  NIDX --> API
  VIDX --> API
  INFER --> API
  ANALYTICS --> API
  SEARCH --> API
  REPORT --> API
  API --> DESKTOP
  STORE --> CLI
  SEARCH --> CLI
  REPORT --> CLI
```

## Domain model

`LifeEvent` is the canonical in-process record. Serialized payloads include a top-level
`schema_version` so the long-lived storage contract can evolve without adding persistence-only
state to the immutable domain dataclass. Current writers emit schema v1. Readers treat old
unversioned payloads as v0, migrate them through explicit adapters before constructing
`LifeEvent`, and reject unsupported future versions instead of guessing.

Each current event contains:

- `event_type`: a controlled event vocabulary such as `FileObserved` and `ProjectDetected`.
- `occurred_at`: the artifact time represented by the event.
- `source`: an `Evidence` object with `source_uri`, collector name, observation time, and confidence.
- `metadata`: JSON-compatible collector-specific facts.
- `entities`: graph nodes mentioned by the event.
- `relationships`: graph edges asserted by the event.
- `confidence`: confidence in the event or inference.

Every conclusion-producing subsystem must preserve the source event IDs that support it. If a later digital-twin model estimates a habit or interest, that estimate becomes another event with lower confidence and explicit evidence links.

`LifeChapterDetected` is the first timeline inference event. The chapter detector consumes persisted source events, ignores previously inferred chapter/project-dormancy/narrative events to avoid recursion, and emits new immutable events with source event IDs, start/end timestamps, primary project/topic signals, boundary reasons, detector configuration, and confidence. It is deliberately deterministic: event-density gaps, project transitions, and topic transitions are explainable metadata/graph signals rather than opaque generated prose.

`ProjectDormancyDetected` is the first project-state inference event. The project dormancy detector consumes persisted project-linked events, groups explicit `Project` entities and path-backed repository/file/document evidence, ignores prior inferred events, and emits cautious `dormant` or `possibly_abandoned` states only when the latest activity is older than user-overridable recency thresholds. Each event records source event IDs, first/latest activity timestamps, dormant/possibly-abandoned threshold dates, evidence-kind counts, match reasons, detector configuration, and confidence so a future "project cemetery" UI remains inspectable rather than judgmental.

The yearly analytics timeline is a derived view rather than a new inferred event. It consumes persisted `LifeEvent` payloads, excludes chapter/project-dormancy/narrative events by default, and returns year buckets plus top project/interest signals with source event IDs, collector counts, event-type counts, first/last timestamps, and average confidence. This keeps dashboard summaries auditable and prevents labels or counts from drifting away from their supporting evidence.

Semantic search is also a derived view over persisted `LifeEvent` payloads. `SemanticSearchService` retains the provider/result DTO contract, while `SemanticVectorIndex` supplies the SQL-backed derived vector index used by API and CLI searches. The built-in provider is a deterministic local hashing embedder with no network or new package dependency. Search hits return event IDs, `source_event_ids`, collector/source confidence, event confidence, indexed fields, score, vector-index diagnostics, and document-preview gate metadata so search relevance never detaches from evidence. Inferred chapter/project-dormancy/narrative events are excluded by default to avoid searching over conclusions that were already derived from source events.

Report generation is the first documentary prose layer, but it is still deterministic and evidence-first rather than LLM-based. `ReportGenerator` consumes already persisted `LifeEvent` payloads, excludes inferred chapter/project-dormancy/narrative events by default, chooses bounded citation sets, renders Markdown with citation keys such as `[E1]`, and emits a `NarrativeGenerated` event that stores the report, citations, omissions, generator configuration, and source event IDs. Document preview bodies are not quoted by default. If snippets are explicitly enabled, each preview must pass the same redaction/provenance/byte-bound gate used by semantic search before a bounded excerpt can enter the report.

## Collector isolation

Collectors implement the `Collector` protocol and declare a `CollectorManifest`. The manifest advertises:

- supported platforms,
- capabilities,
- safety notes,
- version,
- user-facing description.

Collectors return `CollectionResult` values rather than writing to storage directly. This separation allows dry runs, benchmark runs, permission previews, parallel collection, and third-party collector review.

The registry is built from built-in collectors plus trusted package entry points. Installed plugin
entry points in the `chroniclex.collectors` group are cataloged from metadata first, without
importing untrusted code. Trust alone is not enough to execute a plugin: trusted and not-disabled
entries must pass signed sidecar provenance verification that binds the entry-point
group/name/value, package metadata when available, collector manifest preview fields, entry module
SHA-256, a package-file SHA-256 manifest, and schema v3 local publisher/distribution statements
plus installed distribution metadata fingerprints when present. The main process resolves module paths
from `sys.path` without importing plugin
modules or parent packages; it registers an `IsolatedCollectorProxy`, not the plugin collector
object. Plugin code imports only in a child Python process after the child repeats the provenance and
source-hash checks, recomputes installed distribution metadata when the package is resolvable, and
then verifies that the runtime `CollectorManifest` still matches the signed manifest before
collection.

The collector catalog exposes origin, trust/enabled state, load status, package/entry-point
metadata, capabilities, safety notes, provenance status, execution model, `sandboxed: false`,
isolation boundary, host-access summary, runtime-policy summary, provenance scope, signed
package-file count, publisher/distribution provenance diagnostics, negative external-trust flags,
aggregate package-manifest SHA-256 fingerprint, and signed distribution metadata SHA-256 when
available. Runtime-policy diagnostics include the full capability matrix: allowed path scopes,
denied operations, filesystem/network/subprocess/import/integrity/identity/environment boundaries,
bypass resistance, residual risks, and sandbox upgrade requirements.
`isolated_subprocess` means process-failure isolation and main-process import avoidance, not an OS
sandbox. The child still has the same OS user privileges, but during plugin `collect()` the current
Python runtime policy guards common file APIs to explicit collection roots plus the signed plugin
package root, denies socket creation, and denies common subprocess launch APIs. The current signature
covers package files under the plugin package root plus optional schema v3 local
publisher/distribution statements and installed distribution metadata fingerprints. Those
publisher/distribution fields are sidecar-HMAC claims, not an external publisher trust chain;
catalog flags keep `publisher_identity_verified` and `external_registry_verified` false. The child
starts with an allowlisted process environment, receives only the transient HMAC key needed for
child-side revalidation, and removes that key before plugin import, but the runtime policy is still
not OS/container capability confinement.

Runtime policy names, catalog fields, and enforcement entry points live behind
`CollectorRuntimePolicy` in `chroniclex.collectors.runtime_policy`. Discovery and isolated execution
derive from the same policy object so future OS/container sandbox work can replace the enforcement
backend without letting CLI/API/UI diagnostics drift from the actual boundary. The selected runtime
policy is passed explicitly from the sandbox backend into the `IsolatedCollectorProxy`, through the
child runner CLI, and into `enforce_collector_runtime_policy()`; unknown policy names fail closed
before plugin import. The proxy receives a `CollectorSandboxBackend`, not only a raw runtime-policy
name, and asks that backend for a `CollectorSandboxLaunchSpec`. The launch spec turns a verified
`CollectorSandboxPluginLaunchRequest` into an immutable `CollectorSandboxCommandSpec`, so the full
child argv (`python -m ...` today, a platform/container launcher later) stays behind the sandbox
contract instead of being rebuilt in the proxy. The launch spec also carries the
`CollectorSandboxEnvironmentSpec` that builds the allowlisted child environment, including the
transient provenance HMAC key and Python import path, so backend-specific launcher, argument, and
environment shaping stay behind the sandbox contract instead of scattering through the proxy.
Backend availability is probed through the same contract: catalog fields expose the selected
execution model, launcher kind, whether that launcher is implemented, runtime policy, child runner
module, OS-enforcement flag, and whether that child module can be resolved before trusted plugins
are registered. The matrix is descriptive, not
aspirational: a future sandbox backend must replace the residual risks with tested OS/container
enforcement evidence instead of merely renaming fields or setting `sandboxed: true`.

Sandbox backend selection is a separate fail-closed contract in `chroniclex.collectors.sandbox`.
The current `python_runtime_guards` backend is available and auditable, but it is explicitly marked
as not OS-enforced. When settings or CLI request `require_os_sandbox`, trusted plugin entry points
remain visible in the catalog but do not register until the selected backend can satisfy
OS/container enforcement. This keeps future platform backends pluggable without letting the current
Python-guarded subprocess silently satisfy a stronger policy.

Collectors may also receive a `progress_sink` through `CollectionContext`. Progress events are intentionally coarse and metadata-only: collector name, stage, visited count, event count, and current path. They are suitable for local UI transparency without requiring collectors to expose file contents or unstable internal traversal details.

Document preview extraction uses the same collector contract but is kept as a separate collector capability from filesystem metadata. `content_preview_bytes=0` produces metadata-only `DocumentObserved` events. Non-zero preview requests are capped per document, sanitized, redacted before storage, and reflected in event metadata/evidence with requested, effective, returned, truncation, redaction counts, the resolved redaction policy, and the exact parser provenance. The redaction policy is intentionally a named built-in contract: `default` preserves existing secret/email safeguards, `strict` adds URL credential/query-value and long opaque-token coverage, and `custom` can select built-in rules without accepting arbitrary regexes. Parser provenance records the built-in parser name/version, format family, extraction strategy, external-dependency flag, and read limits so future semantic indexing can decide whether a preview is safe and reproducible before embedding it. Collector warnings may include paths and parser failures but must not include preview bodies.

Photo metadata extraction is also separated from filesystem metadata. The photo collector supports JPEG, PNG, TIFF, and HEIC/HEIF with built-in bounded parsers: JPEG stops before `SOS` image scan data, PNG stops before `IDAT`, HEIC/HEIF stops before `mdat`, and standalone TIFF reads only whitelisted IFD metadata tags without following strip/tile image-body tags. Each event records parser provenance and read limits. GPS tag presence is safe to record by default, but precise latitude/longitude/altitude values and `Location` graph entities are stored only when the caller explicitly enables geolocation for that run.

## Storage strategy

The first storage layer persists complete event payloads in SQLAlchemy. SQLite is the default because Chronicle X is local-first. The schema uses portable SQLAlchemy types so PostgreSQL support can be introduced without changing the domain schema.

The event payload remains the canonical source of truth. `EventRepository.add_events()` stores the current `LifeEvent.to_dict()` payload, including `schema_version`, while repository read paths normalize legacy payloads through the domain migration boundary before returning domain objects or rebuilding indexes. Normalized graph tables (`entities`, `event_entities`, `event_relationships`, and `event_graph_indexes`) are derived indexes that accelerate entity lookup, entity-to-event browsing, relationship filtering, startup diagnostics, and future analytics without replacing the stored `LifeEvent` JSON. `EventRepository.add_events()` replaces index rows in the same transaction as each canonical event merge, relationship source/target entities are indexed even if a collector omitted them from the direct entity list, and orphaned entity rows are removed after event replacement. `EventRepository.ensure_graph_indexes()` compares indexed event counts plus expected event-entity/relationship row totals and rebuilds the indexes from canonical payloads when an older database or stale index is detected.

Persisted semantic vectors follow the same derived-index rule. `semantic_vector_indexes` rows are keyed by event ID plus a provider/config fingerprint and store only embedding vectors, canonical payload hashes, indexed text hashes, indexed field names, provider metadata, and document-preview gate diagnostics. They do **not** store raw indexed text or document preview bodies. `SemanticVectorIndex` rebuilds missing or stale rows from canonical events, while `EventRepository.add_events()` invalidates vector rows for replaced events so old embeddings cannot masquerade as current evidence. Different embedding providers or index-shaping configs receive distinct index keys rather than mutating an existing row in place.

The local API is repository-backed on startup. `create_app()` resolves `Settings`, creates the SQLite schema if needed, opens an `EventRepository`, and rehydrates the in-memory `EventGraph` from persisted events in chronological order. Collector ingestion writes events to the repository before updating the graph so a failed persistence write cannot leave the API graph claiming events that were not durably recorded.

The local API network boundary is centralized before route registration. `Settings` validates `CHRONICLEX_API_BIND_HOST`, `CHRONICLEX_API_ALLOWED_HOSTS`, and `CHRONICLEX_API_ALLOWED_ORIGINS` as loopback-only values; `configure_local_api_security()` installs a Host-header guard outside CORS so invalid Host headers fail even on preflight requests; and the checked `chroniclex serve-api` launcher passes the normalized loopback bind host to Uvicorn. This preserves the architectural distinction between bind host as the network boundary, Host-header validation as request-shape hardening, and CORS as a browser origin-sharing rule.

Event browsing uses a repository-level `EventQuery` contract for bounded pagination and filters on event type, collector, source URI substring, confidence, and occurred-at range. Keeping this query object in the persistence boundary avoids duplicating filter semantics between API and UI code, and gives future normalized indexes a single mapping point.

Chapter and project-dormancy detection currently read bounded event windows through the same repository query path. Persisted inferred events are idempotent because their stable IDs derive from source event IDs, relevant activity/time bounds, inferred state, and detector configuration. Preview mode returns the same payloads without writing them to the repository or graph.

Timeline analytics also read through the repository query path, but they return a bounded derived response instead of persisting another event. The response preserves event IDs at total, year, and signal levels so the normalized graph indexes can accelerate the same contract later without changing the UI semantics.

Semantic search uses the repository query path to choose a bounded source-event window, then uses the persisted vector index to avoid re-embedding unchanged event text. Health and rebuild operations are explicit through `/search/semantic/index/health`, `/search/semantic/index/rebuild`, `chroniclex semantic-index-health`, and `chroniclex semantic-index-rebuild`. Document previews are included in vectors only after `evaluate_document_preview_gate()` confirms redaction happened before storage, the policy is `default` or `strict`, arbitrary custom regexes were not allowed, parser provenance is complete, and preview byte bounds are valid.

Report generation also uses the repository query path and returns a derived response unless the caller explicitly persists the generated `NarrativeGenerated` event. Persistence is idempotent at the event level because the narrative event carries the generated report payload, source event IDs, citation appendix, omission records, and generator configuration; consumers can inspect or delete it like any other inferred event.

## API strategy

The FastAPI surface is local-client oriented. It should be launched through `chroniclex serve-api` or an explicit loopback Uvicorn bind (`--host 127.0.0.1`); `0.0.0.0`, LAN hosts, public hosts, and wildcard CORS are intentionally rejected by default. The route set is:

- `/health` verifies the local service.
- `/collectors` returns collector capability and safety metadata.
- `/collectors/{collector_name}/collect` runs a built-in or explicitly trusted plugin collector with generic bounded collection controls.
- `/collect/filesystem` performs an explicit local scan.
- `/collect/filesystem/jobs` starts a bounded background scan job for UI progress polling.
- `/collect/filesystem/jobs/{job_id}` returns scan status, current collector, visited path count, emitted event count, warnings, and terminal result metadata.
- `/collect/documents` collects `DocumentObserved` events from explicit PDF, DOCX, PPTX, TXT, and Markdown roots with metadata-only defaults, bounded preview controls, configurable built-in redaction policies, and parser provenance.
- `/collect/photos/exif` collects JPEG/PNG/TIFF/HEIC/HEIF `PhotoCaptured` events from explicit roots with precise geolocation disabled by default.
- `/collect/browser-history/profiles` previews standard browser profile candidates by path, schema family, size, and modified time without reading history rows.
- `/collect/browser-history` collects WebsiteVisited events from explicit Chrome, Edge, Brave, or Firefox profile/history roots with copy-before-read SQLite safety.
- `/events` returns normalized persisted event payloads with bounded pagination.
- `/events/search` returns filtered persisted event pages with `items`, `limit`, `offset`, `total`, and `has_more` metadata.
- `/events/{event_id}` returns one persisted event for evidence inspection.
- `/graph/index/health` reports canonical event counts, indexed-event counts, expected/direct event-entity row counts, expected/actual relationship row counts, and whether the derived indexes are current.
- `/graph/entities` returns normalized entity pages with optional kind filtering and index-health metadata.
- `/graph/entities/{entity_key}/events` returns event pages that directly mention or relationship-touch a normalized entity.
- `/graph/entities/{entity_key}/relationships` returns event-backed relationship rows touching a normalized entity, with optional relationship-type filtering.
- `/infer/chapters` detects `LifeChapterDetected` events from persisted events with configurable source window, density gap, project/topic transition, persistence, and max-chapter controls.
- `/infer/projects/dormancy` detects `ProjectDormancyDetected` events from persisted events with configurable source window, reference time, dormant/possibly-abandoned thresholds, minimum project evidence, confidence floor, persistence, and max-project controls.
- `/analytics/timeline` returns an auditable yearly trend view over persisted events with source event IDs, collector/event-type counts, confidence summaries, top projects, top interests, bounded source windows, and inferred-event exclusion by default.
- `/search/semantic` searches persisted events with a local embedding provider, persisted vector rows, bounded source windows, inferred-event exclusion by default, and document-preview redaction/provenance gates before any preview text enters embeddings.
- `/search/semantic/index/health` reports semantic vector index key, provider/config fingerprint, source/indexable/indexed/missing/stale row counts, preview-gate counts, and whether the derived index is current for the requested source window.
- `/search/semantic/index/rebuild` rebuilds the derived semantic vector rows for a requested source window without changing canonical event payloads.
- `/generate/report` generates citation-backed Markdown from persisted events, optionally persists a `NarrativeGenerated` event, records omissions, excludes inferred events by default, and quotes document previews only after explicit opt-in plus preview-gate success.
- `/graph/summary` returns aggregate graph counts for UI health.

Scan jobs are live local UI state rather than persisted workflow records. Restarting the API loses queued/running job status, but collector events already committed through the repository remain durable and are rehydrated on the next startup.

Desktop clients should call the API rather than importing backend internals. This keeps the Electron app replaceable by a web UI, CLI workflow, or native app.

## Desktop bridge strategy

The Electron renderer runs with `nodeIntegration: false`, `contextIsolation: true`, and a sandboxed preload. These invariants live in `frontend/electron/security.ts` and are tested by `npm run security:electron`. The preload exposes only:

- platform label,
- configured local API base URL after loopback-origin validation,
- a `selectDirectory()` function that invokes a fixed IPC channel.

The main process owns the native directory dialog and returns only the user-selected path. It does not expose filesystem read/write primitives to the renderer. Renderer permission requests are denied by default. Navigation is allowlisted to the exact local Vite origin during development or the packaged `dist` directory in production; denied `http(s)` destinations open externally, while denied `file:` and `javascript:` URLs are not passed to the OS shell. The app document carries a CSP that blocks object/embed content, frames, forms, broad base URIs, and non-loopback API connections.

The desktop evidence view consumes persisted event payloads from the API, keeps event list queries bounded through filter and pagination controls, and displays the source URI, collector, confidence, metadata, entities, relationships, and privacy notes together. The graph index panel consumes the normalized graph endpoints, shows index health, pages entities by kind, and exposes the supporting events/relationships for a selected entity without scanning event JSON in the renderer. The analytics dashboard consumes `/analytics/timeline` and shows yearly project/interest signals only with preserved source-ID counts, collector provenance, and confidence summaries. The semantic search panel consumes `/search/semantic`, exposes query/limit/score/inferred-event/preview controls, and shows result score, collector, source-ID count, indexed fields, and preview-gate reason for each hit. The report generation panel consumes `/generate/report`, renders Markdown as text rather than raw HTML, exposes inference/preview/persistence controls, and shows citations plus omission records beside the prose. Browser history collection has its own approval panel: profile discovery previews only local profile/database metadata, then the user must approve a root before `/collect/browser-history` is called. UI conclusions should never be separated from their supporting event evidence.

## Maintainability boundaries

- Domain code has no FastAPI, SQLAlchemy, or frontend dependency.
- Event schema migration lives in the domain serialization boundary; persistence stores JSON payloads but does not own event-shape upgrades.
- Collectors depend on domain contracts but not persistence.
- Collector plugin discovery depends on Python entry-point metadata and validates trust before import; collectors themselves still satisfy the same protocol and manifest contract as built-ins.
- Ingestion coordinates collectors, graph, and repository.
- Inference consumes persisted/domain events and emits ordinary `LifeEvent` objects without direct collector dependencies.
- API depends on ingestion, inference, analytics, and domain serialization.
- Analytics consumes persisted/domain events and returns derived DTOs without collector, persistence-write, or frontend dependencies.
- Search core consumes persisted/domain events and returns derived DTOs without collector, FastAPI, or frontend dependencies; the vector-index adapter is the narrow SQLAlchemy boundary that writes rebuildable derived rows and never stores raw indexed text.
- Narrative/report generation consumes persisted/domain events and returns deterministic DTOs plus ordinary `LifeEvent` narrative payloads without collector or frontend dependencies.
- Frontend depends on HTTP contracts and shared TypeScript types.

These boundaries prevent collector-specific concerns from leaking into graph algorithms or UI code.
