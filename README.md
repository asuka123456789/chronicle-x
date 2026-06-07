# Chronicle X

Chronicle X is a local-first platform for reconstructing a person's digital life from local artifacts. It turns files, projects, documents, browser traces, photos, and development activity into an explainable event graph that can power personal analytics, documentary-style narratives, semantic memory search, and a privacy-preserving digital twin.

This repository is being built as a durable open-source product foundation rather than a demo. The first implementation slice establishes the contracts that later collectors, graph algorithms, AI-assisted summarizers, and visual clients can evolve around without rewrites.

## Current product foundation

- Python backend package with immutable versioned event payloads, evidence tracking, confidence scoring, thread-safe in-memory event graph, built-in collectors plus trusted entry-point plugin discovery, filesystem collector, development-source collector, copy-before-read browser-history collector, bounded document-preview collector with configurable built-in redaction policies and parser provenance, opt-in photo geolocation metadata collector for JPEG/PNG/TIFF/HEIC/HEIF, deterministic life-chapter and project-dormancy detectors, auditable yearly timeline analytics, local semantic search backed by rebuildable persisted vector indexes and document-preview safety gates, deterministic citation-backed report generation, SQLAlchemy persistence with normalized graph/entity indexes, and repository-backed FastAPI API surface.
- React + TypeScript + Electron + Tailwind application shell with native directory selection, scan progress polling, cooperative cancellation, browser profile approval before history collection, personal analytics timeline dashboard, local semantic search, normalized graph index browsing, citation-backed report generation, filtered/paginated event browsing, and evidence inspection for a local desktop product experience.
- Architecture, collector, privacy, benchmark, and example documentation.
- Automated backend tests, backend lint/typecheck, frontend lint/typecheck/build gates, Docker assets, and CI workflow.

## Repository layout

```text
backend/src/chroniclex/     Python backend domain, collectors, persistence, API, CLI
backend/tests/              Backend regression tests
frontend/                   React/Electron/Tailwind desktop shell
docs/                       Architecture and operating documentation
benchmarks/                 Repeatable performance harnesses
.github/workflows/          CI gates
.omx/                       Autonomous planning and execution state
```

## Backend quick start

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python -m pytest
python -m chroniclex.cli scan-files --root .
python -m chroniclex.cli scan-documents --root . --content-preview-bytes 512
python -m chroniclex.cli scan-documents --root . --content-preview-bytes 512 --redaction-policy strict
python -m chroniclex.cli scan-photos --root .
python -m chroniclex.cli collectors
python -m chroniclex.cli scan-collector filesystem --root .
python -m chroniclex.cli detect-chapters --database .chroniclex/chroniclex.sqlite3 --no-persist
python -m chroniclex.cli detect-project-dormancy --database .chroniclex/chroniclex.sqlite3 --no-persist
python -m chroniclex.cli semantic-search --database .chroniclex/chroniclex.sqlite3 --query "project recall"
python -m chroniclex.cli semantic-index-health --database .chroniclex/chroniclex.sqlite3
python -m chroniclex.cli semantic-index-rebuild --database .chroniclex/chroniclex.sqlite3
python -m chroniclex.cli generate-report --database .chroniclex/chroniclex.sqlite3 --title "Local evidence report"
uvicorn chroniclex.api.main:app --reload
```

The collectors read local metadata by default and do not upload data. Persisted `LifeEvent` payloads include an explicit `schema_version`; old unversioned v0 rows are migrated through a tested local adapter at read time, while future unsupported versions are rejected rather than silently misread. Installed collector plugins are enumerated from Python entry-point metadata without importing untrusted code; trusted plugins also require a signed `.chroniclex-plugin.json` provenance sidecar, the `CHRONICLEX_COLLECTOR_PLUGIN_PROVENANCE_KEY` HMAC key, package-file SHA-256 verification, schema v3 local publisher/distribution statements when present, and isolated-subprocess execution with child-side revalidation before any plugin import. `CHRONICLEX_DISABLED_COLLECTOR_PLUGINS`/`--disable` prevents a trusted plugin from registering. This plugin boundary is not an OS sandbox: catalog fields expose `sandboxed: false`, same-user OS access with Python runtime guards, the current provenance scope of package-file hashes or package hashes plus local publisher/distribution statements, the signed package-file count, publisher/distribution provenance diagnostics including negative external-trust flags, and an aggregate package-manifest SHA-256 fingerprint. The child removes the HMAC key from its environment before plugin import, but this remains a local symmetric-key approval mechanism rather than a protected publisher identity boundary. During plugin `collect()`, common file APIs are guarded to explicit roots plus signed plugin package files, socket creation is denied, and common subprocess launch APIs are denied; native/captured-callable/lower-level OS bypasses remain outside that Python guard contract. Document content previews are disabled unless explicitly requested with a byte limit, capped per document, redacted before storage with a recorded `default`, `strict`, or selected built-in `custom` policy, and tagged with parser provenance for downstream embedding safeguards. Photo metadata collection supports JPEG, PNG, TIFF, and HEIC/HEIF through bounded built-in parsers that record provenance/read limits and stop before image bodies (`SOS`, `IDAT`, `mdat`, or TIFF strip/tile data). Photo GPS coordinates are omitted unless explicitly requested with `--include-geolocation` or the API equivalent. Chapter detection runs over already persisted events, stores source event IDs and deterministic boundary reasons (`time_gap`, `density_drop`, `project_transition`, `topic_transition`), and can be previewed without persistence. Project dormancy detection also reads only persisted events, records project source event IDs, latest-activity timestamps, recency thresholds, evidence kinds, reasons, and confidence, and uses cautious states such as `dormant` or `possibly_abandoned` instead of making opaque abandonment claims. Timeline analytics read only persisted event payloads, exclude inferred events by default, and keep yearly counts, project/interest labels, collector provenance, confidence, and source event IDs together for auditability. Semantic search also reads only persisted events, uses a no-dependency local hashing embedding provider by default, excludes inferred events unless requested, persists only rebuildable vector/hash/field/safety rows, and refuses to embed document previews unless redaction-before-storage, acceptable policy metadata, no custom regexes, parser provenance, and byte bounds are all recorded. `/search/semantic/index/health` and `/search/semantic/index/rebuild` expose the derived vector-index state without making it a second source of truth. Report generation likewise reads only persisted event payloads, excludes inferred events by default, emits citation-backed Markdown plus a `NarrativeGenerated` event, records confidence/omission controls, and quotes document preview snippets only when explicitly enabled and the preview gate passes. Normalized entity and relationship tables are rebuildable indexes over canonical event JSON; they support `/graph/index/health`, `/graph/entities`, entity event pages, and entity relationship pages without changing the event-first source-of-truth contract. Scans are explicit: a caller supplies roots or uses the standard local artifact roots described in `docs/collectors.md`.

## Frontend quick start

```powershell
cd frontend
npm install
npm run typecheck
npm run build
npm run electron:dev
```

The frontend is intentionally API-client driven so the Electron shell can remain local-first while still supporting a standalone browser development mode.

## Quality gates

```powershell
python -m pytest
python -m ruff check backend/src backend/tests
python -m mypy backend/src
cd frontend; npm run lint; npm run typecheck; npm run build
```

Or run the unified local verifier from the repository root:

```powershell
.\scripts\verify.ps1
```

The backend test suite is the authoritative verification for collector, graph, persistence, and API behavior. Frontend verification requires installing the Node dependencies declared in `frontend/package.json`; linting is TypeScript-aware so renderer and Electron source are checked instead of generated build output.
