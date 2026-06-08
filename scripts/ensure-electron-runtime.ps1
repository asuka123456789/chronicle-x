param(
  [string]$FrontendRoot = "frontend",
  [int]$Attempts = 3,
  [int]$DelaySeconds = 10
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

function Initialize-ElectronCacheEnvironment {
  if (-not [string]::IsNullOrWhiteSpace($env:ELECTRON_CACHE) -and [string]::IsNullOrWhiteSpace($env:electron_config_cache)) {
    $env:electron_config_cache = $env:ELECTRON_CACHE
  }

  if (-not [string]::IsNullOrWhiteSpace($env:electron_config_cache)) {
    New-Item -ItemType Directory -Force -Path $env:electron_config_cache | Out-Null
    Write-Host "Electron cache: $env:electron_config_cache"
  }
}

function Test-ElectronRuntime {
  param(
    [Parameter(Mandatory = $true)][string]$NodePath,
    [Parameter(Mandatory = $true)][string]$ResolvedFrontendRoot
  )

  Push-Location $ResolvedFrontendRoot
  try {
    $electronOutput = @(& $NodePath -e "console.log(JSON.stringify(require('electron')))") 2>&1
    if ($LASTEXITCODE -ne 0) {
      return @{
        Ok = $false
        Detail = ($electronOutput -join " | ")
      }
    }

    $electronPath = $null
    foreach ($line in ($electronOutput | Where-Object { -not [string]::IsNullOrWhiteSpace([string]$_) } | Select-Object -Last 5)) {
      try {
        $candidatePath = [string]($line | ConvertFrom-Json)
        if (-not [string]::IsNullOrWhiteSpace($candidatePath)) {
          $electronPath = $candidatePath
        }
      }
      catch {
        continue
      }
    }

    if ([string]::IsNullOrWhiteSpace($electronPath)) {
      return @{
        Ok = $false
        Detail = "Unable to parse Electron runtime path from node output: $($electronOutput -join ' | ')"
      }
    }

    $resolvedElectronPath = [System.IO.Path]::GetFullPath($electronPath.Trim())
    if (-not (Test-Path -LiteralPath $resolvedElectronPath)) {
      return @{
        Ok = $false
        Detail = "Electron executable is missing: $resolvedElectronPath"
      }
    }

    return @{
      Ok = $true
      Detail = $resolvedElectronPath
    }
  }
  finally {
    Pop-Location
  }
}

if ($Attempts -lt 1) {
  throw "Attempts must be at least 1."
}
if ($DelaySeconds -lt 0) {
  throw "DelaySeconds must be non-negative."
}

$repoRoot = Resolve-RepoRoot
$resolvedFrontendRoot = Resolve-ConfiguredPath -PathValue $FrontendRoot -BasePath $repoRoot
$electronInstallScript = Join-Path $resolvedFrontendRoot "node_modules/electron/install.js"

if (-not (Test-Path -LiteralPath (Join-Path $resolvedFrontendRoot "node_modules"))) {
  throw "Frontend dependencies are missing. Run: Push-Location frontend; npm install; Pop-Location"
}
if (-not (Test-Path -LiteralPath $electronInstallScript)) {
  throw "Electron install script is missing: $electronInstallScript"
}

$nodePath = Resolve-CommandPath -Candidates @("node")
Initialize-ElectronCacheEnvironment

$lastFailure = $null
for ($attempt = 1; $attempt -le $Attempts; $attempt++) {
  Write-Host "Checking Electron runtime (attempt $attempt/$Attempts)"
  $runtime = Test-ElectronRuntime -NodePath $nodePath -ResolvedFrontendRoot $resolvedFrontendRoot
  if ($runtime.Ok) {
    Write-Host "Electron runtime ready: $($runtime.Detail)"
    exit 0
  }

  $lastFailure = $runtime.Detail
  Write-Host "Electron runtime is not ready: $lastFailure"
  Write-Host "Running Electron installer"

  Push-Location $resolvedFrontendRoot
  try {
    & $nodePath $electronInstallScript
  }
  finally {
    Pop-Location
  }

  $runtime = Test-ElectronRuntime -NodePath $nodePath -ResolvedFrontendRoot $resolvedFrontendRoot
  if ($runtime.Ok) {
    Write-Host "Electron runtime ready: $($runtime.Detail)"
    exit 0
  }

  $lastFailure = $runtime.Detail
  if ($attempt -lt $Attempts -and $DelaySeconds -gt 0) {
    Write-Host "Electron runtime install did not complete yet; retrying in $DelaySeconds second(s)."
    Start-Sleep -Seconds $DelaySeconds
  }
}

throw "Unable to prepare Electron runtime after $Attempts attempt(s). Last failure: $lastFailure"
