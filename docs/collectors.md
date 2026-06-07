# Collector framework

Collectors turn local evidence into Chronicle X events. The framework is designed for independently installable collectors, narrow capabilities, and explicit user consent.

## Built-in collectors in this slice

### Filesystem collector

Collector name: `filesystem`

Capabilities:

- metadata extraction
- directory structure extraction

Behavior:

- scans only roots provided by the caller,
- skips hidden files unless enabled,
- avoids symlink traversal unless enabled,
- emits `DirectoryObserved` and `FileObserved` events,
- classifies file categories from extensions,
- records timestamps and size without reading file content.

### Development-source collector

Collector name: `development_sources`

Capabilities:

- metadata extraction
- development context inference

Behavior:

- detects Git repositories and common package manifests,
- emits `ProjectDetected` events,
- emits `TechnologyObserved` events,
- links projects to technologies with `has_technology` relationships,
- uses confidence scores because manifests imply but do not prove skill mastery.

### Browser-history collector

Collector name: `browser_history`

Capabilities:

- browser history metadata extraction
- website visit evidence

Behavior:

- accepts explicit browser profile directories, profile parent directories, or history SQLite files,
- discovers Chrome, Edge, Brave, and Firefox profile layouts from those explicit roots,
- can preview standard local profile candidates through the API without reading history rows,
- copies SQLite history databases to a temporary file before opening them,
- opens the copied database read-only,
- emits `WebsiteVisited` events with URL, title, domain, visit count, browser, and profile metadata,
- records `copied_before_read: true` in evidence attributes,
- does not read page bodies, cookies, passwords, sessions, cache contents, or form data,
- reports copy/read failures as warnings so locked live profiles do not become destructive failures.

### Document collector

Collector name: `documents`

Capabilities:

- metadata extraction
- bounded content preview extraction

Behavior:

- accepts explicit roots and scans only PDF, DOCX, PPTX, TXT, and Markdown documents,
- skips hidden files unless enabled,
- avoids symlink traversal unless enabled,
- emits `DocumentObserved` events linked to containing directory entities,
- defaults to metadata-only mode when `content_preview_bytes` is `0`,
- caps requested previews at 8 KiB per document,
- resolves a named redaction policy before extraction: `default`, `strict`, or `custom` with selected built-in rules,
- redacts default high-risk fragments such as private keys, bearer/JWT tokens, secret assignments, and email addresses before storage,
- adds strict redaction coverage for URL credentials, sensitive URL query values, and long opaque tokens,
- rejects arbitrary custom regexes; custom policies can only select built-in rules,
- records requested, effective, returned, truncation, redaction count, redaction kinds, and resolved redaction policy in metadata and evidence,
- records parser provenance in metadata and evidence, including built-in parser name/version, parser family, extraction strategy, external dependency flag, and read limits,
- extracts plain-text/Markdown previews by bounded byte reads,
- extracts DOCX/PPTX previews and core properties from OpenXML ZIP parts with member/part-size limits,
- extracts PDF metadata and best-effort text from bounded bytes without external parsers,
- reports unreadable, invalid, encrypted, or text-unextractable documents as warnings without including document body text.

### Photo EXIF collector

Collector name: `photo_exif`

Capabilities:

- metadata extraction
- EXIF extraction

Behavior:

- accepts explicit roots and scans JPEG (`.jpg`, `.jpeg`, `.jpe`), PNG (`.png`), TIFF (`.tif`, `.tiff`), and HEIC/HEIF (`.heic`, `.heif`) photo files,
- skips hidden files unless enabled,
- avoids symlink traversal unless enabled,
- reads JPEG metadata segments and stops before image scan/pixel data,
- reads PNG metadata chunks and stops before `IDAT` image data,
- reads HEIC/HEIF metadata boxes and stops before `mdat` media data,
- reads standalone TIFF IFD metadata through a safe tag allowlist and does not follow strip/tile image-body tags,
- records parser provenance/read limits in metadata and evidence for every photo event,
- emits `PhotoCaptured` events with camera make/model, lens, orientation, dimensions, and timestamp evidence when available,
- uses timezone-qualified EXIF timestamps when present; otherwise it falls back to filesystem modified time with lower confidence,
- detects whether GPS metadata is present,
- omits precise latitude, longitude, and altitude by default,
- stores precise GPS coordinates and a `Location` entity only when `include_precise_locations`/`include_geolocation` is explicitly enabled,
- reports invalid or malformed container/EXIF structures as warnings without including image bytes or embedded metadata values.

## Collector lifecycle

```mermaid
sequenceDiagram
  participant UI as User interface
  participant API as FastAPI
  participant Registry as Collector registry
  participant Collector as Collector
  participant Ingestion as Ingestion service
  participant Graph as Event graph

  UI->>API: POST /collect/filesystem, /collect/documents, /collect/photos/exif, or /collect/browser-history
  API->>Registry: lookup collector
  Registry-->>API: collector instance
  API->>Collector: collect(context)
  Collector-->>API: CollectionResult
  API->>Ingestion: repository.add_events(events)
  Ingestion->>Graph: index events, entities, relationships
  API-->>UI: counts, warnings, stats
```

## Trusted package plugin discovery

Chronicle X supports explicitly trusted local collector packages through Python entry points in the
`chroniclex.collectors` group. Discovery is intentionally split into metadata preview, signed
provenance verification, and process-isolated execution:

1. `/collectors` and `chroniclex collectors` enumerate installed entry-point names, package
   metadata, origin, trust/enabled state, load errors, capabilities, safety notes, provenance
   status, and execution-boundary diagnostics.
2. Untrusted plugin entry points are not imported. They appear in the catalog as `loaded: false`
   with `load_error: "not trusted"` so users can audit what is installed without executing it.
3. A plugin is considered for execution only when its entry-point name or `package:name` key is
   present in `CHRONICLEX_TRUSTED_COLLECTOR_PLUGINS` or the CLI `--trust` option.
4. Trust is necessary but not sufficient. Trusted plugins must also have a signed local provenance
   sidecar next to their entry module, using the suffix `.chroniclex-plugin.json`, and the runtime
   must know the HMAC key through `CHRONICLEX_COLLECTOR_PLUGIN_PROVENANCE_KEY`. Schema v3
   sidecars also bind a local publisher/distribution statement and, when available, the installed
   Python distribution metadata fingerprint to the same signature.
5. `CHRONICLEX_DISABLED_COLLECTOR_PLUGINS` or CLI `--disable` prevents registration even when a
   plugin is otherwise trusted and signed.
6. The main process verifies the sidecar signature, entry-point group/name/value, package metadata
   when available, collector manifest preview fields, entry-module SHA-256, the signed
   package-file SHA-256 manifest, and schema v3 publisher/distribution fields plus distribution
   metadata SHA-256 fingerprint without importing the plugin module or its parent package. If
   verification passes, the registry stores an
   `IsolatedCollectorProxy` instead of the plugin object.
7. Plugin code imports and runs only in a child Python process. The child process repeats provenance
   and source-hash verification, recomputes installed distribution metadata when the package is
   resolvable, and then checks that the runtime `collector.manifest` still matches the signed
   manifest fields before collection.
8. Trusted plugin collectors can be run through `POST /collectors/{collector_name}/collect` or
   `chroniclex scan-collector <collector> --trust <collector> --root <path>`.

The catalog deliberately exposes `execution_model: "isolated_subprocess"`, `sandboxed: false`,
`isolation_boundary: "separate_python_process_with_runtime_policy_guards"`,
`host_access: "same_user_same_os_privileges_python_runtime_guards"`,
`runtime_policy: "explicit_roots_and_signed_package_files_no_network_no_subprocess"`, and
`provenance_scope`. It also exposes sandbox backend diagnostics:

- `sandbox_backend`
- `sandbox_backend_available`
- `sandbox_backend_os_enforced`
- `sandbox_backend_availability_evidence`
- `sandbox_required`
- `sandbox_failure_reason`

The default `python_runtime_guards` backend is available but not OS-enforced. If
`CHRONICLEX_COLLECTOR_PLUGIN_REQUIRE_OS_SANDBOX=true` or CLI `--require-os-sandbox` is set, trusted
plugins stay catalog-visible but `loaded: false` until a selected backend can prove OS/container
enforcement. Backend availability is probed before registration and reports evidence such as the
execution model, launcher kind, whether that launcher is implemented, runtime policy, child runner
module, OS-enforcement flag, and whether the child runner module can be resolved.

The selected backend owns the launch contract. `IsolatedCollectorProxy` submits verified entry-point
metadata to `CollectorSandboxLaunchSpec`, and the launch spec returns an immutable command spec plus
the allowlisted child environment. Today that command is a Python module runner for
`chroniclex.collectors.isolated`; future OS/container backends should replace the command spec and
probe evidence here rather than duplicating launcher logic in discovery or proxy code.

The catalog also exposes a runtime capability matrix:

- `allowed_path_scopes`: `["explicit_collection_roots", "signed_plugin_package_files"]`
- `denied_operations`: common out-of-scope filesystem APIs, `dir_fd` filesystem access, socket
  creation, and common subprocess launch APIs
- `filesystem_read_boundary`, `network_boundary`, `subprocess_boundary`, `import_boundary`,
  `integrity_boundary`, `identity_boundary`, and `environment_boundary`
- `bypass_resistance`
- `residual_risks`
- `sandbox_upgrade_requirements`

Legacy schema v2 sidecars report `"package_file_sha256"`; schema v3 sidecars
report `"package_file_sha256+local_publisher_distribution_statement"` and expose
`publisher_id`, `publisher_name`, `distribution_name`, `distribution_version`,
`distribution_channel`, `distribution_origin`, `distribution_metadata_sha256`,
`distribution_metadata_source`, `distribution_trust_scope`, `distribution_verification_source`,
`external_verification: "none"`,
`publisher_statement_hmac_verified`, `publisher_identity_verified: false`, and
`external_registry_verified: false`. Loaded signed plugins also expose `package_file_count` and
`package_manifest_sha256` so the UI/API can show that verification covered a package-file manifest
rather than only the entry module, without dumping the full package path/hash list. This is **not an
OS sandbox**.
The child process still runs as the same OS user as Chronicle X, but during `collect()` a Python-level
runtime policy guards common file APIs to explicit collection roots plus the signed plugin package
boundary, denies socket creation, and denies common subprocess launch APIs. The boundary provides
provenance checks, main-process import avoidance, runtime-manifest consistency checks, timeout/error
containment, crash isolation, and these runtime guards without claiming OS-level confinement. The
current signed provenance binds the entry module plus package files under the plugin package root,
excluding provenance sidecars and bytecode caches, so helper-module/package-init tampering is detected
before child import. The child removes the HMAC key from its environment before importing plugin
code, but the key remains a local symmetric-key approval mechanism rather than a protected publisher
identity boundary. The isolated child starts with an allowlisted process environment rather than the
parent desktop process's full environment; unrelated host environment secrets are not inherited, and
the transient provenance key is removed before plugin import. Schema v3 adds signed
publisher/distribution metadata and a local installed
distribution metadata fingerprint, but those fields are sidecar statements verified by Chronicle
X's HMAC key; they are not an external CA, package registry, or transparency-log attestation. A
stronger future boundary should add OS/container-level filesystem/API capability enforcement and an
external publisher trust model before arbitrary third-party collectors are encouraged; native
extensions, captured imported callables, and lower-level OS APIs remain outside the Python guard
contract. The capability matrix is meant to make those gaps machine-readable in `/collectors`,
`chroniclex collectors`, and the desktop collector panel; it is not a substitute for the future
OS/container sandbox.

## Authoring contract

A collector must:

1. Declare a `CollectorManifest`.
2. Accept `CollectionContext`.
3. Return `CollectionResult`.
4. Emit immutable `LifeEvent` objects.
5. Attach `Evidence` to every event.
6. Use confidence scores for inferred facts.
7. Keep non-fatal errors in `warnings`.
8. Avoid writing to storage directly.

## Privacy posture

Collectors should default to metadata-only behavior. Content preview, OCR, EXIF extraction, browser profile access, and semantic embedding should each be separate capabilities that can be explained before a scan starts. Document preview collection is intentionally separated from filesystem scanning and requires an explicit byte limit; the selected document redaction policy and parser provenance are stored alongside every document event so later embedding code can enforce the same privacy boundary instead of guessing how a preview was produced. Warnings and progress counters must not include preview bodies. Photo GPS extraction is separated from generic file scanning and stores precise coordinates only behind an explicit geolocation opt-in; photo parser provenance/read limits are stored so future image or maker-note expansion cannot silently widen the read boundary. Browser profile access is also separated from filesystem scanning: profile discovery previews paths and SQLite file metadata only, collection requires an explicitly approved root, and reads use copy-before-read because browser history databases may be locked by active browsers.

## Cross-platform roots

`standard_user_roots()` returns existing common roots:

- Desktop
- Documents
- Downloads
- Pictures
- Videos

Production UI should display these roots and let users remove or add paths before any scan runs.
