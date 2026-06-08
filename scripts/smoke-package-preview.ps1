param(
  [string]$ReleaseRoot = "release",
  [string]$PackageName = "ChronicleX-win32-x64-technical-preview",
  [string]$DataRoot = "",
  [int]$ApiPort = 8011,
  [int]$ApiStartupTimeoutSeconds = 45,
  [switch]$SkipBuild,
  [switch]$DryRun,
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

if ($ApiPort -lt 1 -or $ApiPort -gt 65535) {
  throw "ApiPort must be between 1 and 65535, got: $ApiPort"
}
if ($ApiStartupTimeoutSeconds -lt 1) {
  throw "ApiStartupTimeoutSeconds must be positive"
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

if ($DryRun) {
  Write-Host "Dry run complete. No package was built and no backend was started."
  exit 0
}

try {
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

  if (-not (Test-Path -LiteralPath $launcherPath)) {
    throw "Packaged preview launcher is missing: $launcherPath"
  }

  Invoke-Checked `
    -Description "Smoke-testing packaged preview launcher/backend startup" `
    -Command {
      powershell `
        -NoProfile `
        -ExecutionPolicy Bypass `
        -File $launcherPath `
        -SmokeTest `
        -ApiPort $ApiPort `
        -DataRoot $resolvedDataRoot `
        -ApiStartupTimeoutSeconds $ApiStartupTimeoutSeconds
    }

  Write-Host "Packaged preview smoke test passed."
}
finally {
  if ($generatedDataRoot -and -not $KeepDataRoot -and (Test-Path -LiteralPath $resolvedDataRoot)) {
    Assert-SafeTempPath -PathValue $resolvedDataRoot
    Remove-Item -LiteralPath $resolvedDataRoot -Recurse -Force
  }
}
