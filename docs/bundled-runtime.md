# Bundled Python runtime design

Chronicle X's current Windows package is an external-backend technical preview. This document defines the target architecture and acceptance gates for the future bundled Python runtime milestone, so implementation can proceed without weakening the current local-first, plugin-provenance, and Electron security contracts.

This is a design contract, not a claim that the runtime is already bundled. The current package still records `status: "not_bundled"`, `backend_mode: "external"`, and `bundled_python: false` in `resources/backend/BACKEND-RUNTIME-LAYOUT.json`.

## Current baseline

Today, the packaged technical preview contains:

```text
Chronicle X.exe
Start-ChronicleX.ps1
README.txt
RELEASE-MANIFEST.json
resources/app/
resources/backend/BACKEND-RUNTIME-LAYOUT.json
```

The current `BACKEND-RUNTIME-LAYOUT.json` is intentionally a future-layout manifest. It records these managed-runtime paths while requiring the payload directories to remain absent until a real bundled runtime exists and is tested:

```text
resources/backend/python/python.exe        # Windows
resources/backend/python/bin/python3       # POSIX future layout
resources/backend/app                      # installed Chronicle X backend/runtime files
```

Electron already has an opt-in managed backend bootstrap contract in `frontend/electron/backend.ts`:

- default backend mode is `external`;
- managed mode is selected only by `CHRONICLEX_DESKTOP_BACKEND_MODE=managed`;
- the API origin must be explicit `http://` loopback with a port;
- the managed command resolves to `resources/backend/python/python.exe` on Windows when a packaged resource root is present;
- the managed cwd resolves to `resources/backend/app` when a packaged resource root is present;
- backend logs go under the resolved data root, not the package directory;
- `/health` must become ready before the desktop window opens.

The bundled-runtime milestone should wire real payloads into that existing contract rather than creating a parallel launcher model.

## Non-negotiable invariants

### Desktop/backend boundary

- Keep `CHRONICLEX_DESKTOP_BACKEND_MODE` defaulting to `external` until the packaged managed runtime is generated and clean-machine tested in CI or an equivalent release workflow.
- Managed mode must continue to fail closed for non-loopback origins, missing ports, HTTPS managed origins, unknown backend modes, and invalid readiness timeouts.
- Keep the runtime data precedence: `CHRONICLEX_DB` > `CHRONICLEX_HOME` > platform data directory.
- Packaged runtime state must go under the per-user data root, not under `resources/backend/` and not under the repository checkout.
- Startup diagnostics and backend logs must remain bounded, path-oriented, and free of document preview bodies, raw image bytes, plugin provenance keys, and unrelated parent-process environment secrets.

### Python runtime shape

The first bundled runtime should preserve a real Python runtime tree:

```text
resources/backend/
  python/
    python.exe
    python311.dll / python312.dll / runtime DLLs
    Lib/
    site-packages/
    pyvenv.cfg or equivalent runtime marker
  app/
    chroniclex runtime package and installed metadata
    distribution metadata under *.dist-info/
  BACKEND-RUNTIME-LAYOUT.json
```

The exact Python version can evolve, but the package must record it machine-readably and the smoke gate must verify the executable path, `sys.version`, import path, and `chroniclex.cli` startup path.

### Plugin provenance and distribution metadata

Collector plugin trust is tied to Python packaging metadata, not just importable files. The bundled runtime must preserve the ability to:

- enumerate entry points with `importlib.metadata` / `importlib_metadata` without importing untrusted plugin modules;
- locate `*.dist-info/entry_points.txt`, package metadata, and installed distribution records;
- recompute installed distribution metadata fingerprints when available;
- verify signed `.chroniclex-plugin.json` sidecars, package-file SHA-256 manifests, and schema v3 local publisher/distribution statements;
- revalidate provenance in the isolated child process before plugin import;
- expose catalog fields that still truthfully report `sandboxed: false` unless an actual OS/container sandbox backend is selected and tested.

A bundled runtime that flattens packages into an opaque archive, removes distribution metadata, or makes entry-point metadata unavailable is not acceptable for the collector/plugin architecture.

### Security posture

- Bundling Python must not widen Host/CORS settings or make the API reachable beyond loopback.
- Bundling Python must not silently satisfy `CHRONICLEX_COLLECTOR_PLUGIN_REQUIRE_OS_SANDBOX=true`; the current Python runtime guards are still not an OS sandbox.
- The package manifest must distinguish runtime integrity evidence from publisher identity evidence. Local package hashes and sidecar HMACs are not external CA, registry, or transparency-log verification.

## Recommended phased plan

### Phase 0: contract-only preview, current state

Status: implemented.

- Package includes `resources/backend/BACKEND-RUNTIME-LAYOUT.json`.
- `resources/backend/python/` and `resources/backend/app/` are absent.
- Smoke tests require the layout manifest while rejecting accidental runtime payload claims.
- Electron security tests keep managed path resolution aligned with the manifest.

### Phase 1: generated runtime tree behind opt-in managed mode

Add a build step that creates a real runtime tree under a staging directory, then copies it into the package as:

```text
resources/backend/python/
resources/backend/app/
```

Keep launcher defaults conservative:

- package manifest changes to `bundled_python: true`, but `managed_backend_default: false` or equivalent until clean-machine gates exist;
- `CHRONICLEX_DESKTOP_BACKEND_MODE=managed` opt-in can start the bundled backend;
- external-backend launcher remains available for fallback and comparison;
- package README clearly states the managed bundled runtime is experimental if not yet default.

Acceptance evidence:

- `resources/backend/python/python.exe -c "import sys; print(sys.executable); print(sys.version)"` works from the package;
- `resources/backend/python/python.exe -m chroniclex.cli serve-api --host 127.0.0.1 --port <port>` reaches `/health` with cwd `resources/backend/app`;
- `importlib.metadata.distribution("chroniclex")` resolves inside the bundled runtime;
- collector catalog still works and exposes the same provenance/isolation boundaries.

### Phase 2: packaged managed backend default

Only after Phase 1 smoke is stable, flip the packaged desktop default from external to managed for bundled-runtime packages.

Acceptance evidence:

- packaged EXE starts the managed backend without a preinstalled editable checkout;
- backend child process stops when the app exits;
- startup diagnostics identify the bundled command, cwd, API origin, data root, and log paths;
- failures point to package/data-root diagnostics without dumping secrets or content bodies;
- external mode remains an explicit fallback for advanced diagnostics.

### Phase 3: clean-machine release gate

Run the package on a Windows environment that does not have Chronicle X installed in the active Python environment and does not depend on the repository checkout.

Acceptance evidence:

- no source-tree `.venv`, editable install, or repo-local `.chroniclex` path is required;
- package starts from a non-ASCII path;
- data/logs go to `%LOCALAPPDATA%\ChronicleX` or an explicit `-DataRoot`;
- package smoke can verify the already downloaded artifact with `-SkipPackageBuild`;
- optional desktop readiness probe sees the packaged DOM;
- artifact upload happens only after bundled-runtime and existing-package smoke pass.

### Phase 4: installer, signing, and update system

Only after clean-machine packaged runtime gates pass should Chronicle X claim installer readiness.

Required additions:

- installer format such as `.msi`, NSIS, or an equivalent Windows installer;
- signing policy for installer/update artifacts;
- update and rollback behavior;
- uninstall and data-retention policy;
- database migration policy for existing per-user data roots;
- deeper packaged UI interaction automation beyond the current DOM readiness probe.

## Rejected approaches

### Single-file PyInstaller backend as the first bundled milestone

Do not start by freezing the backend into a single opaque executable.

Reasons:

- it risks hiding or discarding `*.dist-info` metadata that plugin provenance currently uses;
- entry-point enumeration and installed distribution metadata fingerprints could drift from source behavior;
- child-side provenance revalidation would need a new architecture rather than reusing the current package-file/distribution-metadata checks;
- smoke failures become harder to diagnose than with a normal Python executable plus package tree;
- it creates a second backend launch model instead of wiring the existing managed backend contract.

A freezer can be reconsidered only after it proves metadata-preserving behavior equivalent to the real runtime tree and keeps the same plugin catalog evidence.

### Default-enable managed mode before runtime payloads exist

Do not make managed mode the default in the current technical preview. The current package intentionally has no `resources/backend/python/` or `resources/backend/app/` payloads, so default-managed startup would fail or depend on implicit host Python state.

### Treat package hashes as publisher identity

Do not describe package-file SHA-256 manifests, local HMAC sidecars, or bundled-runtime hashes as external publisher verification. They are artifact integrity and local approval evidence unless a future registry/CA/transparency system is designed and tested.

## Required manifest evolution

When a real runtime is bundled, `RELEASE-MANIFEST.json` and `BACKEND-RUNTIME-LAYOUT.json` should record at least:

- `technical_preview` / `consumer_installer` boundary;
- `backend_mode` and whether managed mode is default;
- `bundled_python: true`;
- Python executable relative path;
- Python version and architecture;
- backend app cwd relative path;
- Chronicle X package version or source commit;
- package file count and total bytes;
- key SHA-256 entries for launch/security/readiness artifacts;
- runtime tree manifest hash, including selected Python runtime files and installed `*.dist-info` metadata;
- whether clean-machine startup was verified;
- whether installer/signing/update gates exist.

The smoke gate must independently recompute these values where practical, rather than trusting packager intent.

## CI and release gates

A bundled-runtime pull request should add or update tests in this order:

1. Electron unit/security tests for packaged managed command/cwd/path resolution.
2. Packager dry-run assertions for runtime layout manifest fields.
3. Package smoke assertions for real `resources/backend/python/` and `resources/backend/app/` presence only when `bundled_python: true`.
4. Backend startup smoke using the bundled Python executable.
5. Existing-package verification with `-SkipPackageBuild` against the generated bundled package.
6. Optional produced-EXE readiness smoke using the bundled managed backend.
7. Clean-machine or isolated-runner verification before any README wording says no preinstalled backend is required.

The existing Windows CI ordering should remain conceptually intact:

```text
Smoke-test Windows packaged technical preview
Verify existing Windows technical-preview package
Upload Windows technical-preview package
```

For bundled-runtime releases, the first two steps must prove the bundled runtime path rather than only the external-backend path.

## Documentation updates required when implemented

When each phase lands, update these files together:

- `README.md` distribution status and documentation map if needed;
- `docs/distribution.md` runtime/package status;
- `docs/release-checklist.md` allowed and disallowed release claims;
- `docs/privacy-security.md` if the runtime or plugin boundary changes;
- `docs/roadmap.md` to move the milestone from future work to delivered evidence;
- package-local `README.txt` generation in `scripts/package-desktop-preview.ps1`;
- release manifest and smoke assertions in `scripts/smoke-package-preview.ps1`.

Documentation must continue to say that trusted plugins run as the same OS user unless an OS/container sandbox backend is actually implemented and selected.