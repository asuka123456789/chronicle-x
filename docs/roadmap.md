# Chronicle X engineering roadmap

This roadmap captures the follow-up work generated after the first production-foundation slice. It is organized by product risk and long-term maintainability rather than by quickest demo value.

## Current foundation

The repository now has a durable event-first architecture:

- immutable `LifeEvent` domain schema with versioned persisted payloads, evidence, entities, relationships, and confidence,
- plugin-facing collector contracts, built-in registry, and trusted entry-point plugin discovery,
- filesystem, development-source, browser-history, document, and JPEG/PNG/TIFF/HEIC/HEIF photo metadata collectors,
- event graph index plus normalized SQL entity/relationship indexes,
- SQLAlchemy event persistence with Alembic migrations,
- repository-backed FastAPI local API with graph rehydration after restart,
- React/Electron/Tailwind desktop shell with a narrow native directory-picker bridge,
- asynchronous local scan jobs with coarse progress polling and cooperative cancellation,
- browser profile preview and explicit approval before history collection,
- filtered and paginated event browsing backed by repository query metadata,
- configurable document preview redaction policies and parser provenance recorded before any future embedding pipeline consumes previews,
- deterministic life-chapter detection with source event IDs, density/project/topic boundary reasons, and preview/persist controls,
- deterministic project-dormancy detection with source event IDs, recency thresholds, evidence-kind counts, cautious states, confidence, and preview/persist controls,
- personal analytics timeline aggregation with source event IDs, collector provenance, event-type counts, confidence summaries, yearly buckets, and top project/interest signals,
- local semantic search with an embedding provider abstraction, persisted/rebuildable vector indexes, source-ID-preserving results, inferred-event exclusion by default, and document-preview redaction/provenance safety gates,
- deterministic report generation with citation-backed Markdown, omission records, optional `NarrativeGenerated` persistence, inferred-event exclusion by default, and document-preview snippet gates,
- normalized graph browsing endpoints with index-health diagnostics and entity/relationship pagination,
- evidence inspection panels that keep event summaries tied to source evidence,
- a desktop graph index panel that browses entities by kind and keeps entity detail tied to supporting events/relationships,
- a desktop semantic search panel that surfaces result scores, collector provenance, indexed fields, source-ID counts, and preview-gate decisions,
- a desktop report generation panel that renders Markdown as text and keeps citations/omissions next to generated prose,
- a Windows source-tree desktop preview launcher, packaged technical-preview folder generator, release manifest, and packaged artifact structure plus static security, launcher/backend, and opt-in produced-EXE rendered-readiness smoke test that starts a loopback API without pretending to be a consumer installer,
- a runtime data directory contract that keeps default databases and logs under per-user application data instead of the repository checkout,
- a tested Electron backend-bootstrap contract with external-preview mode and opt-in managed-backend launch specs for future packaged builds,
- backend tests, linting, type checking, frontend type/build gates, Windows packaged-preview smoke in CI, Docker, CI, docs, examples, and benchmark harness.

## Recently resolved

1. **Persistent API repository and graph rehydration.**
   - API startup now resolves `Settings`, creates the SQLite schema, opens an `EventRepository`, and rehydrates the in-memory graph from persisted events.
   - Collector ingestion persists events before graph indexing, avoiding divergence where the API reports non-durable events.
   - `/health` reports persisted event count and `/events` reads from the repository with bounded pagination.
   - Acceptance evidence: `test_api_rehydrates_graph_from_persisted_events_after_restart` proves events collected before app recreation remain visible through `/health`, `/graph/summary`, and `/events`.

2. **Native root selection and transparent scan jobs.**
   - The Electron renderer keeps `nodeIntegration: false`, `contextIsolation: true`, and a sandboxed preload that exposes only platform, API base URL, and a fixed `selectDirectory()` IPC call.
   - The backend exposes `POST /collect/filesystem/jobs`, `GET /collect/filesystem/jobs/{job_id}`, and `DELETE /collect/filesystem/jobs/{job_id}` for bounded in-process scan jobs.
   - Filesystem and development collectors emit metadata-only progress counters and honor cooperative cancellation checks.
   - Acceptance evidence: API, collector, and scan-job tests cover progress, completion, queued-job cancellation, collector cancellation, thread-safe graph reads/writes, and cross-thread SQLite sessions.

3. **Evidence inspection for persisted events.**
   - `/events/{event_id}` returns one normalized event for detail views.
   - The desktop shell lists recent persisted events and shows source URI, collector, evidence confidence, event confidence, metadata, entities, relationships, and privacy notes in one inspection surface.
   - Acceptance evidence: API tests cover event detail retrieval and 404 behavior; frontend lint/typecheck/build prove the typed evidence view compiles.

4. **Browser history collection with live-profile safety.**
   - The `browser_history` collector accepts explicit Chrome, Edge, Brave, and Firefox profile/history roots.
   - SQLite history databases are copied to temporary files before being opened read-only, so active browser profiles are not queried directly.
   - `WebsiteVisited` events include URL, title, domain, browser, profile, visit count, source evidence, and `copied_before_read` safety metadata.
   - Acceptance evidence: tests cover Chromium and Firefox schema reads, standard profile discovery, root deduplication, copy-failure warnings, invalid database warnings, API ingestion, and cooperative cancellation.

5. **Document metadata/content-preview collection with leakage controls.**
   - The `documents` collector scans explicit PDF, DOCX, PPTX, TXT, and Markdown roots.
   - Document collection is separate from filesystem metadata scanning and defaults to metadata-only mode.
   - Non-zero preview requests are capped at 8 KiB per document and recorded with requested, effective, returned, truncation, and redaction counts.
   - Redaction is resolved from a named policy before preview storage: `default`, `strict`, or `custom` with selected built-in rules.
   - The default policy redacts high-risk fragments such as private keys, bearer/JWT tokens, secret assignments, and email addresses.
   - The strict policy additionally redacts URL credentials, sensitive URL query values, and long opaque tokens.
   - Custom policies can select built-in rules but cannot provide arbitrary regexes.
   - Events record the resolved `content_preview_redaction_policy`, redaction kinds, parser provenance, preview parser alias, parser version, extraction strategy, external dependency flag, and read limits in metadata/evidence.
   - TXT/Markdown previews use bounded byte reads; DOCX/PPTX previews use bounded OpenXML ZIP part inspection; PDF previews use bounded best-effort parsing without external parsers.
   - Warnings carry paths and parser failures but never document body text.
   - Acceptance evidence: tests cover metadata-only defaults, bounded previews, default/strict/custom redaction policy behavior, policy validation, parser provenance across metadata-only/plain/OpenXML/PDF paths, warning/body separation, DOCX/PPTX/PDF preview extraction, max-document controls, API ingestion, CLI output, and cooperative cancellation.

6. **Photo metadata collection with opt-in geolocation.**
   - The `photo_exif` collector scans explicit JPEG, PNG, TIFF, and HEIC/HEIF roots and emits `PhotoCaptured` events.
   - JPEG metadata segments are read without reading image scan/pixel data; PNG stops before `IDAT`; HEIC/HEIF stops before `mdat`; TIFF reads whitelisted IFD metadata without strip/tile bodies.
   - Parser provenance and read limits are recorded for every photo event.
   - Camera make/model, lens, orientation, dimensions, timezone-qualified capture time, and GPS presence are normalized when present.
   - Precise GPS coordinates and `Location` entities are omitted by default and stored only when geolocation is explicitly opted in.
   - Acceptance evidence: tests cover GPS redaction by default, opt-in coordinate inclusion, PNG EXIF parsing, standalone TIFF parsing, synthetic HEIC/HEIF dimensions before `mdat`, invalid JPEG/PNG/TIFF/HEIC warnings without image-byte leakage, supported extension reporting, max-photo controls, API ingestion, CLI output, and cooperative cancellation.

7. **Event browsing filters and pagination controls.**
   - The repository exposes a durable `EventQuery` contract for bounded ordering, pagination, event type, collector, source URI substring, confidence, and occurred-at range filters.
   - `/events/search` returns filtered event pages with `items`, `limit`, `offset`, `total`, and `has_more` metadata while preserving `/events` as a compatibility list endpoint.
   - The desktop event browser now has user-facing filter controls, timezone-aware date inputs, clear/apply actions, total counts, and previous/next pagination.
   - Acceptance evidence: repository and API tests cover filter behavior, count metadata, pagination, and timezone validation; frontend lint/typecheck/build gates cover the typed UI contract.

8. **Browser history UI flow with explicit profile approval.**
   - `/collect/browser-history/profiles` previews standard Chrome, Edge, Brave, and Firefox profile candidates by profile path, history database path, schema family, size, and modified time without reading history rows.
   - The desktop shell now has a dedicated browser history panel for standard profile discovery, native/manual profile root selection, max-events-per-profile limits, and explicit approval before collection.
   - Collection still calls the existing copy-before-read browser history collector and refreshes the durable event browser after successful ingestion.
   - Acceptance evidence: API tests cover safe profile preview without collecting events; frontend lint/typecheck/build gates cover the approval UI and client contract.

9. **Deterministic chapter detection over persisted events.**
   - `ChapterDetector` segments repository events into `LifeChapterDetected` events using event-density drops, explicit time gaps, project transitions, and topic transitions.
   - Inferred chapters preserve source event IDs, start/end timestamps, source event counts/types, dominant collectors, primary projects/topics, boundary reasons, detector configuration, and confidence.
   - `/infer/chapters` can preview or persist chapter events; the CLI exposes `detect-chapters --no-persist` for local database inspection.
   - The detector ignores prior chapter/project-dormancy/narrative events so repeated runs do not recursively inflate evidence.
   - Acceptance evidence: unit tests cover density/project segmentation, evidence preservation, recursion avoidance, CLI preview, and API preview/persistence; full verification covers lint, mypy, backend tests, and frontend build gates.

10. **Project cemetery inference with evidence and confidence.**
   - `ProjectDormancyDetector` groups persisted project entities, explicit project-linked browser evidence, and path-backed repository/file/document evidence into `ProjectDormancyDetected` events using user-overridable recency thresholds.
   - Inferred project states preserve source event IDs, first/latest activity timestamps, dormant/possibly-abandoned threshold dates, source event counts/types, dominant collectors, evidence-kind counts, match reasons, detector configuration, cautious `dormant`/`possibly_abandoned` states, and confidence.
   - `/infer/projects/dormancy` can preview or persist project-state events; the CLI exposes `detect-project-dormancy --no-persist` for local database inspection.
   - The detector ignores prior inferred chapter/project-dormancy/narrative events so repeated runs do not recursively inflate evidence or make abandoned-project claims from its own outputs.
   - Acceptance evidence: unit tests cover recent-activity exclusion, path-backed file/document evidence, evidence preservation, recursion avoidance, CLI preview, and API preview/persistence; full verification covers lint, mypy, backend tests, and frontend build gates.

11. **Personal analytics dashboard and yearly interest timelines.**
   - `TimelineAnalyticsService` aggregates persisted events into yearly trend buckets without reading new local artifacts or storing another inferred event.
   - `/analytics/timeline` returns totals, year buckets, top project signals, top interest signals, collector counts, event-type counts, first/last timestamps, average confidence, source event IDs, warnings, and analytics version metadata.
   - The service excludes inferred chapter/project-dormancy/narrative events by default while allowing an explicit include-inferred request for audits.
   - The desktop shell now renders a personal analytics timeline dashboard and refreshes it after filesystem or browser-history collection.
   - Acceptance evidence: backend tests cover aggregation, inferred-event exclusion/inclusion, source-ID preservation, and API response shape; frontend lint/typecheck/build gates cover the typed dashboard contract.

12. **Local semantic search with preview safety gates.**
   - `SemanticSearchService` owns the provider/result DTO contract, and `SemanticVectorIndex` backs API/CLI searches with persisted derived vector rows.
   - The built-in provider is a deterministic no-dependency local hashing embedder, so the search path does not upload text or add a package/runtime dependency.
   - `/search/semantic` and `chroniclex semantic-search` expose query, limit, score threshold, source-window, inferred-event, document-preview controls, and vector-index diagnostics.
   - `/search/semantic/index/health`, `/search/semantic/index/rebuild`, `chroniclex semantic-index-health`, and `chroniclex semantic-index-rebuild` expose maintenance operations for derived vector rows.
   - Inferred chapter/project-dormancy/narrative events are excluded by default to avoid searching recursively over derived conclusions.
   - Document previews are embedded only when redaction happened before storage, policy metadata is `default` or `strict`, arbitrary custom regexes were disabled, parser provenance is complete, and preview byte bounds are valid.
   - Results preserve hit event IDs, `source_event_ids`, collector/source confidence, event confidence, indexed fields, provider metadata, score, and preview-gate decision details.
   - The desktop shell now has a semantic search panel for query input, threshold controls, local-provider diagnostics, result cards, source-ID counts, indexed fields, and preview-gate status/reason.
   - Acceptance evidence: backend tests cover safe/unsafe preview gates, inferred-event defaults, persisted vector rows without raw preview text, provider/config index identity, event-replacement invalidation, API health/rebuild shape, and CLI JSON output; frontend lint/typecheck/build gates cover the typed search UI contract.

13. **Documentary/report generation with source citations.**
   - `ReportGenerator` deterministically renders Markdown from persisted `LifeEvent` payloads without reading new local artifacts or calling a remote model.
   - Generated prose uses explicit citation keys such as `[E1]`, and the response includes a citation appendix with event IDs, source URIs, source/event confidence, referenced fields, and source event IDs.
   - `/generate/report` and `chroniclex generate-report` expose title, source-window, citation, timeline, inferred-event, preview-snippet, and persistence controls.
   - Inferred chapter/project-dormancy/narrative events are excluded by default to avoid recursive evidence inflation.
   - Document preview bodies are omitted by default. Bounded snippets are quoted only when explicitly enabled and the redaction/provenance/byte gate passes.
   - Privacy and boundedness decisions are recorded as omission records, and optional persistence stores an inspectable `NarrativeGenerated` event.
   - The desktop shell now has a report generation panel with local-only controls, Markdown preview, citation cards, omission cards, and persisted-event refresh.
   - Acceptance evidence: backend tests cover citation preservation, unsafe preview omission, safe gated snippet inclusion, API preview/non-persistence, and CLI persistence; frontend lint/typecheck/build gates cover the typed report UI contract.

14. **Normalized graph/entity indexes.**
   - Canonical `events.payload` JSON remains the source of truth; `entities`, `event_entities`, `event_relationships`, and `event_graph_indexes` are rebuildable indexes.
   - Repository writes replace graph index rows transactionally with canonical event merges, include relationship source/target entities, and delete orphaned entity rows after event replacement.
   - Startup backfill compares indexed event counts plus expected direct event-entity and relationship row totals before rehydrating the in-memory graph.
   - `/graph/index/health`, `/graph/entities`, `/graph/entities/{entity_key}/events`, and `/graph/entities/{entity_key}/relationships` expose indexed graph browsing without scanning event JSON in API clients.
   - The desktop shell now includes a graph index panel with index health, entity-kind filtering, entity pagination, and supporting event/relationship evidence for the selected entity.
   - Acceptance evidence: repository tests cover normalized write/read, relationship-only entity indexing, stale-row replacement, orphan cleanup, and backfill; API tests cover graph health, entity pages, entity event/relationship pages, encoded keys, 404/422 behavior; frontend lint/typecheck/build gates cover the typed graph UI contract.

15. **Persisted semantic vector indexes.**
   - Canonical `events.payload` JSON remains the source of truth; `semantic_vector_indexes` is a rebuildable derived index keyed by event ID plus provider/config fingerprint.
   - Rows store provider/search metadata, canonical payload hashes, indexed text hashes, indexed field names, preview-gate diagnostics, and vectors, but never raw indexed text or document preview bodies.
   - API and CLI semantic searches automatically rebuild missing/stale rows for the requested event window, while explicit health/rebuild surfaces make index state inspectable.
   - Repository event replacement invalidates semantic vector rows for the replaced event so stale embeddings cannot survive canonical payload changes.
   - Acceptance evidence: semantic-search tests cover safe preview embedding without raw text persistence, unsafe preview rejection without preview leakage, provider/config identity separation, replacement invalidation, API health/rebuild, CLI health/rebuild, and existing API/CLI search compatibility.

16. **Event schema versioning and payload migration adapters.**
   - Current `LifeEvent.to_dict()` writes explicit `schema_version: 1` payloads while keeping the immutable dataclass focused on the domain model.
   - Legacy unversioned payloads are treated as v0 and migrated through `normalize_life_event_payload()` before domain construction, repository reads, graph-index rebuilds, API responses, semantic indexing, analytics, or reports consume them.
   - Migration adapters deep-copy payloads, fill current optional containers and evidence defaults, and reject unsupported future or non-integer versions instead of silently misreading evidence.
   - Acceptance evidence: event-schema tests cover v1 round trips, v0 migration without input mutation, future-version rejection, and invalid-version rejection; repository/API tests cover legacy row reads, current-version persistence, and graph-index backfill from migrated payloads.

17. **Trusted collector package discovery and run controls.**
   - Built-in and installed collector plugin cataloging now flows through one registry builder.
   - Python entry points in `chroniclex.collectors` are enumerated from package metadata without importing untrusted code.
   - Plugins load only when explicitly trusted by entry-point name or `package:name`, and disabled plugins do not register even when trusted.
   - `/collectors` and `chroniclex collectors` expose origin, trust/enabled state, load status/errors, package/entry-point metadata, capabilities, and safety notes for permission preview.
   - `POST /collectors/{collector_name}/collect` and `chroniclex scan-collector` run built-in or trusted plugin collectors through the same explicit-root `CollectionContext`.
   - Acceptance evidence: collector-discovery tests prove untrusted plugins are listed without import, trusted plugins load and run, disabled plugins do not register, API catalog/run persists plugin events, and CLI catalog/run emits plugin events.

18. **Signed collector provenance and subprocess execution boundary.**
   - Trusted plugin execution now requires a signed `.chroniclex-plugin.json` sidecar plus `CHRONICLEX_COLLECTOR_PLUGIN_PROVENANCE_KEY`; trust-list membership alone is not sufficient to register a plugin.
   - The main process verifies entry-point group/name/value, package metadata when available, collector manifest preview fields, entry-module SHA-256, the signed package-file SHA-256 manifest, and schema v3 local publisher/distribution statements plus installed distribution metadata fingerprints without importing plugin modules or parent packages.
   - The registry stores an `IsolatedCollectorProxy`; actual plugin code imports only in a child Python process that repeats provenance/source-hash verification and checks the runtime `CollectorManifest` against the signed manifest.
   - `/collectors`, `chroniclex collectors`, and the desktop collector panel expose `execution_model`, `sandboxed: false`, host-access diagnostics, runtime-policy diagnostics, provenance scope, signed package-file count, aggregate package-manifest SHA-256, distribution metadata SHA-256, and schema v3 publisher/distribution provenance diagnostics with negative external-trust flags so subprocess isolation is not mistaken for an OS sandbox, registry attestation, or entry-module-only check.
   - Runtime policy names, catalog fields, and Python guard enforcement are centralized behind `CollectorRuntimePolicy`, so API/CLI/UI diagnostics are derived from the same contract that the child process applies.
   - During plugin `collect()`, the child process applies Python runtime guards that constrain common file APIs to explicit roots plus signed package files, deny socket creation, and deny common subprocess launch APIs.
   - Acceptance evidence: collector-discovery tests cover unsigned/trusted failure, trusted signed API/CLI execution, disabled plugins, dotted-module parent-package non-import in the main process, schema v2 compatibility, schema v2 publisher-field confusion rejection, schema v3 publisher/distribution catalog fields, signed distribution mismatch rejection, distribution metadata fingerprint mismatch rejection, publisher-field signature tamper rejection, child-side HMAC-key environment removal before plugin import, child-side entry-module/provenance/helper-file/package-init/distribution-metadata tamper rejection before import, runtime manifest mismatch rejection, explicit-root file access, out-of-root file rejection, network rejection, and subprocess rejection.

19. **Local API binding and CORS policy.**
   - `Settings` now validates local API bind hosts, Host-header allowlists, and CORS origins as loopback-only values, including bracketed IPv6 loopback origins where applicable.
   - `create_app()` installs local Host-header enforcement outside CORS, so invalid Host headers are rejected before route handlers or browser preflight responses can expose local API metadata.
   - `chroniclex serve-api` and the backend Docker default bind Uvicorn to `127.0.0.1`; non-loopback bind-host attempts fail closed.
   - Acceptance evidence: API tests cover allowed/rejected Host headers, bad Host rejection before CORS preflight, allowed loopback CORS origins, rejected non-loopback origins, settings normalization/rejection, and CLI loopback bind-host enforcement.

20. **Electron shell security contract checks.**
   - Electron renderer isolation, preload channel scope, denied permission requests, loopback-only API base URL resolution, exact-origin development navigation, packaged `dist`-only file navigation, external-navigation filtering, and CSP directives are centralized in `frontend/electron/security.ts` plus `frontend/tests/electron-security.test.mjs`.
   - `CHRONICLEX_API_BASE_URL` now fails closed for public/LAN hosts, path/query/fragment values, credentials, and non-HTTP schemes instead of exposing arbitrary origins through preload.
   - Main-process navigation no longer uses string-prefix matching for the Vite dev server and no longer passes denied `file:` or `javascript:` URLs to `shell.openExternal()`.
   - Acceptance evidence: `npm run security:electron` is part of `scripts/verify.ps1` and asserts `nodeIntegration: false`, `contextIsolation: true`, sandboxed preload, fixed directory-picker IPC channel, denied permissions, restricted navigation, CSP, and loopback API origins.

21. **Source-tree desktop technical preview launcher.**
   - `scripts/start-desktop-preview.ps1` gives Windows technical testers one command to start the checked loopback API and Electron development shell after dependencies are installed.
   - The launcher validates loopback host/port input, supports temporary loopback port selection for smoke tests, reuses an already healthy local API when present, writes backend stdout/stderr under the Chronicle X per-user data root, sets `CHRONICLEX_API_BASE_URL` for Electron, and stops only the API process it started.
   - Acceptance evidence: `scripts/verify.ps1` runs the launcher in `-DryRun` mode for command/path validation and `-SmokeTest -ApiPort 0` mode to prove the API can start, answer `/health`, and clean up without opening Electron during verification.

22. **Runtime data directories are explicit before packaging.**
   - Backend settings now resolve the default SQLite database through `CHRONICLEX_DB`, then `CHRONICLEX_HOME`, then platform per-user data directories documented in `docs/distribution.md`.
   - The Windows preview launcher follows the same runtime data contract by default and exposes `-DataRoot` for isolated previews and release smoke tests.
   - Acceptance evidence: runtime-path tests lock environment precedence and platform directory selection; `scripts/verify.ps1` smoke-tests the launcher against an isolated temporary data root.

23. **Electron backend bootstrap contract is explicit.**
   - Electron now defaults to external-backend mode for the source-tree preview, while an opt-in `CHRONICLEX_DESKTOP_BACKEND_MODE=managed` path builds a launch spec for future packaged backend startup.
   - Managed specs preserve loopback-only API origins, per-user runtime data roots, child environment shaping, stdout/stderr log locations, readiness timeouts, and shutdown cleanup instead of leaving those decisions to ad-hoc packaging scripts.
   - Acceptance evidence: Electron security tests cover default external mode, managed launch arguments/environment/logs, IPv6 host normalization, invalid mode rejection, HTTPS/missing-port rejection, and readiness-timeout validation; GitHub Actions now runs frontend lint and Electron security-contract tests.

24. **Collector runtime capability matrix and sandbox upgrade contract.**
   - `CollectorRuntimePolicy` now carries a catalog-visible capability profile instead of only a runtime-policy name, host-access summary, and `sandboxed` flag.
   - Built-in and guarded plugin catalog entries expose allowed path scopes, denied operations, filesystem/network/subprocess/import/integrity/identity/environment boundaries, bypass resistance, residual risks, and sandbox upgrade requirements in API, CLI, and desktop surfaces.
   - Guarded plugin entries continue to report `sandboxed: false`, same-OS-user host access, Python-runtime-guard bypass risks, and local-sidecar-only publisher/distribution trust so current controls cannot be mistaken for OS/container confinement or external registry attestation.
   - Acceptance evidence: runtime-policy tests lock the full catalog contract; collector-discovery tests assert trusted, disabled/unloaded, API, CLI, and built-in catalog entries expose the capability matrix without overclaiming sandbox or external publisher trust.

25. **Isolated collector child environment minimization.**
   - Guarded plugin subprocesses now receive an allowlisted runtime environment rather than the parent desktop process's complete environment, preventing unrelated host environment secrets from being inherited by trusted plugin code.
   - The provenance HMAC key remains a transient child-only bootstrap value and is removed before plugin import; the capability matrix exposes the environment boundary so API, CLI, and desktop diagnostics match the runtime behavior.
   - Acceptance evidence: collector-discovery tests assert arbitrary parent environment secrets are omitted from both plugin import and `collect()`, while the child still receives Python import paths and the transient provenance key needed for child-side revalidation.

26. **Collector sandbox backend selection and fail-closed requirement gate.**
   - Sandbox backend selection now lives behind `chroniclex.collectors.sandbox` instead of being implicit in plugin discovery.
   - API, CLI, and desktop collector catalogs expose `sandbox_backend`, backend availability, OS-enforcement status, whether OS sandboxing is required, and the failure reason when a trusted plugin cannot satisfy that requirement.
   - `CHRONICLEX_COLLECTOR_PLUGIN_REQUIRE_OS_SANDBOX=true` and CLI `--require-os-sandbox` leave trusted plugins catalog-visible but unloaded when the selected backend is only Python runtime guards.
   - Acceptance evidence: collector-discovery tests prove the default `python_runtime_guards` backend cannot satisfy OS/container sandbox requirements, CLI catalog output reports the fail-closed sandbox gate, unknown backend names are rejected, and settings parse the sandbox requirement from environment.

27. **Collector runtime policy handoff is explicit across the sandbox boundary.**
   - Runtime policy selection now has a fail-closed resolver and is passed from the selected sandbox backend into `IsolatedCollectorProxy`, then through the child runner CLI before enforcement.
   - The isolated child resolves the requested policy before plugin import, so future backend additions cannot show one runtime policy in the catalog while executing another.
   - Acceptance evidence: runtime-policy tests lock explicit resolution and unknown-policy rejection; collector-discovery tests assert trusted plugin proxies receive the Python-guard policy selected by the backend and that child execution rejects unknown runtime policies before import.

28. **Collector sandbox backends own child launch command construction.**
   - `CollectorSandboxBackend` now produces a `CollectorSandboxLaunchSpec` that names the backend, execution model, launcher kind, runtime policy, OS-enforcement status, and child runner arguments.
   - `CollectorSandboxLaunchSpec` turns a verified `CollectorSandboxPluginLaunchRequest` into an immutable `CollectorSandboxCommandSpec`, so the full child command is backend-owned rather than reconstructed in `IsolatedCollectorProxy`.
   - Acceptance evidence: sandbox tests lock the Python-guard backend launch spec and full argv; collector-discovery tests capture the isolated child command and prove the proxy executes the command spec while the child environment remains allowlisted.

29. **Collector sandbox backends own child environment shaping.**
   - `CollectorSandboxEnvironmentSpec` centralizes the allowlisted parent environment keys, transient provenance-key environment name, Python UTF-8 default, and Python import path merge used by trusted plugin subprocesses.
   - `CollectorSandboxLaunchSpec` now builds both child arguments and the child environment, leaving `isolated.py` with a compatibility wrapper rather than an independent allowlist implementation.
   - Acceptance evidence: sandbox tests assert the environment spec excludes unrelated host secrets while preserving Python runtime paths and the transient provenance key; collector-discovery tests still capture isolated launch envs through the proxy path.

30. **Collector sandbox backend availability has probe evidence.**
   - Backend availability now resolves through `CollectorSandboxAvailabilityStatus` instead of only a stored boolean.
   - The selected backend records catalog-visible evidence for execution model, launcher kind, launcher implementation support, runtime policy, child runner module, OS-enforcement flag, and child-module resolution before trusted plugins register.
   - Acceptance evidence: sandbox tests prove the Python-guard backend reports positive child-module probe evidence and that missing child-runner modules fail closed; collector-discovery/API/UI surfaces include `sandbox_backend_availability_evidence`.

## Architectural weaknesses to resolve

1. **OS-level collector sandboxing is not implemented.**
   - Signed provenance, subprocess execution, and Python runtime guards are implemented, but trusted plugins still run with the same OS user privileges as Chronicle X.
   - The current provenance scope covers package files under the plugin package root and catches helper-module/package-init/distribution-metadata tampering. Schema v3 also records local HMAC-signed publisher/distribution statements that are auditable in the catalog with `external_verification: "none"`, `publisher_identity_verified: false`, and `external_registry_verified: false`. The runtime capability matrix, minimized child environment, and sandbox backend gate make Python-guard boundaries plus residual risks visible, but this is still local sidecar integrity plus Python monkeypatching and process-environment hardening rather than external publisher/registry trust or OS/container capability confinement.
   - Add process/container or platform-native permission enforcement and an external publisher trust model before encouraging arbitrary third-party collectors.
   - Future sandbox acceptance evidence: OS/container-sandboxed collectors have bounded filesystem/API capabilities enforced outside Python monkeypatches, package-manifest verification remains enforced, publisher/distribution provenance remains auditable, and failures are reported without compromising the host process.

## UX weaknesses to resolve

1. **Long scans still rely on polling.**
   - Current job progress is intentionally coarse and polled by the desktop client.
   - Evaluate SSE/WebSocket updates only after measuring polling overhead on large local scans.
   - Acceptance evidence: benchmarked large scans remain responsive, or a streaming transport is added with reconnect behavior and tests.

## Performance bottlenecks to investigate

1. **Filesystem traversal is single-threaded.**
   - Benchmark against synthetic 10k/100k file trees before optimizing.
   - If needed, add bounded producer/consumer traversal while preserving deterministic output.

2. **Graph rehydration can become a startup bottleneck.**
   - Normalized graph indexes avoid JSON scans for browsing, but the in-memory `EventGraph` is still fully rehydrated on API startup.
   - Acceptance evidence: startup time and incremental scan time are measured in benchmark output before adding lazy graph loading or partial graph hydration.

3. **Large JSON payload queries will eventually degrade.**
   - Event type, time range, entity key, relationship type, and semantic vectors are indexed, but analytics still build derived views from event payload windows and semantic search still reconstructs transient index documents to verify staleness/safety.
   - Acceptance evidence: large-window analytics/search benchmarks identify which payload fields need additional projected columns, materialized summaries, or vector-index manifest optimizations.

## Security and privacy risks to resolve

1. **Browser history expansion must preserve live-profile safety.**
   - Copy-before-read and per-browser profile detection are implemented for URL history metadata.
   - Future expansion must not read cookies, sessions, passwords, cache bodies, or active SQLite handles.
   - Acceptance evidence: tests for each added browser/profile schema prove copy-before-read remains mandatory and lock/copy failures produce warnings.

2. **Future embedding providers must preserve preview leakage controls.**
   - Bounded previews, configurable built-in redaction policies, parser provenance, warning/body separation, semantic-search preview gates, and persisted vector rows that omit raw indexed text are implemented for initial formats.
   - Any future ONNX, llama.cpp, or remote-sync-adjacent embedding path must keep the same gate contract and prove preview bodies cannot leak into logs, vector-index rows, or analytics summaries.
   - Acceptance evidence: tests prove every provider path checks redaction policy/provenance before embedding and persisted rows/logs remain preview-free.

3. **Future photo metadata expansion must preserve geolocation and image-body boundaries.**
   - JPEG/PNG/TIFF/HEIC/HEIF support now records GPS presence but withholds precise coordinates unless opted in.
   - Future maker-note, thumbnail, RAW, or sidecar support must not expose location-like metadata or image bytes without explicit capability review and parser-provenance updates.
   - Acceptance evidence: tests prove each photo parser stores precise location only when geolocation is enabled and stops before its declared image-body boundary.

4. **Future narrative expansion must preserve the report citation boundary.**
   - Initial deterministic report generation cites source events, records omissions, and gates preview snippets.
   - Any future LLM, richer documentary, export, or remote-sync-adjacent narrative path must preserve source IDs, confidence, omission records, generator configuration, and preview gates rather than summarizing from raw artifacts.
   - Acceptance evidence: tests prove every narrative/export path cites source events, respects document preview redaction provenance, and exposes confidence plus omission controls.

5. **Future packaged Electron distribution hardening remains incomplete.**
   - Renderer isolation, denied permissions, CSP, preload bridge scope, loopback API URL validation, navigation invariants, source-tree API startup smoke tests, packaged static security assertions, release manifest metadata/hashes, Windows CI packaged smoke, and opt-in produced-EXE rendered-readiness smoke now have automated checks.
   - A source-tree technical preview launcher, runtime data directory contract, packaged technical-preview folder generator, release manifest, packaged artifact structure plus static security, launcher/backend, and produced-EXE rendered-readiness smoke test with concrete DOM probes, and managed-backend bootstrap contract exist for Windows testers, but future packaged installers still need signing/notarization, update-channel integrity, backend runtime bundling, deeper packaged Electron UI interaction automation, and release-build smoke tests that run against the actual packaged UI artifact rather than only source/build outputs.
   - Acceptance evidence: packaged artifacts are signed where applicable, update metadata is verified before install, packaged startup preserves the tested local API and navigation boundaries, static package checks fail on CSP/preload/main/security/backend/readiness regressions, produced-EXE readiness fails fast, and UI release smoke tests fail on any runtime renderer/preload broadening.

## Missing feature sequence

1. Implement an OS/container collector sandbox backend against the runtime capability matrix, then add external publisher/registry trust before broad third-party collector distribution.
2. Rich export formats for citation-backed reports after the deterministic Markdown contract stays stable.

## Next highest-value task

Implement one OS/container collector sandbox backend against the runtime capability matrix, preserving package-file and local publisher/distribution provenance checks while replacing Python-only residual risks with enforceable platform evidence.
