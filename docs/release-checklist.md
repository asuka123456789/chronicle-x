# Release checklist

Chronicle X releases must be evidence-driven. This checklist records the minimum proof required before sharing a Windows technical-preview artifact, and the extra gates required before any future consumer installer claim.

The current downloadable artifact is a **technical-preview folder**, not an installer:

```text
chroniclex-win32-x64-technical-preview
```

Use this checklist whenever a maintainer publishes, downloads, mirrors, or hands the artifact to an internal or technical tester.

## 1. Identify the exact candidate

Record these values before testing or sharing a package:

- repository: `https://github.com/asuka123456789/chronicle-x`
- workflow: `ci`
- branch: `main`, unless a pre-release explicitly names another branch
- commit SHA: the `headSha` from the successful workflow run
- run URL: the GitHub Actions run that produced the artifact
- artifact name: `chroniclex-win32-x64-technical-preview`
- artifact type: portable Windows technical-preview folder

Query the latest matching run for a known commit:

```powershell
$sha = (git rev-parse HEAD).Trim()
gh run list --workflow ci.yml --branch main --commit $sha --limit 3 `
  --json databaseId,headSha,status,conclusion,url `
  --jq '.[] | {databaseId, headSha, status, conclusion, url}'
```

Do not hand off an artifact when the run is still queued or in progress, when the run conclusion is not `success`, or when the run `headSha` does not match the commit being described.

## 2. Required CI gates

The successful `ci` run must include all three jobs:

- `backend`
- `frontend`
- `desktop-package-windows`

The Windows package job must prove this order before upload:

1. `Smoke-test Windows packaged technical preview`
2. `Verify existing Windows technical-preview package`
3. `Upload Windows technical-preview package`

The second step is important: it runs `scripts/smoke-package-preview.ps1 -SkipPackageBuild`, so it verifies the already produced package folder instead of rebuilding it.

Confirm artifact metadata after the run succeeds:

```powershell
gh api repos/asuka123456789/chronicle-x/actions/runs/<run-id>/artifacts `
  --jq '{total_count, artifacts: [.artifacts[] | {name, size_in_bytes, expired}]}'
```

Expected properties:

- `total_count` includes one artifact named `chroniclex-win32-x64-technical-preview`;
- `expired` is `false`;
- `size_in_bytes` is non-zero and plausible for an Electron preview folder.

## 3. Download and inspect the artifact

Download into a clean temporary directory:

```powershell
$artifactRoot = Join-Path $env:TEMP "chroniclex-ci-artifact-check"
Remove-Item -LiteralPath $artifactRoot -Recurse -Force -ErrorAction SilentlyContinue
gh run download <run-id> -n chroniclex-win32-x64-technical-preview -D $artifactRoot
Get-ChildItem -LiteralPath $artifactRoot
```

After extraction, the package folder must contain at least:

```text
Chronicle X.exe
Start-ChronicleX.ps1
README.txt
RELEASE-MANIFEST.json
resources/app/
resources/backend/BACKEND-RUNTIME-LAYOUT.json
```

The manifest must continue to describe the current boundary:

```json
{
  "technical_preview": true,
  "consumer_installer": false,
  "backend_mode": "external",
  "bundled_python": false,
  "requires_preinstalled_backend": true,
  "requires_python": ">=3.11",
  "default_data_root_win32": "%LOCALAPPDATA%/ChronicleX"
}
```

For the current milestone, `resources/backend/python/` and `resources/backend/app/` must remain absent. `resources/backend/BACKEND-RUNTIME-LAYOUT.json` is a future bundled-runtime layout contract, not evidence that the runtime is already bundled.

Use this path notation consistently: `RELEASE-MANIFEST.json` stores `default_data_root_win32` with forward slashes (`%LOCALAPPDATA%/ChronicleX`) because it is a machine-readable manifest value, while tester-facing PowerShell prose may use the native Windows spelling `%LOCALAPPDATA%\ChronicleX`.

## 4. Verify an already downloaded package

From a repository checkout, validate the downloaded package without rebuilding it:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\smoke-package-preview.ps1 `
  -SkipPackageBuild `
  -ReleaseRoot <parent-of-package-folder> `
  -PackageName ChronicleX-win32-x64-technical-preview `
  -DataRoot <temp-path>
```

A correct existing-package verification prints these key facts:

```text
Build package: False
Skipping package build; verifying existing packaged technical preview.
Packaged preview artifact structure is valid.
Packaged preview smoke test passed.
```

If the package folder is missing, the verifier must fail fast with:

```text
Cannot verify existing packaged preview because package path is missing
```

That failure is intentional. Do not replace it with an implicit rebuild; doing so would make downloaded-artifact verification dishonest.

## 5. Optional packaged desktop readiness smoke

For a stronger pre-handoff check on a Windows machine with the backend installed in the active Python environment, run the optional desktop readiness smoke:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\smoke-package-preview.ps1 `
  -SkipPackageBuild `
  -LaunchDesktop `
  -ReleaseRoot <parent-of-package-folder> `
  -PackageName ChronicleX-win32-x64-technical-preview `
  -DataRoot <temp-path>
```

Or from inside the package folder:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\Start-ChronicleX.ps1 `
  -SmokeTest `
  -DesktopSmokeTest `
  -DataRoot <temp-path>
```

The readiness marker should report renderer-probe fields such as:

- `rendererProbe.documentTitle`
- `rendererProbe.hasRootElement`
- `rendererProbe.headlineText`
- `rendererProbe.mainTextPreview`

This smoke proves rendered packaged DOM readiness. It is not yet a full UI interaction automation suite.

## 6. Tester handoff notes

When sharing the current artifact, include these statements plainly:

- This is a Windows technical-preview folder, not a signed installer.
- Python 3.11+ must be available.
- The Chronicle X backend must already be installed in the active Python environment.
- Runtime data defaults to `%LOCALAPPDATA%\ChronicleX` unless `-DataRoot`, `-DatabasePath`, `CHRONICLEX_HOME`, or `CHRONICLEX_DB` overrides it.
- The launcher starts a loopback-only local API and should not require LAN/public API exposure.
- Testers should start with a temporary or explicitly chosen data root when evaluating release candidates.

A minimal tester command from inside the package folder is:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\Start-ChronicleX.ps1 -DataRoot <chosen-data-root>
```

For smoke-only validation without opening the desktop UI:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\Start-ChronicleX.ps1 -SmokeTest -DataRoot <temp-path>
```

## 7. Failure triage bundle

For package smoke failures, collect and review these first:

- the exact commit SHA and GitHub Actions run URL;
- the downloaded artifact name and extraction path;
- `RELEASE-MANIFEST.json`;
- package-local `README.txt`;
- `<data-root>/desktop-package-startup.json`;
- `<data-root>/desktop-ready.json`, when desktop readiness was requested;
- `<data-root>/desktop-ready.json.log`, when present;
- `<data-root>/logs/desktop-package-api.out.log`;
- `<data-root>/logs/desktop-package-api.err.log`;
- the smoke script's bounded `netstat` and Chronicle/Python/Electron/Node process snapshots.

Avoid asking testers for unrelated user directories, OS credential stores, browser secrets, or personal documents when triaging package infrastructure failures.

## 8. Claims that are allowed today

Maintainers may say:

- Chronicle X supports source-tree technical preview workflows.
- Chronicle X publishes a CI-built Windows packaged technical-preview folder.
- CI verifies package structure, static packaged security contracts, release manifest integrity, backend launcher smoke, existing-package verification, and artifact upload.
- The artifact is suitable for developers or internal technical testers who can satisfy the backend prerequisite.

## 9. Claims that are not allowed yet

Do not describe the current artifact as any of the following:

- consumer-ready installer;
- signed release;
- auto-updating desktop app;
- no-Python clean-machine install;
- bundled backend runtime;
- OS-sandboxed collector platform;
- uninstall/migration-safe consumer product.

Those claims require additional implementation and release evidence.

## 10. Gates before consumer installer readiness

Before a future release is marketed as a normal double-click desktop app, the pipeline must prove:

- a bundled or reliably installed Python backend runtime;
- packaged managed backend startup by default, without widening loopback Host/CORS guardrails;
- clean-machine startup without a preinstalled editable checkout;
- installer generation such as `.msi`, NSIS, or an equivalent platform installer;
- code signing and installer integrity expectations for the target platform;
- update and rollback behavior;
- uninstall and data-retention policy;
- migration behavior for existing `%LOCALAPPDATA%\ChronicleX` databases and logs;
- deeper packaged UI automation beyond the current DOM readiness probe;
- no leakage of document preview bodies, raw image bytes, plugin provenance keys, or unrelated parent-process environment secrets in logs.

See [docs/bundled-runtime.md](bundled-runtime.md) for the bundled Python runtime architecture constraints behind these gates.

Until those gates exist and pass in CI or a documented release workflow, keep README, distribution docs, package manifests, and tester instructions explicit that the artifact is a technical preview.
