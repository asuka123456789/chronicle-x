param(
  [string]$ReleaseRoot = "release",
  [string]$PackageName = "ChronicleX-win32-x64-technical-preview",
  [string]$DataRoot = "",
  [int]$ApiPort = 8011,
  [int]$ApiStartupTimeoutSeconds = 45,
  [int]$DesktopStartupTimeoutSeconds = 20,
  [switch]$SkipBuild,
  [switch]$SkipPackageBuild,
  [switch]$DryRun,
  [switch]$LaunchDesktop,
  [switch]$KeepDataRoot
)

$ErrorActionPreference = "Stop"

function Resolve-RepoRoot {
  return (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
}

function Resolve-ConfiguredPath {
  param(
    [Parameter(Mandatory = $true)][string]$PathValue,
    [Parameter(Mandatory = $true)][string]$BasePath
  )

  if ([System.IO.Path]::IsPathRooted($PathValue)) {
    return [System.IO.Path]::GetFullPath($PathValue)
  }
  return [System.IO.Path]::GetFullPath((Join-Path $BasePath $PathValue))
}

function Assert-SafeTempPath {
  param([Parameter(Mandatory = $true)][string]$PathValue)

  $resolvedPath = [System.IO.Path]::GetFullPath($PathValue)
  $tempRoot = [System.IO.Path]::GetFullPath([System.IO.Path]::GetTempPath())
  if (-not $resolvedPath.StartsWith($tempRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "Refusing to clean a generated smoke-test data root outside the temp directory: $resolvedPath"
  }
}

function Invoke-Checked {
  param(
    [Parameter(Mandatory = $true)][scriptblock]$Command,
    [Parameter(Mandatory = $true)][string]$Description
  )

  Write-Host $Description
  & $Command
  if ($LASTEXITCODE -ne 0) {
    throw "$Description failed with exit code $LASTEXITCODE"
  }
}

function Get-LogTail {
  param(
    [Parameter(Mandatory = $true)][string]$PathValue,
    [int]$LineCount = 80
  )

  if (-not (Test-Path -LiteralPath $PathValue)) {
    return "<missing: $PathValue>"
  }

  $content = Get-Content -LiteralPath $PathValue -Tail $LineCount -ErrorAction SilentlyContinue
  if ($null -eq $content) {
    return "<empty: $PathValue>"
  }
  return ($content -join [Environment]::NewLine)
}

function Get-CommandOutput {
  param(
    [Parameter(Mandatory = $true)][scriptblock]$Command,
    [Parameter(Mandatory = $true)][string]$MissingValue
  )

  try {
    $output = & $Command 2>&1
    if ($null -eq $output) {
      return $MissingValue
    }

    $text = ($output | Out-String).Trim()
    if ([string]::IsNullOrWhiteSpace($text)) {
      return $MissingValue
    }

    return $text
  }
  catch {
    return "<diagnostic command failed: $($_.Exception.Message)>"
  }
}

function Get-PortDiagnostics {
  param([Parameter(Mandatory = $true)][int]$Port)

  $escapedPort = [regex]::Escape($Port.ToString())
  Get-CommandOutput `
    -MissingValue "<no netstat entries for port $Port>" `
    -Command {
      netstat -ano |
        Select-String -Pattern "(:$escapedPort\s)" |
        Select-Object -First 20 |
        ForEach-Object { $_.Line }
    }
}

function Get-ProcessDiagnostics {
  try {
    $processes = Get-Process |
      Where-Object { $_.ProcessName -match "python|electron|Chronicle|node" } |
      Sort-Object ProcessName, Id |
      Select-Object -First 40 Id, ProcessName, Path

    if ($null -eq $processes) {
      return "<no matching python/electron/node/chronicle processes>"
    }

    $text = ($processes | Format-Table -AutoSize | Out-String).Trim()
    if ([string]::IsNullOrWhiteSpace($text)) {
      return "<no matching python/electron/node/chronicle processes>"
    }

    return $text
  }
  catch {
    return "<process diagnostic failed: $($_.Exception.Message)>"
  }
}

function Write-SmokeFailureDiagnostics {
  param(
    [Parameter(Mandatory = $true)][string]$PackagePath,
    [Parameter(Mandatory = $true)][string]$DataRoot,
    [Parameter(Mandatory = $true)][int]$ApiPort
  )

  Write-Warning "Packaged preview smoke failed. Diagnostic paths:"
  Write-Warning "  package: $PackagePath"
  Write-Warning "  data root: $DataRoot"
  Write-Warning "  API port: $ApiPort"

  $diagnosticFiles = @(
    (Join-Path $DataRoot "logs/desktop-package-api.out.log"),
    (Join-Path $DataRoot "logs/desktop-package-api.err.log"),
    (Join-Path $DataRoot "desktop-package-startup.json"),
    (Join-Path $DataRoot "desktop-ready.json"),
    (Join-Path $DataRoot "desktop-ready.json.log")
  )

  foreach ($diagnosticFile in $diagnosticFiles) {
    Write-Warning "--- tail: $diagnosticFile ---"
    Write-Warning (Get-LogTail -PathValue $diagnosticFile)
  }

  Write-Warning "--- netstat entries for API port $ApiPort ---"
  Write-Warning (Get-PortDiagnostics -Port $ApiPort)
  Write-Warning "--- matching process snapshot ---"
  Write-Warning (Get-ProcessDiagnostics)
}

function Assert-PathExists {
  param(
    [Parameter(Mandatory = $true)][string]$PathValue,
    [Parameter(Mandatory = $true)][string]$Description
  )

  if (-not (Test-Path -LiteralPath $PathValue)) {
    throw "$Description is missing: $PathValue"
  }
}

function Assert-PathMissing {
  param(
    [Parameter(Mandatory = $true)][string]$PathValue,
    [Parameter(Mandatory = $true)][string]$Description
  )

  if (Test-Path -LiteralPath $PathValue) {
    throw "$Description must not be packaged: $PathValue"
  }
}

function Get-FileSha256 {
  param([Parameter(Mandatory = $true)][string]$PathValue)

  $stream = [System.IO.File]::OpenRead($PathValue)
  $sha256 = [System.Security.Cryptography.SHA256]::Create()
  try {
    $hashBytes = $sha256.ComputeHash($stream)
    return [System.BitConverter]::ToString($hashBytes).Replace("-", "").ToLowerInvariant()
  }
  finally {
    $sha256.Dispose()
    $stream.Dispose()
  }
}

function Assert-ManifestArtifactMatchesFile {
  param(
    [Parameter(Mandatory = $true)][string]$PackagePath,
    [Parameter(Mandatory = $true)]$Entry
  )

  if ([string]::IsNullOrWhiteSpace($Entry.path)) {
    throw "Release manifest key artifact is missing a path."
  }
  if ([System.IO.Path]::IsPathRooted([string]$Entry.path)) {
    throw "Release manifest key artifact path must be package-relative: $($Entry.path)"
  }

  $artifactPath = Join-Path $PackagePath ([string]$Entry.path)
  Assert-PathExists -PathValue $artifactPath -Description "Release manifest key artifact"

  $file = Get-Item -LiteralPath $artifactPath
  if ([int64]$Entry.bytes -ne [int64]$file.Length) {
    throw "Release manifest key artifact size mismatch for $($Entry.path): manifest=$($Entry.bytes) actual=$($file.Length)"
  }

  $actualSha256 = Get-FileSha256 -PathValue $artifactPath
  if ([string]$Entry.sha256 -ne $actualSha256) {
    throw "Release manifest key artifact sha256 mismatch for $($Entry.path): manifest=$($Entry.sha256) actual=$actualSha256"
  }
}

function Get-ReleaseManifestFileStats {
  param(
    [Parameter(Mandatory = $true)][string]$PackagePath,
    [Parameter(Mandatory = $true)][string]$ManifestPath
  )

  $files = @(Get-ChildItem -LiteralPath $PackagePath -File -Recurse -Force |
    Where-Object { -not $_.FullName.Equals($ManifestPath, [System.StringComparison]::OrdinalIgnoreCase) })
  $totalBytes = [int64]0
  foreach ($file in $files) {
    $totalBytes += [int64]$file.Length
  }

  return [ordered]@{
    file_count = $files.Count
    total_bytes = $totalBytes
  }
}

function Assert-DirectoryHasFiles {
  param(
    [Parameter(Mandatory = $true)][string]$PathValue,
    [Parameter(Mandatory = $true)][string]$Description
  )

  Assert-PathExists -PathValue $PathValue -Description $Description
  $firstFile = Get-ChildItem -LiteralPath $PathValue -File -Recurse -Force | Select-Object -First 1
  if ($null -eq $firstFile) {
    throw "$Description must contain files: $PathValue"
  }
}

function Assert-PackageManifest {
  param([Parameter(Mandatory = $true)][string]$ManifestPath)

  Assert-PathExists -PathValue $ManifestPath -Description "Packaged app manifest"
  $manifest = Get-Content -LiteralPath $ManifestPath -Raw | ConvertFrom-Json
  if ($manifest.name -ne "chroniclex-desktop-package") {
    throw "Packaged app manifest has unexpected name: $($manifest.name)"
  }
  if ($manifest.type -ne "module") {
    throw "Packaged app manifest must preserve ESM module type, got: $($manifest.type)"
  }
  if ($manifest.main -ne "dist-electron/electron/main.js") {
    throw "Packaged app manifest points to unexpected main entry: $($manifest.main)"
  }
}

function Assert-FileContains {
  param(
    [Parameter(Mandatory = $true)][string]$PathValue,
    [Parameter(Mandatory = $true)][string]$Needle,
    [Parameter(Mandatory = $true)][string]$Description
  )

  Assert-PathExists -PathValue $PathValue -Description $Description
  $content = Get-Content -LiteralPath $PathValue -Raw
  if (-not $content.Contains($Needle)) {
    throw "$Description must contain '$Needle': $PathValue"
  }
}

function Assert-FileDoesNotContain {
  param(
    [Parameter(Mandatory = $true)][string]$PathValue,
    [Parameter(Mandatory = $true)][string]$Needle,
    [Parameter(Mandatory = $true)][string]$Description
  )

  Assert-PathExists -PathValue $PathValue -Description $Description
  $content = Get-Content -LiteralPath $PathValue -Raw
  if ($content.Contains($Needle)) {
    throw "$Description must not contain '$Needle': $PathValue"
  }
}

function Assert-PackagedCsp {
  param([Parameter(Mandatory = $true)][string]$IndexPath)

  Assert-FileContains -PathValue $IndexPath -Needle 'http-equiv="Content-Security-Policy"' -Description "Packaged renderer entry"
  Assert-FileContains -PathValue $IndexPath -Needle 'src="./assets/' -Description "Packaged renderer asset paths"
  Assert-FileContains -PathValue $IndexPath -Needle 'href="./assets/' -Description "Packaged renderer asset paths"
  Assert-FileDoesNotContain -PathValue $IndexPath -Needle 'src="/assets/' -Description "Packaged renderer asset paths"
  Assert-FileDoesNotContain -PathValue $IndexPath -Needle 'href="/assets/' -Description "Packaged renderer asset paths"
  Assert-FileContains -PathValue $IndexPath -Needle "default-src 'self'" -Description "Packaged renderer CSP"
  Assert-FileContains -PathValue $IndexPath -Needle "script-src 'self'" -Description "Packaged renderer CSP"
  Assert-FileContains -PathValue $IndexPath -Needle "object-src 'none'" -Description "Packaged renderer CSP"
  Assert-FileContains -PathValue $IndexPath -Needle "base-uri 'none'" -Description "Packaged renderer CSP"
  Assert-FileContains -PathValue $IndexPath -Needle "frame-ancestors 'none'" -Description "Packaged renderer CSP"
  Assert-FileContains -PathValue $IndexPath -Needle "http://127.0.0.1:8000" -Description "Packaged renderer CSP"
  Assert-FileContains -PathValue $IndexPath -Needle "http://localhost:8000" -Description "Packaged renderer CSP"
  Assert-FileContains -PathValue $IndexPath -Needle "http://[::1]:8000" -Description "Packaged renderer CSP"
  Assert-FileDoesNotContain -PathValue $IndexPath -Needle "https://cdn." -Description "Packaged renderer entry"
  Assert-FileDoesNotContain -PathValue $IndexPath -Needle "http://cdn." -Description "Packaged renderer entry"
  Assert-FileDoesNotContain -PathValue $IndexPath -Needle "http://unpkg.com" -Description "Packaged renderer entry"
  Assert-FileDoesNotContain -PathValue $IndexPath -Needle "https://unpkg.com" -Description "Packaged renderer entry"
}

function Assert-PackagedReadme {
  param([Parameter(Mandatory = $true)][string]$ReadmePath)

  Assert-FileContains -PathValue $ReadmePath -Needle "chroniclex-win32-x64-technical-preview" -Description "Packaged preview README"
  Assert-FileContains -PathValue $ReadmePath -Needle "Python 3.11+" -Description "Packaged preview README"
  Assert-FileContains -PathValue $ReadmePath -Needle "external-backend preview" -Description "Packaged preview README"
  Assert-FileContains -PathValue $ReadmePath -Needle "GitHub Actions artifact" -Description "Packaged preview README"
  Assert-FileContains -PathValue $ReadmePath -Needle "not a consumer installer" -Description "Packaged preview README"
  Assert-FileContains -PathValue $ReadmePath -Needle "not a clean-machine bundle with an embedded Python runtime" -Description "Packaged preview README"
  Assert-FileContains -PathValue $ReadmePath -Needle "data root as its working directory" -Description "Packaged preview README"
  Assert-FileContains -PathValue $ReadmePath -Needle "-DesktopSmokeTest" -Description "Packaged preview README"
  Assert-FileContains -PathValue $ReadmePath -Needle "RELEASE-MANIFEST.json records package metadata and key artifact SHA-256 hashes" -Description "Packaged preview README"
  Assert-FileContains -PathValue $ReadmePath -Needle "rendererProbe.documentTitle" -Description "Packaged preview README"
  Assert-FileContains -PathValue $ReadmePath -Needle "rendererProbe.hasRootElement" -Description "Packaged preview README"
}

function Assert-PackagedElectronSecurityFiles {
  param([Parameter(Mandatory = $true)][string]$PathValue)

  $mainPath = Join-Path $PathValue "resources/app/dist-electron/electron/main.js"
  $pathsPath = Join-Path $PathValue "resources/app/dist-electron/electron/paths.js"
  $preloadPath = Join-Path $PathValue "resources/app/dist-electron/electron/preload.js"
  $readinessPath = Join-Path $PathValue "resources/app/dist-electron/electron/readiness.js"
  $securityPath = Join-Path $PathValue "resources/app/dist-electron/electron/security.js"
  $backendPath = Join-Path $PathValue "resources/app/dist-electron/electron/backend.js"

  Assert-FileContains -PathValue $mainPath -Needle "SECURE_WEB_PREFERENCES" -Description "Packaged Electron main entry"
  Assert-FileContains -PathValue $mainPath -Needle "writeDesktopReadyFile" -Description "Packaged Electron main entry"
  Assert-FileContains -PathValue $mainPath -Needle "resolveRendererDistDirectory" -Description "Packaged Electron main entry"
  Assert-FileContains -PathValue $mainPath -Needle "setPermissionRequestHandler" -Description "Packaged Electron main entry"
  Assert-FileContains -PathValue $mainPath -Needle "setWindowOpenHandler" -Description "Packaged Electron main entry"
  Assert-FileContains -PathValue $mainPath -Needle "isAllowedAppNavigation" -Description "Packaged Electron main entry"
  Assert-FileDoesNotContain -PathValue $mainPath -Needle "VITE_DEV_SERVER_URL=http" -Description "Packaged Electron main entry"

  Assert-FileContains -PathValue $preloadPath -Needle "contextBridge.exposeInMainWorld" -Description "Packaged Electron preload entry"
  Assert-FileContains -PathValue $preloadPath -Needle "chroniclex" -Description "Packaged Electron preload entry"
  Assert-FileContains -PathValue $preloadPath -Needle "selectDirectory" -Description "Packaged Electron preload entry"
  Assert-FileDoesNotContain -PathValue $preloadPath -Needle "ipcRenderer.send(" -Description "Packaged Electron preload entry"
  Assert-FileDoesNotContain -PathValue $preloadPath -Needle "ipcRenderer.on(" -Description "Packaged Electron preload entry"

  Assert-FileContains -PathValue $pathsPath -Needle "../../dist" -Description "Packaged Electron path module"
  Assert-FileContains -PathValue $pathsPath -Needle "CHRONICLEX_ELECTRON_MAIN_DIR" -Description "Packaged Electron path module"
  Assert-FileContains -PathValue $pathsPath -Needle "CHRONICLEX_RENDERER_DIST_DIR" -Description "Packaged Electron path module"
  Assert-FileContains -PathValue $readinessPath -Needle "CHRONICLEX_DESKTOP_READY_FILE" -Description "Packaged desktop readiness module"
  Assert-FileContains -PathValue $readinessPath -Needle "status" -Description "Packaged desktop readiness module"
  Assert-FileContains -PathValue $readinessPath -Needle "loadedUrl" -Description "Packaged desktop readiness module"
  Assert-FileContains -PathValue $readinessPath -Needle "rendererProbe" -Description "Packaged desktop readiness module"
  Assert-FileContains -PathValue $mainPath -Needle "collectRendererProbe" -Description "Packaged Electron main entry"

  Assert-FileContains -PathValue $securityPath -Needle "nodeIntegration: false" -Description "Packaged Electron security module"
  Assert-FileContains -PathValue $securityPath -Needle "contextIsolation: true" -Description "Packaged Electron security module"
  Assert-FileContains -PathValue $securityPath -Needle "sandbox: true" -Description "Packaged Electron security module"
  Assert-FileContains -PathValue $securityPath -Needle "DEFAULT_API_BASE_URL" -Description "Packaged Electron security module"
  Assert-FileContains -PathValue $securityPath -Needle "must use a loopback host" -Description "Packaged Electron security module"

  Assert-FileContains -PathValue $backendPath -Needle "CHRONICLEX_DESKTOP_BACKEND_MODE" -Description "Packaged backend bootstrap module"
  Assert-FileContains -PathValue $backendPath -Needle "CHRONICLEX_BACKEND_RESOURCE_DIR" -Description "Packaged backend bootstrap module"
  Assert-FileContains -PathValue $backendPath -Needle "resourcesPath" -Description "Packaged backend bootstrap module"
  Assert-FileContains -PathValue $backendPath -Needle "desktop-backend.out.log" -Description "Packaged backend bootstrap module"
}

function Assert-ReleaseManifest {
  param([Parameter(Mandatory = $true)][string]$PathValue)

  $manifestPath = Join-Path $PathValue "RELEASE-MANIFEST.json"
  Assert-PathExists -PathValue $manifestPath -Description "Release manifest"
  $manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
  if ($manifest.schema -ne "chroniclex.release-manifest.v1") {
    throw "Release manifest schema is unexpected: $($manifest.schema)"
  }
  if ($manifest.backend_mode -ne "external") {
    throw "Release manifest must record external backend mode for this technical preview."
  }
  if ($manifest.bundled_python -ne $false) {
    throw "Release manifest must not claim bundled Python for this technical preview."
  }
  if ($manifest.renderer_asset_base -ne "relative_file") {
    throw "Release manifest must record relative file:// renderer asset paths, got: $($manifest.renderer_asset_base)"
  }
  if ($null -eq $manifest.desktop_readiness_probe) {
    throw "Release manifest must record desktop readiness probe expectations."
  }
  if ($manifest.desktop_readiness_probe.schema -ne "chroniclex.desktop-readiness-probe.v1") {
    throw "Release manifest desktop readiness probe schema is unexpected: $($manifest.desktop_readiness_probe.schema)"
  }
  if ($manifest.desktop_readiness_probe.optional_smoke_flag -ne "-LaunchDesktop") {
    throw "Release manifest desktop readiness probe must point testers to -LaunchDesktop."
  }
  if ($manifest.desktop_readiness_probe.expected_document_title -ne "Chronicle X") {
    throw "Release manifest desktop readiness probe has unexpected document title: $($manifest.desktop_readiness_probe.expected_document_title)"
  }
  if ($manifest.desktop_readiness_probe.expected_headline -ne "Reconstruct your digital life from local evidence.") {
    throw "Release manifest desktop readiness probe has unexpected headline: $($manifest.desktop_readiness_probe.expected_headline)"
  }
  if ($manifest.app_executable -ne "Chronicle X.exe") {
    throw "Release manifest app executable is unexpected: $($manifest.app_executable)"
  }
  if ($manifest.launcher -ne "Start-ChronicleX.ps1") {
    throw "Release manifest launcher is unexpected: $($manifest.launcher)"
  }
  if ($manifest.technical_preview -ne $true) {
    throw "Release manifest must identify this package as a technical preview."
  }
  if ($manifest.consumer_installer -ne $false) {
    throw "Release manifest must not identify this package as a consumer installer."
  }
  if ($manifest.requires_preinstalled_backend -ne $true) {
    throw "Release manifest must record the external backend prerequisite."
  }
  if ($manifest.requires_python -ne ">=3.11") {
    throw "Release manifest must record the Python prerequisite, got: $($manifest.requires_python)"
  }
  if ($manifest.default_data_root_win32 -ne "%LOCALAPPDATA%/ChronicleX") {
    throw "Release manifest has unexpected Windows data-root contract: $($manifest.default_data_root_win32)"
  }
  if ([string]::IsNullOrWhiteSpace([string]$manifest.backend_install_hint)) {
    throw "Release manifest must include a backend install hint for external-backend previews."
  }
  if ($manifest.file_count -lt 1 -or $manifest.total_bytes -lt 1) {
    throw "Release manifest must include positive file_count and total_bytes."
  }
  $actualStats = Get-ReleaseManifestFileStats -PackagePath $PathValue -ManifestPath $manifestPath
  if ([int64]$manifest.file_count -ne [int64]$actualStats.file_count) {
    throw "Release manifest file_count mismatch: manifest=$($manifest.file_count) actual=$($actualStats.file_count)"
  }
  if ([int64]$manifest.total_bytes -ne [int64]$actualStats.total_bytes) {
    throw "Release manifest total_bytes mismatch: manifest=$($manifest.total_bytes) actual=$($actualStats.total_bytes)"
  }

  $requiredArtifacts = @(
    "Chronicle X.exe",
    "Start-ChronicleX.ps1",
    "README.txt",
    "resources/backend/BACKEND-RUNTIME-LAYOUT.json",
    "resources/app/package.json",
    "resources/app/dist/index.html",
    "resources/app/dist-electron/electron/main.js",
    "resources/app/dist-electron/electron/paths.js",
    "resources/app/dist-electron/electron/preload.js",
    "resources/app/dist-electron/electron/readiness.js",
    "resources/app/dist-electron/electron/security.js",
    "resources/app/dist-electron/electron/backend.js"
  )
  $artifactPaths = @($manifest.key_artifacts | ForEach-Object { $_.path })
  foreach ($artifactPath in $requiredArtifacts) {
    if ($artifactPaths -notcontains $artifactPath) {
      throw "Release manifest is missing key artifact: $artifactPath"
    }
    $entry = $manifest.key_artifacts | Where-Object { $_.path -eq $artifactPath } | Select-Object -First 1
    if ($entry.bytes -lt 1) {
      throw "Release manifest key artifact has invalid size: $artifactPath"
    }
    if (-not ($entry.sha256 -match "^[0-9a-f]{64}$")) {
      throw "Release manifest key artifact has invalid sha256: $artifactPath"
    }
    Assert-ManifestArtifactMatchesFile -PackagePath $PathValue -Entry $entry
  }

  return $manifest
}

function Assert-BackendRuntimeLayoutManifest {
  param(
    [Parameter(Mandatory = $true)][string]$PathValue,
    [Parameter(Mandatory = $true)]$ReleaseManifest
  )

  $manifestPath = Join-Path $PathValue "resources/backend/BACKEND-RUNTIME-LAYOUT.json"
  Assert-PathExists -PathValue $manifestPath -Description "Backend runtime layout manifest"
  $manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
  if ($manifest.schema -ne "chroniclex.backend-runtime-layout.v1") {
    throw "Backend runtime layout manifest schema is unexpected: $($manifest.schema)"
  }
  if ($ReleaseManifest.backend_mode -ne $manifest.backend_mode) {
    throw "Release manifest backend_mode ($($ReleaseManifest.backend_mode)) does not match backend runtime layout ($($manifest.backend_mode))."
  }
  if ($ReleaseManifest.bundled_python -ne $manifest.bundled_python) {
    throw "Release manifest bundled_python ($($ReleaseManifest.bundled_python)) does not match backend runtime layout ($($manifest.bundled_python))."
  }
  if ($manifest.status -ne "not_bundled") {
    throw "Backend runtime layout manifest must record not_bundled status for this technical preview."
  }
  if ($manifest.backend_mode -ne "external") {
    throw "Backend runtime layout manifest must record external backend mode for this technical preview."
  }
  if ($manifest.bundled_python -ne $false) {
    throw "Backend runtime layout manifest must not claim bundled Python for this technical preview."
  }
  if ($manifest.managed_backend_mode -ne "opt_in_only") {
    throw "Backend runtime layout manifest must keep managed backend opt-in only."
  }
  if ($manifest.resource_root -ne "resources/backend") {
    throw "Backend runtime layout manifest has unexpected resource root: $($manifest.resource_root)"
  }
  if ($manifest.python_command_win32 -ne "resources/backend/python/python.exe") {
    throw "Backend runtime layout manifest has unexpected Windows Python command: $($manifest.python_command_win32)"
  }
  if ($manifest.python_command_posix -ne "resources/backend/python/bin/python3") {
    throw "Backend runtime layout manifest has unexpected POSIX Python command: $($manifest.python_command_posix)"
  }
  if ($manifest.app_cwd -ne "resources/backend/app") {
    throw "Backend runtime layout manifest has unexpected app cwd: $($manifest.app_cwd)"
  }
  if ($manifest.app_package -ne "chroniclex") {
    throw "Backend runtime layout manifest has unexpected app package: $($manifest.app_package)"
  }

  $pythonRuntimePath = Join-Path $PathValue "resources/backend/python"
  $backendAppPath = Join-Path $PathValue "resources/backend/app"
  if ($manifest.bundled_python -eq $true) {
    Assert-DirectoryHasFiles -PathValue $pythonRuntimePath -Description "Bundled Python runtime directory"
    Assert-DirectoryHasFiles -PathValue $backendAppPath -Description "Bundled backend app directory"
  }
  else {
    Assert-PathMissing -PathValue $pythonRuntimePath -Description "Bundled Python runtime directory"
    Assert-PathMissing -PathValue $backendAppPath -Description "Bundled backend app directory"
  }
}

function Assert-NoRuntimeStateInPackage {
  param([Parameter(Mandatory = $true)][string]$PathValue)

  Assert-PathMissing -PathValue (Join-Path $PathValue ".chroniclex") -Description "Repository-local runtime directory"
  Assert-PathMissing -PathValue (Join-Path $PathValue "chroniclex.sqlite3") -Description "SQLite runtime database"
  Assert-PathMissing -PathValue (Join-Path $PathValue "desktop-preview-api.out.log") -Description "Desktop preview stdout log"
  Assert-PathMissing -PathValue (Join-Path $PathValue "desktop-preview-api.err.log") -Description "Desktop preview stderr log"

  $runtimeFiles = Get-ChildItem -LiteralPath $PathValue -Recurse -Force -File |
    Where-Object {
      $_.Name -match '\.(sqlite3|sqlite|db)$' -or
      $_.Name -in @("desktop-preview-api.out.log", "desktop-preview-api.err.log", "desktop-package-api.out.log", "desktop-package-api.err.log")
    }
  if ($null -ne ($runtimeFiles | Select-Object -First 1)) {
    $paths = ($runtimeFiles | Select-Object -First 10 | ForEach-Object { $_.FullName }) -join [Environment]::NewLine
    throw "Packaged preview must not contain runtime databases or launcher logs:$([Environment]::NewLine)$paths"
  }
}

function Assert-PackagedStartupDiagnostics {
  param(
    [Parameter(Mandatory = $true)][string]$PathValue,
    [Parameter(Mandatory = $true)][string]$PackagePath,
    [Parameter(Mandatory = $true)][int]$ApiPort
  )

  $diagnosticPath = Join-Path $PathValue "desktop-package-startup.json"
  Assert-PathExists -PathValue $diagnosticPath -Description "Packaged startup diagnostics"
  $diagnostics = Get-Content -LiteralPath $diagnosticPath -Raw | ConvertFrom-Json

  if ($diagnostics.schema -ne "chroniclex.desktop-package-startup.v1") {
    throw "Packaged startup diagnostics schema is unexpected: $($diagnostics.schema)"
  }
  if ($diagnostics.status -notin @("api_healthy", "existing_api_healthy")) {
    throw "Packaged startup diagnostics status is unexpected after smoke: $($diagnostics.status)"
  }
  if ($diagnostics.backend_mode -ne "external") {
    throw "Packaged startup diagnostics backend_mode is unexpected: $($diagnostics.backend_mode)"
  }
  if ([int]$diagnostics.api_port -ne $ApiPort) {
    throw "Packaged startup diagnostics api_port is unexpected: $($diagnostics.api_port)"
  }
  if ($diagnostics.data_root -ne $PathValue) {
    throw "Packaged startup diagnostics data_root is unexpected: $($diagnostics.data_root)"
  }
  if ($diagnostics.package_path -ne $PackagePath) {
    throw "Packaged startup diagnostics package_path is unexpected: $($diagnostics.package_path)"
  }
  if ($diagnostics.backend_working_directory -ne $PathValue) {
    throw "Packaged startup diagnostics backend_working_directory should be the data root, got: $($diagnostics.backend_working_directory)"
  }
  if ($diagnostics.backend_working_directory -eq $PackagePath) {
    throw "Packaged startup diagnostics must not use the package folder as the backend working directory."
  }
  foreach ($field in @("api_origin", "database_path", "python_path", "backend_command", "backend_stdout_log", "backend_stderr_log")) {
    if ($null -eq $diagnostics.$field -or [string]::IsNullOrWhiteSpace([string]$diagnostics.$field)) {
      throw "Packaged startup diagnostics missing required field: $field"
    }
  }
}

function Assert-PackagedPreviewStructure {
  param([Parameter(Mandatory = $true)][string]$PathValue)

  Write-Host "Checking packaged preview artifact structure..."

  Assert-PathExists -PathValue (Join-Path $PathValue "Chronicle X.exe") -Description "Packaged Electron executable"
  Assert-PathExists -PathValue (Join-Path $PathValue "Start-ChronicleX.ps1") -Description "Packaged preview launcher"
  Assert-PathExists -PathValue (Join-Path $PathValue "README.txt") -Description "Packaged preview README"
  Assert-PathExists -PathValue (Join-Path $PathValue "resources.pak") -Description "Electron resources archive"
  Assert-PathExists -PathValue (Join-Path $PathValue "resources/app/package.json") -Description "Packaged app manifest"
  Assert-PathExists -PathValue (Join-Path $PathValue "resources/app/dist/index.html") -Description "Packaged renderer entry"
  Assert-PathExists -PathValue (Join-Path $PathValue "resources/app/dist-electron/electron/main.js") -Description "Packaged Electron main entry"
  Assert-PathExists -PathValue (Join-Path $PathValue "resources/app/dist-electron/electron/paths.js") -Description "Packaged Electron path module"
  Assert-PathExists -PathValue (Join-Path $PathValue "resources/app/dist-electron/electron/preload.js") -Description "Packaged Electron preload entry"
  Assert-PathExists -PathValue (Join-Path $PathValue "resources/app/dist-electron/electron/readiness.js") -Description "Packaged desktop readiness module"
  Assert-PathExists -PathValue (Join-Path $PathValue "resources/app/dist-electron/electron/backend.js") -Description "Packaged backend bootstrap module"
  Assert-PathExists -PathValue (Join-Path $PathValue "resources/app/dist-electron/electron/security.js") -Description "Packaged Electron security module"
  Assert-PathExists -PathValue (Join-Path $PathValue "resources/backend/BACKEND-RUNTIME-LAYOUT.json") -Description "Backend runtime layout manifest"
  Assert-DirectoryHasFiles -PathValue (Join-Path $PathValue "locales") -Description "Electron locale directory"
  Assert-DirectoryHasFiles -PathValue (Join-Path $PathValue "resources/app/dist/assets") -Description "Packaged renderer assets"
  Assert-PackageManifest -ManifestPath (Join-Path $PathValue "resources/app/package.json")
  Assert-PackagedCsp -IndexPath (Join-Path $PathValue "resources/app/dist/index.html")
  Assert-PackagedElectronSecurityFiles -PathValue $PathValue
  $releaseManifest = Assert-ReleaseManifest -PathValue $PathValue
  Assert-BackendRuntimeLayoutManifest -PathValue $PathValue -ReleaseManifest $releaseManifest
  Assert-PackagedReadme -ReadmePath (Join-Path $PathValue "README.txt")
  Assert-NoRuntimeStateInPackage -PathValue $PathValue

  Write-Host "Packaged preview artifact structure is valid."
}

if ($ApiPort -lt 1 -or $ApiPort -gt 65535) {
  throw "ApiPort must be between 1 and 65535, got: $ApiPort"
}
if ($ApiStartupTimeoutSeconds -lt 1) {
  throw "ApiStartupTimeoutSeconds must be positive"
}
if ($DesktopStartupTimeoutSeconds -lt 1) {
  throw "DesktopStartupTimeoutSeconds must be positive"
}

$repoRoot = Resolve-RepoRoot
$resolvedReleaseRoot = Resolve-ConfiguredPath -PathValue $ReleaseRoot -BasePath $repoRoot
$packagePath = Join-Path $resolvedReleaseRoot $PackageName
$launcherPath = Join-Path $packagePath "Start-ChronicleX.ps1"
$generatedDataRoot = [string]::IsNullOrWhiteSpace($DataRoot)
$resolvedDataRoot = if ($generatedDataRoot) {
  Join-Path ([System.IO.Path]::GetTempPath()) "chroniclex-package-smoke-$([guid]::NewGuid())"
}
else {
  Resolve-ConfiguredPath -PathValue $DataRoot -BasePath $repoRoot
}

Write-Host "Chronicle X packaged preview smoke test"
Write-Host "Repository: $repoRoot"
Write-Host "Release root: $resolvedReleaseRoot"
Write-Host "Package path: $packagePath"
Write-Host "Data root: $resolvedDataRoot"
Write-Host "API port: $ApiPort"
Write-Host "Build frontend: $(-not $SkipBuild)"
Write-Host "Build package: $(-not $SkipPackageBuild)"
Write-Host "Launch desktop: $LaunchDesktop"

if ($DryRun) {
  Write-Host "Dry run complete. No package was built or verified and no backend was started."
  exit 0
}

try {
  if ($SkipPackageBuild) {
    if (-not (Test-Path -LiteralPath $packagePath)) {
      throw "Cannot verify existing packaged preview because package path is missing: $packagePath"
    }
    Write-Host "Skipping package build; verifying existing packaged technical preview."
  }
  else {
    $packageArgs = @(
      "-ReleaseRoot",
      $resolvedReleaseRoot,
      "-PackageName",
      $PackageName,
      "-Force"
    )
    if ($SkipBuild) {
      $packageArgs += "-SkipBuild"
    }
    Invoke-Checked `
      -Description "Building packaged technical preview" `
      -Command { powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "package-desktop-preview.ps1") @packageArgs }
  }

  if (-not (Test-Path -LiteralPath $launcherPath)) {
    throw "Packaged preview launcher is missing: $launcherPath"
  }
  Assert-PackagedPreviewStructure -PathValue $packagePath
  $launcherArgs = @(
    "-NoProfile",
    "-ExecutionPolicy",
    "Bypass",
    "-File",
    $launcherPath,
    "-SmokeTest",
    "-ApiPort",
    $ApiPort,
    "-DataRoot",
    $resolvedDataRoot,
    "-ApiStartupTimeoutSeconds",
    $ApiStartupTimeoutSeconds,
    "-DesktopStartupTimeoutSeconds",
    $DesktopStartupTimeoutSeconds
  )
  if ($LaunchDesktop) {
    $launcherArgs += "-DesktopSmokeTest"
  }

  Invoke-Checked `
    -Description "Smoke-testing packaged preview launcher/backend startup" `
    -Command {
      powershell @launcherArgs
    }
  Assert-PackagedStartupDiagnostics -PathValue $resolvedDataRoot -PackagePath $packagePath -ApiPort $ApiPort

  Write-Host "Packaged preview smoke test passed."
}
catch {
  Write-SmokeFailureDiagnostics -PackagePath $packagePath -DataRoot $resolvedDataRoot -ApiPort $ApiPort
  throw
}
finally {
  if ($generatedDataRoot -and -not $KeepDataRoot -and (Test-Path -LiteralPath $resolvedDataRoot)) {
    Assert-SafeTempPath -PathValue $resolvedDataRoot
    Remove-Item -LiteralPath $resolvedDataRoot -Recurse -Force
  }
}
