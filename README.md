# Chronicle X

![CI](https://github.com/asuka123456789/chronicle-x/actions/workflows/ci.yml/badge.svg)

> Local-first digital-life reconstruction: turn files, documents, browser history, photos, and development traces into an explainable event graph you can inspect, search, analyze, and cite.

Chronicle X is being built as a durable open-source product foundation, not a throwaway demo. The current slice focuses on the contracts that future collectors, graph algorithms, semantic memory, AI-assisted summaries, and desktop experiences can evolve around without rewriting the core.

## What it does

Chronicle X reads **explicitly selected local artifacts**, converts them into immutable evidence-backed `LifeEvent` records, and indexes those records into rebuildable graph, analytics, search, and report layers.

```mermaid
flowchart LR
  Roots["Explicit local roots"] --> Collectors["Collectors"]
  Collectors --> Events["Versioned LifeEvent payloads"]
  Events --> Store["SQLite repository"]
  Store --> Graph["Graph/entity indexes"]
  Store --> Analytics["Timeline analytics"]
  Store --> Search["Local semantic search"]
  Store --> Reports["Citation-backed reports"]
  Graph --> Desktop["React + Electron desktop"]
  Analytics --> Desktop
  Search --> Desktop
  Reports --> Desktop
```

## Current foundation

| Area | What is already in place |
| --- | --- |
| Event model | Versioned immutable payloads, evidence tracking, confidence scoring, legacy v0 read adapters, and fail-closed future-version handling. |
| Collectors | Filesystem metadata, development-source detection, copy-before-read browser history, bounded document previews, photo metadata/EXIF, plus trusted entry-point plugin discovery. |
| Privacy controls | Metadata-only defaults, explicit roots, browser profile approval, document preview byte limits/redaction, GPS opt-in, warning/body separation, and cooperative cancellation. |
| Plugin boundary | Entry-point discovery without import, signed `.chroniclex-plugin.json` sidecars, package-file SHA-256 manifests, schema v3 local publisher/distribution statements, installed distribution metadata fingerprints, isolated subprocess execution, child-side revalidation, Python runtime guards, and a catalog-visible runtime capability matrix. |
| Derived intelligence | Deterministic life chapters, project dormancy signals, yearly timeline analytics, local semantic search with rebuildable vector rows, and citation-backed Markdown reports. |
| Persistence/API | SQLAlchemy persistence, normalized graph/entity indexes, repository-backed FastAPI endpoints, loopback Host/CORS guardrails, and explicit health/rebuild surfaces for derived indexes. |
| Desktop shell | React + TypeScript + Electron + Tailwind app with native directory selection, scan progress, cancellation, evidence inspection, graph browsing, analytics, semantic search, reports, browser profile approval, CSP, and tested renderer-isolation invariants. |
| Verification | Backend tests, ruff, mypy, frontend lint/typecheck/build gates, Electron security-contract tests, Windows packaged-preview smoke, Docker assets, and GitHub Actions CI. |

## Quick start

### 1. Backend

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python -m pytest
```

Try the CLI against the current repository:

```powershell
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
```

Run the API locally through the checked launcher path:

```powershell
python -m chroniclex.cli serve-api --port 8000
```

For hot-reload development, keep the bind host explicit and loopback-only:

```powershell
uvicorn chroniclex.api.main:app --reload --host 127.0.0.1 --port 8000
```

### 2. Frontend

```powershell
cd frontend
npm install
npm run typecheck
npm run build
npm run electron:dev
```

The frontend is intentionally API-client driven: Electron provides the local desktop shell and native directory picker, while the renderer consumes the same local API surfaces that can be used in browser development mode. Electron security invariants are checked with `npm run security:electron` and are included in the unified verifier.

For a single-command Windows technical preview after backend/frontend dependencies are installed, run:

```powershell
.\scripts\start-desktop-preview.ps1
```

The preview launcher starts `chroniclex serve-api` on a loopback host if a healthy API is not already running, points Electron at that local API, stores the default database/logs under the per-user Chronicle X data root, writes startup diagnostics to `<data-root>/desktop-preview-startup.json`, and stops the API process it started when the preview exits. Startup failures also update that diagnostics file with `api_startup_failed` and the captured error message before the launcher exits. On Windows the default data root is `%LOCALAPPDATA%\ChronicleX`; override it with `-DataRoot` or `CHRONICLEX_HOME`, or pass `-DatabasePath` for an explicit SQLite file. Use `-DryRun` to verify the planned commands without starting processes, or `-SmokeTest -ApiPort 0` to start only the API on a temporary loopback port, wait for `/health`, write the startup diagnostics, and clean it up without opening Electron.

### Distribution status

The current project is ready for **technical preview** workflows: a developer or internal tester can install the backend, start the loopback API, run the Electron shell from source, build a Windows packaged technical-preview folder with `scripts/package-desktop-preview.ps1`, run the packaged artifact structure plus static security and launcher/backend smoke test with `scripts/smoke-package-preview.ps1`, download the same smoke-tested package folder from the Windows CI artifact `chroniclex-win32-x64-technical-preview`, verify an already built or downloaded package without rebuilding it via `scripts/smoke-package-preview.ps1 -SkipPackageBuild`, or opt into a short packaged desktop rendered-readiness smoke with `scripts/smoke-package-preview.ps1 -LaunchDesktop`. It is **not yet a turnkey consumer installer**. The frontend package builds renderer/Electron assets, verifies security contracts, and can assemble a portable preview folder with a package-local tester README; CI now exercises both the build-and-smoke path and the existing-package `-SkipPackageBuild` verification path before uploading the artifact. The package smoke script checks CSP, relative `file://` renderer asset paths, preload/main/security/backend packaged modules, renderer assets, Electron app manifest, release manifest metadata, release manifest technical-preview/non-installer/preinstalled-backend prerequisite fields, renderer asset/readiness-probe contract fields, package-local README guidance for GitHub Actions artifact consumption and `rendererProbe` troubleshooting, recomputed key-artifact hashes, recomputed package totals, absence of runtime databases/logs, packaged startup diagnostics, and optional produced-EXE rendered-readiness startup that probes the packaged DOM for the Chronicle X document title, renderer root, homepage headline, and reconstruction panel text. On failure, the repository smoke wrapper prints the generated package/data-root paths, backend log and readiness marker tails, packaged startup diagnostics, target API-port `netstat` entries, and a bounded Chronicle/Python/Electron/Node process snapshot before rethrowing the original error. Chronicle X still does not declare a full installer/signing/update toolchain or bundle the Python backend runtime.

Before handing Chronicle X to non-technical users as a double-click desktop app, add and test a release pipeline that:

- packages the Electron shell and Python backend together, or clearly installs/locates the backend runtime;
- starts/stops the local API on loopback without widening Host/CORS boundaries;
- stores the SQLite database, logs, and scan state in the documented per-user application data contract;
- smoke-tests packaged artifact structure, packaged Electron security contracts, and produced-EXE rendered DOM readiness before adding deeper interaction automation;
- signs installer/update artifacts where the target platform expects it.

## Trust and privacy posture

Chronicle X treats personal artifacts as sensitive by default.

### Local-first collection

- Collectors read local metadata by default and do **not** upload artifacts.
- Scans are explicit: callers provide roots or choose the standard local artifact roots described in [`docs/collectors.md`](docs/collectors.md).
- Hidden files and symlink traversal are disabled unless requested.
- Warnings and progress counters avoid document bodies and image bytes.
- Persisted events keep source URI, collector, observation time, confidence, metadata, entities, relationships, and privacy notes together so claims remain inspectable.

### Local API boundary

- The checked `chroniclex serve-api` launcher reads `CHRONICLEX_API_BIND_HOST` and fails closed for non-loopback hosts such as `0.0.0.0` or LAN/public addresses.
- `create_app()` installs a local Host-header guard before route handling and CORS, so bad Host headers are rejected even for browser preflight requests.
- Browser CORS is allowlisted to explicit loopback origins such as `http://127.0.0.1:5173`, `http://localhost:5173`, and `http://[::1]:5173`; wildcard, LAN/public, path, query, and fragment origins are rejected at settings load time.
- CORS is not treated as a network access boundary. Bind packaged/local servers to loopback, keep allowed hosts exact, and widen the API only with a separate remote-sync threat model.

### Document and photo boundaries

- Document previews are disabled until the caller provides a byte limit.
- Preview bytes are capped, redacted before storage, tagged with `default`, `strict`, or selected built-in `custom` policy metadata, and recorded with parser provenance.
- Semantic search and report snippets refuse document previews unless the redaction/provenance/byte-bound gate passes.
- Photo metadata parsing supports JPEG, PNG, TIFF, HEIC, and HEIF through bounded built-in parsers that stop before image bodies (`SOS`, `IDAT`, `mdat`, or TIFF strip/tile data).
- Precise GPS coordinates are omitted unless `--include-geolocation` or the API equivalent is explicitly enabled.

### Trusted collector plugins

Installed plugin candidates are visible for audit, but they are not imported unless they pass the trusted-plugin flow:

1. Enumerate Python entry-point metadata without importing untrusted packages.
2. Require explicit trust through `CHRONICLEX_TRUSTED_COLLECTOR_PLUGINS` or CLI `--trust`.
3. Require a signed `.chroniclex-plugin.json` sidecar and `CHRONICLEX_COLLECTOR_PLUGIN_PROVENANCE_KEY`.
4. Verify entry-point group/name/value, package name/version when available, entry-module SHA-256, package-file SHA-256 manifest, and signed collector manifest preview fields.
5. For schema v3 sidecars, verify local publisher/distribution statements and, when installed distribution metadata is available, the signed distribution metadata SHA-256 fingerprint.
6. Register an `IsolatedCollectorProxy` in the main process instead of importing the plugin.
7. Revalidate provenance in the child process before plugin import, recomputing installed distribution metadata when it is resolvable, then validate the runtime manifest against the signed manifest before collection.
8. During `collect()`, apply Python runtime guards for common file APIs, socket creation, and common subprocess APIs.

Important boundary statement:

- This is **not** an OS sandbox.
- Trusted plugins still run as the same OS user as Chronicle X.
- The HMAC key is a local symmetric approval mechanism, not a protected publisher identity boundary.
- Schema v3 publisher/distribution fields and distribution metadata fingerprints are local sidecar statements, not external CA, package-registry, or transparency-log attestations.
- Catalog fields deliberately expose `sandboxed: false`, same-user host access, package-manifest fingerprints, publisher/distribution diagnostics, `publisher_identity_verified: false`, `external_registry_verified: false`, and `external_verification: "none"` so the UI cannot overstate trust.
- The collector catalog also exposes the runtime capability matrix: allowed path scopes, denied operations, filesystem/network/subprocess/import/integrity/identity/environment boundaries, bypass resistance, residual risks, and sandbox upgrade requirements. These fields document the current boundary; they do **not** claim OS/container enforcement.
- The isolated plugin child receives an allowlisted process environment plus a transient provenance key that is removed before plugin import; unrelated parent-process environment secrets are not inherited.
- `CHRONICLEX_COLLECTOR_PLUGIN_REQUIRE_OS_SANDBOX=true` or CLI `--require-os-sandbox` fails closed for trusted plugins until a selected backend can report OS/container enforcement. The default `python_runtime_guards` backend remains available for explicit local trust flows, but it does not satisfy that requirement; catalog availability evidence records the selected execution model, launcher kind, whether that launcher is implemented, runtime policy, child runner module, OS-enforcement flag, and child-module probe result.

## Developer verification

Run individual gates:

```powershell
python -m pytest
python -m ruff check backend/src backend/tests
python -m mypy backend/src
cd frontend
npm run lint
npm run typecheck
npm run build
```

Or run the unified verifier from the repository root:

```powershell
.\scripts\verify.ps1
```

The backend tests are the authoritative regression suite for collector behavior, event serialization, graph indexing, persistence, local API Host/CORS guardrails, API flows, semantic search, reports, and plugin trust boundaries. Frontend verification uses the Node dependencies declared in [`frontend/package.json`](frontend/package.json), checks renderer/Electron TypeScript, builds the app, and runs Electron security-contract assertions for renderer isolation, permissions, navigation, CSP, loopback API base URLs, packaged renderer path resolution, and desktop readiness markers. The unified verifier also checks source-tree desktop startup diagnostics for both healthy startup and an occupied-port failure path. GitHub Actions runs the Windows packaged-preview smoke script so package structure, static security contracts, release manifest, backend launcher startup, and bounded failure diagnostics are checked off the developer machine.

## Repository layout

```text
backend/src/chroniclex/     Python backend domain, collectors, persistence, API, CLI
backend/tests/              Backend regression tests
frontend/                   React/Electron/Tailwind desktop shell
docs/                       Architecture, collector, privacy, examples, and roadmap docs
benchmarks/                 Repeatable performance harnesses
.github/workflows/          CI gates
.omx/                       Autonomous planning and execution state
```

## Documentation map

- [`docs/architecture.md`](docs/architecture.md) — system boundaries, event-first architecture, API and desktop structure.
- [`docs/collectors.md`](docs/collectors.md) — built-in collectors, plugin lifecycle, trust diagnostics, and authoring contract.
- [`docs/distribution.md`](docs/distribution.md) — source preview, runtime data directories, and packaged-release gates.
- [`docs/bundled-runtime.md`](docs/bundled-runtime.md) — bundled Python runtime architecture, plugin-provenance constraints, and clean-machine release gates.
- [`docs/release-checklist.md`](docs/release-checklist.md) — CI artifact handoff, existing-package verification, tester notes, and release-claim boundaries.
- [`docs/privacy-security.md`](docs/privacy-security.md) — privacy defaults, security risks, and engineering controls.
- [`docs/examples.md`](docs/examples.md) — CLI/API examples for collection, search, reports, documents, and photos.
- [`docs/roadmap.md`](docs/roadmap.md) — delivered foundation, hardening work, and next product problems.

## Roadmap highlights

Chronicle X has the local evidence pipeline in place. The next hard problems are deliberately not hidden behind marketing language:

- OS-level or containerized collector capability enforcement before broad third-party collector distribution.
- External publisher/registry trust if plugin provenance moves beyond local sidecar approval.
- Richer personal knowledge modeling while preserving citation, confidence, and source-event boundaries.
- Safer long-form narrative generation that never launders unsupported evidence into prose.
- Desktop packaging and update flows that keep local-first security assumptions visible to users.

---

Chronicle X is for people who want a searchable, explainable memory of their digital life without handing raw artifacts to a remote service.
