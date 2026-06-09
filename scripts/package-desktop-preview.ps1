param(
  [string]$ReleaseRoot = "release",
  [string]$PackageName = "ChronicleX-win32-x64-technical-preview",
  [switch]$SkipBuild,
  [switch]$DryRun,
  [switch]$Force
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

function Resolve-CommandPath {
  param([Parameter(Mandatory = $true)][string[]]$Candidates)

  foreach ($candidate in $Candidates) {
    $command = Get-Command $candidate -ErrorAction SilentlyContinue
    if ($null -ne $command) {
      return $command.Source
    }
  }
  throw "Required command not found: $($Candidates -join ' or ')"
}

function Resolve-ElectronExecutable {
  param([Parameter(Mandatory = $true)][string]$FrontendRoot)

  $nodePath = Resolve-CommandPath -Candidates @("node")
  Push-Location $FrontendRoot
  try {
    $electronOutput = @(& $nodePath -e "console.log(JSON.stringify(require('electron')))")
    if ($LASTEXITCODE -ne 0) {
      throw "Unable to resolve Electron runtime. Run npm install in frontend and ensure Electron's postinstall download completed."
    }
    $electronPath = $null
    foreach ($line in ($electronOutput | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | Select-Object -Last 5)) {
      try {
        $candidatePath = $line | ConvertFrom-Json
        if (-not [string]::IsNullOrWhiteSpace($candidatePath)) {
          $electronPath = [string]$candidatePath
        }
      }
      catch {
        continue
      }
    }
    if ([string]::IsNullOrWhiteSpace($electronPath)) {
      throw "Unable to parse Electron runtime path from node output: $($electronOutput -join ' | ')"
    }
  }
  finally {
    Pop-Location
  }

  $resolvedElectronPath = [System.IO.Path]::GetFullPath($electronPath.Trim())
  if (-not (Test-Path -LiteralPath $resolvedElectronPath)) {
    throw "Electron executable is missing: $resolvedElectronPath"
  }
  return $resolvedElectronPath
}

function Assert-ChildPath {
  param(
    [Parameter(Mandatory = $true)][string]$Parent,
    [Parameter(Mandatory = $true)][string]$Child
  )

  $resolvedParent = [System.IO.Path]::GetFullPath($Parent).TrimEnd([System.IO.Path]::DirectorySeparatorChar, [System.IO.Path]::AltDirectorySeparatorChar)
  $resolvedChild = [System.IO.Path]::GetFullPath($Child).TrimEnd([System.IO.Path]::DirectorySeparatorChar, [System.IO.Path]::AltDirectorySeparatorChar)
  if (-not $resolvedChild.StartsWith($resolvedParent + [System.IO.Path]::DirectorySeparatorChar, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "Refusing to operate outside release root. Parent: $resolvedParent Child: $resolvedChild"
  }
}

function Copy-DirectoryContents {
  param(
    [Parameter(Mandatory = $true)][string]$Source,
    [Parameter(Mandatory = $true)][string]$Destination
  )

  if (-not (Test-Path -LiteralPath $Source)) {
    throw "Required source directory is missing: $Source"
  }
  New-Item -ItemType Directory -Force -Path $Destination | Out-Null
  Get-ChildItem -LiteralPath $Source -Force | ForEach-Object {
    Copy-Item -LiteralPath $_.FullName -Destination $Destination -Recurse -Force
  }
}

function Stop-ProcessTree {
  param(
    [Parameter(Mandatory = $true)][System.Diagnostics.Process]$Process,
    [Parameter(Mandatory = $true)][string]$Description
  )

  if ($Process.HasExited) {
    return
  }

  $taskkill = Get-Command "taskkill.exe" -ErrorAction SilentlyContinue
  if ($null -ne $taskkill) {
    Write-Host "Stopping $Description process tree $($Process.Id)."
    & $taskkill.Source /PID $Process.Id /T /F 2>$null | Out-Host
    return
  }

  Write-Host "Stopping $Description process $($Process.Id)."
  Stop-Process -Id $Process.Id -Force -ErrorAction SilentlyContinue
}

function Stop-PackagedElectronProcesses {
  param([Parameter(Mandatory = $true)][string]$PackagePath)

  $expectedExecutablePath = [System.IO.Path]::GetFullPath((Join-Path $PackagePath "Chronicle X.exe"))
  $processes = @(Get-Process -Name "Chronicle X" -ErrorAction SilentlyContinue)
  foreach ($process in $processes) {
    $processPath = $null
    try {
      if (-not [string]::IsNullOrWhiteSpace($process.Path)) {
        $processPath = [System.IO.Path]::GetFullPath($process.Path)
      }
    }
    catch {
      $processPath = $null
    }

    if (
      [string]::IsNullOrWhiteSpace($processPath) -or
      $processPath.Equals($expectedExecutablePath, [System.StringComparison]::OrdinalIgnoreCase)
    ) {
      Stop-ProcessTree -Process $process -Description "stale packaged Chronicle X"
    }
  }
}

function Remove-PackagePath {
  param([Parameter(Mandatory = $true)][string]$PackagePath)

  try {
    Remove-Item -LiteralPath $PackagePath -Recurse -Force
  }
  catch {
    Write-Warning "Unable to remove package path on the first attempt. Cleaning stale packaged Electron processes before retrying. $($_.Exception.Message)"
    Stop-PackagedElectronProcesses -PackagePath $PackagePath
    Start-Sleep -Seconds 1
    Remove-Item -LiteralPath $PackagePath -Recurse -Force
  }
}

function Write-JsonFile {
  param(
    [Parameter(Mandatory = $true)]$Value,
    [Parameter(Mandatory = $true)][string]$Path
  )

  $json = $Value | ConvertTo-Json -Depth 10
  Set-Content -LiteralPath $Path -Value $json -Encoding UTF8
}

function Get-RelativePackagePath {
  param(
    [Parameter(Mandatory = $true)][string]$Root,
    [Parameter(Mandatory = $true)][string]$Path
  )

  $rootFullPath = [System.IO.Path]::GetFullPath($Root).TrimEnd([System.IO.Path]::DirectorySeparatorChar, [System.IO.Path]::AltDirectorySeparatorChar)
  $pathFullPath = [System.IO.Path]::GetFullPath($Path)
  if (-not $pathFullPath.StartsWith($rootFullPath + [System.IO.Path]::DirectorySeparatorChar, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "Manifest file path is outside package root. Root: $rootFullPath Path: $pathFullPath"
  }
  $relativePath = $pathFullPath.Substring($rootFullPath.Length + 1)
  return $relativePath.Replace([System.IO.Path]::DirectorySeparatorChar, "/").Replace([System.IO.Path]::AltDirectorySeparatorChar, "/")
}

function Get-FileManifestEntry {
  param(
    [Parameter(Mandatory = $true)][string]$Root,
    [Parameter(Mandatory = $true)][System.IO.FileInfo]$File
  )

  return [ordered]@{
    path = Get-RelativePackagePath -Root $Root -Path $File.FullName
    bytes = $File.Length
    sha256 = (Get-FileHash -LiteralPath $File.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
  }
}

function Resolve-GitCommit {
  param([Parameter(Mandatory = $true)][string]$RepoRoot)

  $git = Get-Command git -ErrorAction SilentlyContinue
  if ($null -eq $git) {
    return $null
  }

  Push-Location $RepoRoot
  try {
    $commit = (& $git.Source rev-parse HEAD 2>$null)
    if ($LASTEXITCODE -eq 0 -and -not [string]::IsNullOrWhiteSpace($commit)) {
      return $commit.Trim()
    }
  }
  finally {
    Pop-Location
  }
  return $null
}

function Write-ReleaseManifest {
  param(
    [Parameter(Mandatory = $true)][string]$RepoRoot,
    [Parameter(Mandatory = $true)][string]$PackagePath,
    [Parameter(Mandatory = $true)][string]$PackageName,
    [Parameter(Mandatory = $true)][string]$AppExecutableName
  )

  $manifestPath = Join-Path $PackagePath "RELEASE-MANIFEST.json"
  $fileEntries = Get-ChildItem -LiteralPath $PackagePath -File -Recurse -Force |
    Where-Object { $_.FullName -ne $manifestPath } |
    Sort-Object FullName |
    ForEach-Object { Get-FileManifestEntry -Root $PackagePath -File $_ }
  $fileEntriesArray = @($fileEntries)
  $keyArtifactPaths = @(
    $AppExecutableName,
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
  $keyArtifactSet = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
  foreach ($artifactPath in $keyArtifactPaths) {
    [void]$keyArtifactSet.Add($artifactPath)
  }
  $keyArtifacts = @($fileEntriesArray | Where-Object { $keyArtifactSet.Contains($_["path"]) })
  $totalBytes = [int64]0
  foreach ($entry in $fileEntriesArray) {
    $totalBytes += [int64]$entry["bytes"]
  }

  Write-JsonFile -Path $manifestPath -Value ([ordered]@{
    schema = "chroniclex.release-manifest.v1"
    package_name = $PackageName
    generated_at_utc = (Get-Date).ToUniversalTime().ToString("o")
    source_commit = Resolve-GitCommit -RepoRoot $RepoRoot
    platform = "win32-x64"
    app_executable = $AppExecutableName
    launcher = "Start-ChronicleX.ps1"
    technical_preview = $true
    consumer_installer = $false
    requires_preinstalled_backend = $true
    requires_python = ">=3.11"
    default_data_root_win32 = "%LOCALAPPDATA%/ChronicleX"
    backend_install_hint = "Install Chronicle X into the active Python environment before launching this external-backend technical preview."
    backend_mode = "external"
    bundled_python = $false
    renderer_asset_base = "relative_file"
    desktop_readiness_probe = [ordered]@{
      schema = "chroniclex.desktop-readiness-probe.v1"
      optional_smoke_flag = "-LaunchDesktop"
      expected_document_title = "Chronicle X"
      expected_headline = "Reconstruct your digital life from local evidence."
      expected_main_text = "Start a local reconstruction"
      required_marker_fields = @("loadedUrl", "rendererProbe.documentTitle", "rendererProbe.headlineText", "rendererProbe.mainTextPreview", "rendererProbe.hasRootElement")
    }
    file_count = $fileEntriesArray.Count
    total_bytes = $totalBytes
    key_artifacts = $keyArtifacts
  })
}

function Write-BackendRuntimeLayoutManifest {
  param([Parameter(Mandatory = $true)][string]$PackagePath)

  $backendResourceRoot = Join-Path $PackagePath "resources/backend"
  New-Item -ItemType Directory -Force -Path $backendResourceRoot | Out-Null
  Write-JsonFile -Path (Join-Path $backendResourceRoot "BACKEND-RUNTIME-LAYOUT.json") -Value ([ordered]@{
    schema = "chroniclex.backend-runtime-layout.v1"
    status = "not_bundled"
    backend_mode = "external"
    bundled_python = $false
    managed_backend_mode = "opt_in_only"
    resource_root = "resources/backend"
    python_command_win32 = "resources/backend/python/python.exe"
    python_command_posix = "resources/backend/python/bin/python3"
    app_cwd = "resources/backend/app"
    app_package = "chroniclex"
    launcher_default = "Start-ChronicleX.ps1 uses external backend mode for this technical preview"
  })
}

if ($PSVersionTable.PSEdition -eq "Core" -and -not $IsWindows) {
  throw "This technical-preview packager currently supports Windows only."
}

$repoRoot = Resolve-RepoRoot
$frontendRoot = Join-Path $repoRoot "frontend"
$resolvedReleaseRoot = Resolve-ConfiguredPath -PathValue $ReleaseRoot -BasePath $repoRoot
$packagePath = Join-Path $resolvedReleaseRoot $PackageName
$appRoot = Join-Path $packagePath "resources/app"
$frontendDist = Join-Path $frontendRoot "dist"
$electronMainDist = Join-Path $frontendRoot "dist-electron/electron"
$launcherTemplate = Join-Path $PSScriptRoot "templates/Start-ChronicleX-package.ps1"

Write-Host "Chronicle X Windows technical-preview packager"
Write-Host "Repository: $repoRoot"
Write-Host "Release root: $resolvedReleaseRoot"
Write-Host "Package path: $packagePath"
Write-Host "Build frontend: $(-not $SkipBuild)"

if ($DryRun) {
  Write-Host "Dry run complete. No files were written."
  exit 0
}

if (-not (Test-Path -LiteralPath (Join-Path $frontendRoot "node_modules"))) {
  throw "Frontend dependencies are missing. Run: Push-Location frontend; npm install; Pop-Location"
}
if (-not (Test-Path -LiteralPath $launcherTemplate)) {
  throw "Launcher template is missing: $launcherTemplate"
}

if (-not $SkipBuild) {
  Push-Location $frontendRoot
  try {
    Invoke-Checked -Description "Building frontend and Electron main process" -Command { npm run build }
  }
  finally {
    Pop-Location
  }
}

$ensureElectronScript = Join-Path $PSScriptRoot "ensure-electron-runtime.ps1"
if (-not (Test-Path -LiteralPath $ensureElectronScript)) {
  throw "Electron runtime preparation script is missing: $ensureElectronScript"
}
& $ensureElectronScript -FrontendRoot $frontendRoot

$electronExe = Resolve-ElectronExecutable -FrontendRoot $frontendRoot
$electronDist = Split-Path -Parent $electronExe
$electronExeName = Split-Path -Leaf $electronExe

if (-not (Test-Path -LiteralPath $frontendDist)) {
  throw "Frontend dist is missing: $frontendDist"
}
if (-not (Test-Path -LiteralPath $electronMainDist)) {
  throw "Electron main dist is missing: $electronMainDist"
}

New-Item -ItemType Directory -Force -Path $resolvedReleaseRoot | Out-Null
Assert-ChildPath -Parent $resolvedReleaseRoot -Child $packagePath
if (Test-Path -LiteralPath $packagePath) {
  if (-not $Force) {
    throw "Package path already exists: $packagePath. Pass -Force to replace it."
  }
  Remove-PackagePath -PackagePath $packagePath
}
New-Item -ItemType Directory -Force -Path $packagePath | Out-Null

Copy-DirectoryContents -Source $electronDist -Destination $packagePath
$packagedElectronExe = Join-Path $packagePath $electronExeName
$packagedAppExe = Join-Path $packagePath "Chronicle X.exe"
if (Test-Path -LiteralPath $packagedElectronExe) {
  Move-Item -LiteralPath $packagedElectronExe -Destination $packagedAppExe -Force
}
elseif (-not (Test-Path -LiteralPath $packagedAppExe)) {
  throw "Packaged Electron executable is missing after copy: $packagedElectronExe"
}

New-Item -ItemType Directory -Force -Path $appRoot | Out-Null
Copy-DirectoryContents -Source $frontendDist -Destination (Join-Path $appRoot "dist")
Copy-DirectoryContents -Source $electronMainDist -Destination (Join-Path $appRoot "dist-electron/electron")
Write-JsonFile -Path (Join-Path $appRoot "package.json") -Value ([ordered]@{
  name = "chroniclex-desktop-package"
  version = "0.1.0"
  private = $true
  type = "module"
  main = "dist-electron/electron/main.js"
})
Write-BackendRuntimeLayoutManifest -PackagePath $packagePath

Copy-Item -LiteralPath $launcherTemplate -Destination (Join-Path $packagePath "Start-ChronicleX.ps1") -Force
Set-Content -LiteralPath (Join-Path $packagePath "README.txt") -Encoding UTF8 -Value @"
Chronicle X Windows technical-preview package

Quick start:
  powershell -NoProfile -ExecutionPolicy Bypass -File .\Start-ChronicleX.ps1

What this package is:
  - a portable Windows technical-preview folder for internal testing;
  - the packaged Electron desktop shell and renderer assets;
  - an external-backend preview that starts an already installed Chronicle X Python backend.
  CI publishes the same smoke-tested folder as the GitHub Actions artifact:
  chroniclex-win32-x64-technical-preview

What this package is not yet:
  - not a signed installer;
  - not an auto-updating release;
  - not a clean-machine bundle with an embedded Python runtime;
  - not a consumer uninstall/migration flow.

Backend prerequisite:
  Python 3.11+ and the Chronicle X backend must already be installed in the active Python environment. From a Chronicle X repository checkout, run:
  python -m pip install -e <repo-root>

Runtime data:
  Runtime data is stored under %LOCALAPPDATA%\ChronicleX by default. To keep preview data isolated, pass:
  powershell -NoProfile -ExecutionPolicy Bypass -File .\Start-ChronicleX.ps1 -DataRoot <path>
  The external Python backend is started with this data root as its working directory so the package folder can stay read-only.

Smoke test without opening the desktop window:
  powershell -NoProfile -ExecutionPolicy Bypass -File .\Start-ChronicleX.ps1 -SmokeTest

Optional desktop readiness smoke:
  powershell -NoProfile -ExecutionPolicy Bypass -File .\Start-ChronicleX.ps1 -SmokeTest -DesktopSmokeTest
  This writes <data-root>\desktop-ready.json with rendererProbe evidence:
    - rendererProbe.documentTitle
    - rendererProbe.headlineText
    - rendererProbe.mainTextPreview
    - rendererProbe.hasRootElement

Useful troubleshooting files:
  - RELEASE-MANIFEST.json records package metadata and key artifact SHA-256 hashes.
    It also records that this artifact is a technical preview, not a consumer installer, and that it requires a preinstalled Python backend.
    It also records the relative file:// renderer asset contract and optional desktop DOM readiness probe expectations.
  - resources\backend\BACKEND-RUNTIME-LAYOUT.json records the future bundled-backend layout contract.
  - Launcher/backend logs are written under the selected data root, not inside this package folder:
      <data-root>\logs\desktop-package-api.out.log
      <data-root>\logs\desktop-package-api.err.log
  - Packaged launcher startup diagnostics are written under the selected data root:
      <data-root>\desktop-package-startup.json
  - Optional desktop smoke readiness evidence is also written under the selected data root:
      <data-root>\desktop-ready.json
      <data-root>\desktop-ready.json.log

Keep this folder read-only after packaging when possible. If files are edited in place, rerun the repository package smoke test so RELEASE-MANIFEST.json hashes are regenerated and verified.
"@
Write-ReleaseManifest `
  -RepoRoot $repoRoot `
  -PackagePath $packagePath `
  -PackageName $PackageName `
  -AppExecutableName "Chronicle X.exe"

Write-Host "Package created: $packagePath"
Write-Host "Launcher: $(Join-Path $packagePath 'Start-ChronicleX.ps1')"
