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
    $electronPath = (& $nodePath -e "process.stdout.write(require('electron'))")
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($electronPath)) {
      throw "Unable to resolve Electron runtime. Run npm install in frontend and ensure Electron's postinstall download completed."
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

function Write-JsonFile {
  param(
    [Parameter(Mandatory = $true)]$Value,
    [Parameter(Mandatory = $true)][string]$Path
  )

  $json = $Value | ConvertTo-Json -Depth 10
  Set-Content -LiteralPath $Path -Value $json -Encoding UTF8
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
  Remove-Item -LiteralPath $packagePath -Recurse -Force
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

Copy-Item -LiteralPath $launcherTemplate -Destination (Join-Path $packagePath "Start-ChronicleX.ps1") -Force
Set-Content -LiteralPath (Join-Path $packagePath "README.txt") -Encoding UTF8 -Value @"
Chronicle X Windows technical-preview package

Start with:
  powershell -NoProfile -ExecutionPolicy Bypass -File .\Start-ChronicleX.ps1

This package contains the Electron desktop shell. The Python backend must already be installed in the active Python environment:
  python -m pip install -e <repo-root>

This is not a signed installer and does not bundle Python yet. Runtime data is stored under %LOCALAPPDATA%\ChronicleX by default.
"@

Write-Host "Package created: $packagePath"
Write-Host "Launcher: $(Join-Path $packagePath 'Start-ChronicleX.ps1')"
