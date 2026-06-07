# Privacy and security posture

Chronicle X handles intensely personal local data. The product architecture treats privacy as a primary system property rather than a settings page.

## Defaults

- Local artifact collection is explicit.
- Desktop root selection uses a native directory dialog when running in Electron.
- Metadata-only scanning is the default for filesystem collection.
- Document collection is separate from filesystem scanning and defaults to metadata-only mode.
- Document previews require an explicit byte limit, are capped at 8 KiB per document, pass through the resolved built-in redaction policy before storage, and record parser provenance for future embedding gates.
- Photo metadata collection is separate from filesystem scanning; JPEG/PNG/TIFF/HEIC/HEIF parsers are bounded to metadata regions and precise GPS coordinates are omitted unless geolocation is explicitly enabled.
- Browser history collection is separate from filesystem scanning; discovery previews profile paths and SQLite file metadata only, and collection requires explicit profile/history roots.
- Browser history SQLite files are copied to temporary storage before read-only queries.
- Installed collector plugins are cataloged from entry-point metadata without importing untrusted code. Plugin execution requires explicit trust, a signed local provenance sidecar, entry-module and package-file SHA-256 manifest verification, optional schema v3 local publisher/distribution statements with installed distribution metadata fingerprints when available, and child-process revalidation before import; during plugin `collect()`, a Python runtime policy guards common file APIs to explicit roots plus the signed plugin package and denies socket/subprocess APIs; trusted plugins can still be disabled by entry-point or package key. The isolated child receives an allowlisted process environment instead of the full parent environment. The catalog exposes a runtime capability matrix so path scopes, denied operations, environment boundary, bypass resistance, residual risks, and sandbox upgrade requirements remain visible rather than implied.
- Chapter detection reads already persisted event metadata only and can preview inferred chapters without writing them.
- Project dormancy detection reads already persisted events only, can preview inferred states without writing them, and records thresholds/confidence instead of making opaque abandonment claims.
- Timeline analytics read already persisted events only, exclude inferred events by default, and preserve source event IDs, collector counts, event-type counts, and confidence summaries with each trend bucket.
- Semantic search reads already persisted events only, uses a local embedding provider by default, persists only rebuildable vector/hash/field/safety rows, excludes inferred events by default, and embeds document previews only after explicit redaction/provenance/byte-bound gates pass.
- Report generation reads already persisted event payloads only, excludes inferred events by default, emits citation-backed Markdown plus a `NarrativeGenerated` event, records omissions, and quotes document preview snippets only after explicit opt-in plus preview-gate success.
- Persisted event payloads carry a `schema_version`; old unversioned payloads are migrated through explicit local adapters and future versions are rejected rather than interpreted with stale assumptions.
- Normalized graph/entity tables and semantic vector tables are rebuildable indexes over already persisted event payloads; they do not read local artifacts or become a second source of truth.
- Hidden files are skipped unless enabled.
- Symlinks are not followed unless enabled.
- Collectors return warnings instead of crashing on unreadable paths.
- Scan progress reports coarse metadata counters rather than file contents.
- Collector warnings must not contain document preview bodies or image bytes.
- Long-running scans can be cancelled cooperatively from the local UI.
- Events store evidence and confidence instead of unsupported conclusions.
- The desktop evidence view keeps source details, graph assertions, and privacy notes together for each event.
- The local API defaults to loopback networking: `CHRONICLEX_API_BIND_HOST` must be `127.0.0.1`, `localhost`, or `::1`; allowed Host headers and browser CORS origins are exact loopback allowlists, not wildcards.

## Data boundaries

The backend does not upload artifacts. API endpoints are designed for a local desktop client and are guarded as local surfaces: the checked `chroniclex serve-api` path binds to a validated loopback host, `create_app()` rejects non-allowlisted Host headers before CORS, and CORS allows only explicit loopback browser origins. CORS is a browser response-sharing rule, not a network firewall, so packaged distributions must keep the process bound to loopback. Any future remote synchronization must be opt-in, encrypted, and represented as a separate subsystem with its own threat model.

## Evidence model

Every event includes:

- source URI,
- collector name,
- observation timestamp,
- confidence,
- metadata attributes.

This allows users to inspect why Chronicle X believes something and delete or ignore evidence if it is sensitive or misleading.

## Security risks to keep reviewing

1. Future browser history expansion can accidentally bypass profile-locking guarantees if new code reads live SQLite files directly.
2. Future document preview or embedding expansion can leak sensitive text into logs, vector-index rows, or generated summaries if the current warning/body separation, redaction-policy recording, parser-provenance gate, raw-text-free vector-row contract, or local-provider boundary is bypassed.
3. Future photo metadata expansion can reveal precise location history, thumbnails, or maker-note surprises if it bypasses the current parser-provenance and geolocation opt-in boundaries.
4. Future narrative expansion can launder sensitive source evidence into prose if citations, omission controls, preview gates, source event IDs, generator configuration, and confidence metadata are bypassed.
5. Future analytics expansion can expose sensitive behavioral patterns if trend labels stop preserving source IDs, privacy controls, and confidence/provenance boundaries.
6. Trusting a malicious collector plugin can execute local code with the same OS user privileges. Signed provenance plus subprocess isolation prevents accidental main-process imports and catches entry-module, helper-module, package-initialization, and installed distribution metadata fingerprint tampering. The isolated child receives an allowlisted process environment and removes the HMAC key before importing plugin code, but schema v3 publisher/distribution provenance is still a local HMAC-protected statement, not an external CA or package-registry attestation. The Python runtime policy now guards common file APIs to explicit roots plus signed package files and denies socket/subprocess APIs during `collect()`, but it is not an OS sandbox and cannot rule out native, captured-callable, or lower-level OS bypasses.
7. Future Electron or remote-sync work can expose local APIs if bind-host validation, Host-header checks, CORS allowlists, preload isolation, or context isolation are widened without a separate threat model.

## Engineering controls already applied

- Collector capabilities are declared explicitly.
- The Electron preload file exposes a narrow bridge: platform, a loopback-validated local API URL, and a fixed native directory-picker IPC call.
- The frontend uses HTTP APIs instead of Node integration in renderer code.
- Electron renderer permission requests are denied by default through a tested security helper.
- Electron navigation is constrained to the exact local Vite origin in development or the packaged `dist` directory in production; denied `http(s)` navigations open externally, while `file:` and `javascript:` denials are not handed to the OS shell.
- The renderer document carries a restrictive CSP that disallows object/embed content, frames, forms, and broad base URIs while allowing only explicit loopback API/HMR connections.
- The local API persists events before updating the in-memory graph.
- The local API network boundary is centralized in settings and `configure_local_api_security()`: bind hosts must be loopback, Host headers must match exact local allowlist entries including `testserver` for tests, CORS origins must be explicit loopback `http(s)` origins with no path/query/fragment, and preflight requests with bad Host headers fail before CORS response headers are emitted.
- The checked `chroniclex serve-api` launcher and backend Docker command use `127.0.0.1` by default; opting into `0.0.0.0`, LAN IPs, public hosts, or wildcard CORS requires changing code/config against a new remote-access threat model.
- The event schema migration boundary lives in domain serialization: current writes emit v1 payloads, legacy v0 rows are read through tested adapters without mutating the stored JSON, and unsupported future versions fail closed.
- Collector plugin discovery lists installed entry points without importing untrusted packages, requires trusted plugins to pass signed `.chroniclex-plugin.json` provenance checks before registration, resolves module paths without importing parent packages, registers only an `IsolatedCollectorProxy` in the main process, runs plugin code in a child Python process with an allowlisted environment, repeats provenance entry-module/package-file/distribution-metadata hash checks before child import, verifies runtime manifest fields against the signed manifest, applies Python runtime guards for common filesystem/network/subprocess APIs during `collect()`, exposes origin/trust/load/provenance/isolation/runtime-policy diagnostics plus allowed path scopes, denied operations, filesystem/network/subprocess/import/integrity/identity/environment boundaries, bypass resistance, residual risks, sandbox upgrade requirements, signed package-file count, aggregate package-manifest fingerprint, distribution metadata fingerprint, and schema v3 local publisher/distribution provenance diagnostics with `publisher_identity_verified: false`, `external_registry_verified: false`, and `external_verification: "none"` in `/collectors`, and uses the same explicit-root `CollectionContext` boundary for generic plugin runs.
- Collector plugin sandbox selection fails closed: `CHRONICLEX_COLLECTOR_PLUGIN_REQUIRE_OS_SANDBOX=true` or CLI `--require-os-sandbox` leaves trusted plugins visible but unloaded when the selected backend is not OS/container enforced. The current `python_runtime_guards` backend remains explicit in catalog diagnostics and cannot satisfy that stronger requirement.
- The browser history UI previews candidate profiles without reading history rows, requires explicit root approval before collection, and the collector copies profile SQLite databases before opening them read-only while recording `copied_before_read` in event evidence.
- The document collector stores previews only after explicit byte opt-in, caps previews at 8 KiB, resolves `default`/`strict`/selected built-in `custom` redaction policies before storage, rejects arbitrary custom regexes, records requested/effective/returned preview byte counts plus redaction policy/kinds, records parser provenance for every document event, and keeps document bodies out of warnings.
- The photo metadata collector reads JPEG metadata before `SOS`, PNG chunks before `IDAT`, HEIC/HEIF boxes before `mdat`, and TIFF IFD allowlist tags without strip/tile bodies; it records parser provenance/read limits, records GPS presence by default, and stores precise coordinates only after explicit geolocation opt-in.
- The chapter detector operates over persisted event metadata instead of raw artifacts, ignores prior chapter/project-dormancy/narrative events to avoid recursive evidence inflation, supports non-persisted previews, and records source event IDs plus deterministic boundary reasons in every inferred chapter.
- The project dormancy detector operates over persisted event metadata instead of raw repositories or file bodies, ignores prior inferred events to avoid recursive evidence inflation, supports non-persisted previews, and records source event IDs, latest-activity timestamps, recency thresholds, evidence-kind counts, reasons, and confidence for every inferred project state.
- The timeline analytics service operates over persisted event metadata instead of raw artifacts, excludes inferred events by default, and preserves source event IDs at total, year, and project/interest signal levels so summaries remain inspectable.
- The semantic search service operates over persisted event metadata instead of raw artifacts, uses a local no-dependency embedding provider by default, excludes inferred events by default, preserves source event IDs and confidence/provenance metadata on every result, stores only vectors plus hashes/field names/safety metadata in `semantic_vector_indexes`, and refuses to embed document previews unless redaction happened before storage, policy metadata is acceptable, arbitrary custom regexes were disabled, parser provenance is complete, and preview byte bounds are valid.
- The report generator operates over persisted event metadata instead of raw artifacts, excludes inferred events by default, emits Markdown with explicit citation keys and an appendix, records privacy/boundedness omissions, and refuses to quote document preview bodies unless snippets are explicitly enabled and the same redaction/provenance/byte gate passes.
- Backend tests cover collector behavior, trusted/untrusted plugin discovery, event schema migration, legacy repository/API reads, preview gates, local API Host/CORS rejection, semantic search/vector-index safety, report citation/privacy behavior, and API health. Frontend verification covers lint/typecheck/build plus Electron security-contract assertions for renderer isolation, denied permissions, restricted navigation, CSP, and loopback-only API base URLs.
