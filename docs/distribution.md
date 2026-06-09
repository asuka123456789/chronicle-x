# Distribution and runtime data contract

Chronicle X is currently a source-tree technical preview, not a packaged consumer installer. This document records the runtime contracts that must stay stable as the project moves from source preview to signed desktop releases.

## Current distribution status

The current verified path is:

1. install backend and frontend dependencies from the repository;
2. run `scripts/start-desktop-preview.ps1`;
3. the launcher starts a loopback-only API when needed;
4. Electron connects to that local API;
5. `scripts/verify.ps1` proves the launcher command path with `-DryRun`, proves backend startup with `-SmokeTest -ApiPort 0`, verifies the generated `<data-root>/desktop-preview-startup.json` diagnostics, and runs an occupied-port failure smoke so source preview startup failures keep durable diagnostics.

This is suitable for technical testers who can work from a repository checkout. It is not yet a double-click installer, signed release, auto-updating app, or bundled Python backend runtime.

The Windows CI job uploads the same smoke-tested folder as the `chroniclex-win32-x64-technical-preview` artifact after the package smoke gate passes and the same folder is rechecked through the existing-package `-SkipPackageBuild` smoke path. That artifact is a verified technical-preview folder, not an installer; it still requires the Python backend prerequisite described below.

To consume the CI artifact from a successful `ci` run, download `chroniclex-win32-x64-technical-preview` from the run's **Artifacts** panel or with GitHub CLI:

```powershell
$artifactRoot = Join-Path $env:TEMP "chroniclex-ci-artifact-check"
Remove-Item -LiteralPath $artifactRoot -Recurse -Force -ErrorAction SilentlyContinue
gh run download <run-id> -n chroniclex-win32-x64-technical-preview -D $artifactRoot
Get-ChildItem -LiteralPath $artifactRoot
```

After extraction, the folder should contain `Chronicle X.exe`, `Start-ChronicleX.ps1`, `README.txt`, `RELEASE-MANIFEST.json`, packaged renderer/Electron files under `resources/app/`, and `resources/backend/BACKEND-RUNTIME-LAYOUT.json`. Run the package-local smoke test from inside the extracted folder with an isolated data root before sharing it with a tester:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\Start-ChronicleX.ps1 -SmokeTest -DataRoot <temp-path>
```

From a repository checkout, verify an already extracted package folder without rebuilding it by pointing the smoke script at that folder's release root and passing `-SkipPackageBuild`:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\smoke-package-preview.ps1 `
  -SkipPackageBuild `
  -ReleaseRoot <parent-of-package-folder> `
  -PackageName ChronicleX-win32-x64-technical-preview `
  -DataRoot <temp-path>
```

See [docs/release-checklist.md](release-checklist.md) for the maintainer-facing pre-handoff checklist that ties CI run identity, artifact download, existing-package verification, and allowed release claims together.
See [docs/bundled-runtime.md](bundled-runtime.md) for the future bundled Python runtime design constraints and clean-machine release gates.

## Runtime data locations

Runtime state must not implicitly depend on the repository checkout. The default data contract is:

1. `CHRONICLEX_DB` wins when set and points to the exact SQLite database file.
2. Otherwise `CHRONICLEX_HOME` wins when set and acts as the Chronicle X runtime data root.
3. Otherwise Chronicle X uses a per-user platform data directory:
   - Windows: `%LOCALAPPDATA%\ChronicleX`
   - macOS: `~/Library/Application Support/ChronicleX`
   - Linux/Unix: `$XDG_DATA_HOME/chroniclex`, or `~/.local/share/chroniclex` when `XDG_DATA_HOME` is unset

The default database file is:

```text
<data-root>/chroniclex.sqlite3
```

The default log directory is:

```text
<data-root>/logs/
```

The source-tree desktop launcher also writes startup diagnostics to:

```text
<data-root>/desktop-preview-startup.json
```

That file records healthy states such as `api_healthy` plus failure states such as `api_startup_failed` with the captured launcher error, so source-tree preview failures can be triaged from the data root after the console exits.

The Windows technical preview launcher follows this contract by default. It also accepts:

- `-DataRoot <path>` to choose a runtime data root for the preview;
- `-DatabasePath <path>` to choose an explicit SQLite file;
- `-SmokeTest -ApiPort 0` to start only the API on an ephemeral loopback port and clean it up.

Source examples may still pass explicit repository-local paths such as `.chroniclex/chroniclex.sqlite3` when the goal is repeatable developer experimentation. Packaged releases must prefer the per-user runtime contract above.

## Backend bootstrap modes

Electron defaults to an **external backend** mode for the source-tree preview: the PowerShell launcher starts the local API and Electron connects to `CHRONICLEX_API_BASE_URL`.

For future packaged builds, Electron also has a tested **managed backend** bootstrap contract. It is opt-in through:

```text
CHRONICLEX_DESKTOP_BACKEND_MODE=managed
```

Managed mode builds a backend launch spec from the same loopback API origin and runtime data root contract:

- command: `CHRONICLEX_BACKEND_COMMAND`, defaulting to `python` in source/dev contexts or to a bundled runtime under `<resources>/backend/python/` when Electron passes packaged resources;
- working directory: `CHRONICLEX_BACKEND_CWD`, defaulting to the Electron process cwd in source/dev contexts or `<resources>/backend/app/` for packaged resources;
- API origin: `CHRONICLEX_API_BASE_URL`, which must be an explicit `http://` loopback origin with a port;
- data root: `CHRONICLEX_HOME` when set, otherwise Electron `userData`;
- logs: `<data-root>/logs/desktop-backend.out.log` and `<data-root>/logs/desktop-backend.err.log`;
- readiness: `/health` must answer before the desktop window opens.

Packaged managed mode uses this staged backend resource layout when no explicit command/cwd override is set:

```text
<electron resources>/backend/
  python/python.exe          # Windows
  python/bin/python3         # macOS/Linux
  app/                       # installed Chronicle X backend package/runtime files
```

`CHRONICLEX_BACKEND_RESOURCE_DIR` may override the Electron resources root for release-smoke tests or custom installers. The current packaged technical-preview folder still uses external backend mode because it does not bundle this runtime yet.

Unknown backend modes, non-loopback API origins, missing API ports, HTTPS managed origins, and invalid readiness timeouts fail closed. Managed mode does not by itself bundle Python or create an installer; it is the startup contract that a future packaging pipeline must wire to a bundled or installed backend runtime.


## Windows technical-preview package

The first packaged milestone is a **Windows technical-preview folder**, not a consumer installer. It packages the built Electron runtime and renderer into a portable directory and adds a launcher that starts the already-installed Python backend before opening the desktop shell.

Build it from a Windows checkout with frontend dependencies installed:

```powershell
.\scripts\package-desktop-preview.ps1 -Force
```

or from the frontend workspace:

```powershell
cd frontend
npm run package:preview:win -- -Force
```

The output defaults to:

```text
release/ChronicleX-win32-x64-technical-preview/
```

Start the packaged technical preview with:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\Start-ChronicleX.ps1
```

Smoke-test the packaged artifact without opening the desktop shell; the same backend-only package smoke runs in GitHub Actions on Windows:

```powershell
.\scripts\smoke-package-preview.ps1
```

or from the frontend workspace:

```powershell
cd frontend
npm run package:preview:win:smoke
npm run package:preview:win:verify-existing  # verify an already built/downloaded package folder
npm run package:preview:win:smoke:ui  # opt-in produced-EXE rendered-readiness smoke
```

The repository smoke script checks package structure and packaged static security contracts before starting the backend: `Chronicle X.exe`, `Start-ChronicleX.ps1`, Electron `resources/app/package.json`, renderer assets, Electron main/preload/backend/security modules, Electron locale files, renderer `index.html` CSP and relative `file://` asset paths, preload bridge scope, loopback backend bootstrap strings, packaged desktop readiness module, release manifest metadata/hashes, release manifest renderer asset/readiness-probe contract fields, recomputed key-artifact SHA-256 values, recomputed package file-count/byte totals, absence of repository-local runtime databases/logs, and the packaged launcher startup diagnostics written to `<data-root>/desktop-package-startup.json`. By default it does not open a desktop window; pass `-LaunchDesktop` to start the produced EXE, wait for its `CHRONICLEX_DESKTOP_READY_FILE` rendered-readiness marker within `-DesktopStartupTimeoutSeconds`, assert the marker's renderer probe observed the packaged DOM (`Chronicle X` title, renderer root, homepage headline, and reconstruction panel text), then clean it up. If packaging, backend startup, or optional desktop readiness fails, the wrapper prints the package path, data root, backend stdout/stderr tails, startup diagnostics, readiness marker/trace tails, bounded `netstat` entries for the target API port, and a bounded Chronicle/Python/Electron/Node process snapshot before rethrowing the original failure. The package-local launcher can still be smoke-tested directly when a package already exists:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\Start-ChronicleX.ps1 -SmokeTest -DataRoot <temp-path>
powershell -NoProfile -ExecutionPolicy Bypass -File .\Start-ChronicleX.ps1 -SmokeTest -DesktopSmokeTest -DataRoot <temp-path>
```

The package includes `RELEASE-MANIFEST.json`, a machine-readable manifest with schema version, package name, source commit when available, technical-preview/non-installer flags, external-backend/bundled-Python flags, preinstalled-backend/Python prerequisites, relative file renderer asset contract, optional desktop readiness probe expectations, total file count/bytes, and SHA-256 entries for the key launch/security/readiness artifacts. The smoke gate independently recomputes those key hashes plus the package totals and asserts the preview/prerequisite fields, so the manifest is evidence about the artifact, not just packager intent. The package-local `README.txt` records quick start, backend prerequisites, runtime-data isolation, smoke-test commands, GitHub Actions artifact identity, `desktop-ready.json.rendererProbe` troubleshooting fields, and the current non-installer limitations. Repository smoke failures should be triaged from the emitted data-root diagnostics first, especially `<data-root>/desktop-package-startup.json`, `<data-root>/logs/desktop-package-api.err.log`, `<data-root>/desktop-ready.json`, `<data-root>/desktop-ready.json.log`, the target-port `netstat` section, and the matching-process snapshot. This package is useful for internal testers because it no longer requires running Electron from `frontend/node_modules` directly. It still requires the Python backend to be installed in the active Python environment, for example:

```powershell
python -m pip install -e <repo-root>
```

The package launcher keeps the same loopback and runtime-data contract as `scripts/start-desktop-preview.ps1`: it sets `CHRONICLEX_API_BASE_URL`, uses external backend mode, stores data under `%LOCALAPPDATA%\ChronicleX` by default, writes backend logs under the runtime data root, and cleans up the API process that it starts. Its `-SmokeTest` mode verifies packaged launcher/backend startup without opening the desktop UI unless `-DesktopSmokeTest` is also supplied.

This milestone intentionally avoids pretending to be a final release. It does not bundle Python, sign an installer, or provide auto-update. The next packaging milestone should replace the external-backend launcher with a managed bundled runtime and extend the current readiness-marker smoke into packaged Electron UI automation that asserts specific rendered UI state.

The package also includes `resources/backend/BACKEND-RUNTIME-LAYOUT.json`. This is a release-gated layout contract for the next bundled-backend milestone, not a bundled runtime claim. In the current technical preview it records `status: "not_bundled"`, `backend_mode: "external"`, `bundled_python: false`, and the future managed-runtime locations (`resources/backend/python/python.exe` on Windows, `resources/backend/python/bin/python3` on POSIX, and `resources/backend/app` for the installed Chronicle X backend package). The smoke test requires this manifest while also requiring the actual `resources/backend/python` and `resources/backend/app` payload directories to be absent until a real bundled runtime is generated and tested.

On Windows, `Start-ChronicleX.ps1` also mirrors the packaged Electron main/preload files and renderer `dist` into the selected Chronicle X data root before launching the desktop shell, then passes those ASCII-safe paths through `CHRONICLEX_ELECTRON_MAIN_DIR` and `CHRONICLEX_RENDERER_DIST_DIR`. This keeps the technical preview reproducible from non-ASCII package paths while preserving the real package contents as the release artifact source of truth.

## Packaged-release gates

Before Chronicle X is handed to non-technical users as a packaged desktop app, the release pipeline must prove:

- the Electron shell and backend runtime are installed or bundled together;
- the local API starts on loopback only and preserves Host/CORS guardrails;
- managed backend startup uses the documented launch spec and shuts down the child process on app quit;
- the packaged app uses the runtime data contract above rather than the repository checkout;
- installer/update artifacts are signed where the target platform expects it;
- release smoke tests execute the packaged artifact structure, packaged security contracts, backend launcher, produced EXE readiness marker with concrete renderer DOM probes, and ultimately deeper packaged Electron UI interactions, not only source-tree commands;
- logs do not expose document preview bodies, raw image bytes, plugin provenance keys, or unrelated parent-process environment secrets;
- uninstall/update behavior does not silently delete user databases without an explicit migration/retention policy.

## Non-goals for the current technical preview

The current source-tree launcher deliberately does not claim:

- OS-level collector sandboxing;
- external publisher identity verification;
- signed installer integrity;
- bundled Python runtime availability;
- automatic updates;
- consumer-grade uninstall/migration behavior.

Those boundaries must remain visible in README and roadmap language until the corresponding packaged artifacts and tests exist.
