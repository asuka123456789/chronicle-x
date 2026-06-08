param(
  [string]$ApiHost = "127.0.0.1",
  [int]$ApiPort = 8000,
  [string]$DataRoot = "",
  [int]$ApiStartupTimeoutSeconds = 30,
  [int]$DesktopStartupTimeoutSeconds = 10,
  [switch]$DesktopSmokeTest,
  [switch]$SmokeTest
)

$ErrorActionPreference = "Stop"

function Resolve-DefaultDataRoot {
  $configuredHome = [Environment]::GetEnvironmentVariable("CHRONICLEX_HOME")
  if (-not [string]::IsNullOrWhiteSpace($configuredHome)) {
    return [System.IO.Path]::GetFullPath($configuredHome)
  }

  $localAppData = [Environment]::GetEnvironmentVariable("LOCALAPPDATA")
  if ([string]::IsNullOrWhiteSpace($localAppData)) {
    $localAppData = [Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)
  }
  if ([string]::IsNullOrWhiteSpace($localAppData)) {
    throw "Unable to resolve LOCALAPPDATA. Pass -DataRoot."
  }
  return [System.IO.Path]::GetFullPath((Join-Path $localAppData "ChronicleX"))
}

function Resolve-ConfiguredPath {
  param([Parameter(Mandatory = $true)][string]$PathValue)

  if ([System.IO.Path]::IsPathRooted($PathValue)) {
    return [System.IO.Path]::GetFullPath($PathValue)
  }
  return [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot $PathValue))
}

function Normalize-ApiBindHost {
  param([Parameter(Mandatory = $true)][string]$HostName)

  $trimmed = $HostName.Trim()
  if ([string]::IsNullOrWhiteSpace($trimmed)) {
    return ""
  }

  $hasOpeningBracket = $trimmed.StartsWith("[")
  $hasClosingBracket = $trimmed.EndsWith("]")
  if ($hasOpeningBracket -ne $hasClosingBracket) {
    return ""
  }
  if ($hasOpeningBracket) {
    return $trimmed.Substring(1, $trimmed.Length - 2)
  }
  return $trimmed
}

function Test-LoopbackHost {
  param([Parameter(Mandatory = $true)][string]$HostName)

  $normalized = Normalize-ApiBindHost -HostName $HostName
  if ([string]::IsNullOrWhiteSpace($normalized)) {
    return $false
  }

  if ($normalized.ToLowerInvariant() -eq "localhost") {
    return $true
  }

  $ipAddress = $null
  if (-not [System.Net.IPAddress]::TryParse($normalized, [ref]$ipAddress)) {
    return $false
  }
  return [System.Net.IPAddress]::IsLoopback($ipAddress)
}

function Format-LoopbackOriginHost {
  param([Parameter(Mandatory = $true)][string]$HostName)

  $bindHost = Normalize-ApiBindHost -HostName $HostName
  if ($bindHost.Contains(":")) {
    return "[$bindHost]"
  }
  return $bindHost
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

function Test-ApiHealth {
  param([Parameter(Mandatory = $true)][string]$ApiOrigin)

  try {
    $response = Invoke-WebRequest `
      -Uri "$ApiOrigin/health" `
      -UseBasicParsing `
      -TimeoutSec 2
    return $response.StatusCode -eq 200
  }
  catch {
    return $false
  }
}

function Get-LogTail {
  param([Parameter(Mandatory = $true)][string]$Path)

  if (-not (Test-Path -LiteralPath $Path)) {
    return "<log missing: $Path>"
  }
  return (Get-Content -LiteralPath $Path -Tail 40) -join [Environment]::NewLine
}

function Wait-ApiReady {
  param(
    [Parameter(Mandatory = $true)][string]$ApiOrigin,
    [Parameter(Mandatory = $true)][System.Diagnostics.Process]$Process,
    [Parameter(Mandatory = $true)][int]$TimeoutSeconds,
    [Parameter(Mandatory = $true)][string]$StdoutLog,
    [Parameter(Mandatory = $true)][string]$StderrLog
  )

  $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
  while ((Get-Date) -lt $deadline) {
    if (Test-ApiHealth -ApiOrigin $ApiOrigin) {
      return
    }
    if ($Process.HasExited) {
      throw @"
Chronicle X API process exited before becoming healthy.
stdout tail:
$(Get-LogTail -Path $StdoutLog)

stderr tail:
$(Get-LogTail -Path $StderrLog)
"@
    }
    Start-Sleep -Seconds 1
  }

  throw @"
Chronicle X API did not become healthy within $TimeoutSeconds seconds.
stdout tail:
$(Get-LogTail -Path $StdoutLog)

stderr tail:
$(Get-LogTail -Path $StderrLog)
"@
}

function Wait-DesktopReady {
  param(
    [Parameter(Mandatory = $true)][string]$ReadyFilePath,
    [Parameter(Mandatory = $true)][System.Diagnostics.Process]$Process,
    [Parameter(Mandatory = $true)][int]$TimeoutSeconds
  )

  $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
  while ((Get-Date) -lt $deadline) {
    if ($Process.HasExited) {
      throw "Packaged desktop shell exited during startup smoke test with code $($Process.ExitCode)."
    }
    if (Test-Path -LiteralPath $ReadyFilePath) {
      $marker = Get-Content -LiteralPath $ReadyFilePath -Raw | ConvertFrom-Json
      if ($marker.status -ne "ready") {
        throw "Packaged desktop readiness marker has unexpected status: $($marker.status)"
      }
      if ([string]::IsNullOrWhiteSpace($marker.loadedUrl)) {
        throw "Packaged desktop readiness marker is missing loadedUrl."
      }
      if ($marker.packaged -ne $true) {
        throw "Packaged desktop readiness marker did not come from a packaged Electron app."
      }
      Write-Host "Packaged desktop shell reported ready at $($marker.loadedUrl)."
      return
    }
    Start-Sleep -Milliseconds 250
  }

  throw "Packaged desktop shell did not write readiness marker within $TimeoutSeconds seconds: $ReadyFilePath"
}

function Set-EnvValue {
  param(
    [Parameter(Mandatory = $true)][string]$Name,
    [AllowNull()][string]$Value
  )

  if ($null -eq $Value) {
    Remove-Item -Path "Env:$Name" -ErrorAction SilentlyContinue
    return
  }
  Set-Item -Path "Env:$Name" -Value $Value
}

function Restore-EnvValue {
  param(
    [Parameter(Mandatory = $true)][string]$Name,
    [AllowNull()][string]$Value
  )

  if ($null -eq $Value) {
    Remove-Item -Path "Env:$Name" -ErrorAction SilentlyContinue
    return
  }
  Set-Item -Path "Env:$Name" -Value $Value
}

if (-not (Test-LoopbackHost -HostName $ApiHost)) {
  throw "ApiHost must be loopback-only, got: $ApiHost"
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

$appExe = Join-Path $PSScriptRoot "Chronicle X.exe"
if (-not (Test-Path -LiteralPath $appExe)) {
  throw "Packaged Chronicle X executable is missing: $appExe"
}

$apiBindHost = Normalize-ApiBindHost -HostName $ApiHost
$apiOriginHost = Format-LoopbackOriginHost -HostName $ApiHost
$apiOrigin = "http://$apiOriginHost`:$ApiPort"
$dataRootFullPath = if ([string]::IsNullOrWhiteSpace($DataRoot)) {
  Resolve-DefaultDataRoot
}
else {
  Resolve-ConfiguredPath -PathValue $DataRoot
}
$databaseFullPath = Join-Path $dataRootFullPath "chroniclex.sqlite3"
$logDirectory = Join-Path $dataRootFullPath "logs"
$apiStdoutLog = Join-Path $logDirectory "desktop-package-api.out.log"
$apiStderrLog = Join-Path $logDirectory "desktop-package-api.err.log"
$backendArgs = @(
  "-m",
  "chroniclex.cli",
  "serve-api",
  "--host",
  $apiBindHost,
  "--port",
  "$ApiPort"
)

Write-Host "Chronicle X packaged technical preview"
Write-Host "Package: $PSScriptRoot"
Write-Host "Data root: $dataRootFullPath"
Write-Host "API origin: $apiOrigin"
Write-Host "Database: $databaseFullPath"
Write-Host "Backend command: python $($backendArgs -join ' ')"
Write-Host "Backend logs: $apiStdoutLog ; $apiStderrLog"
if ($SmokeTest -and -not $DesktopSmokeTest) {
  Write-Host "Desktop command: <skipped for smoke test>"
}
else {
  Write-Host "Desktop command: $appExe"
}

$pythonPath = Resolve-CommandPath -Candidates @("python")
New-Item -ItemType Directory -Force -Path $dataRootFullPath | Out-Null
New-Item -ItemType Directory -Force -Path $logDirectory | Out-Null

$previousEnv = @{
  CHRONICLEX_HOME = $env:CHRONICLEX_HOME
  CHRONICLEX_DB = $env:CHRONICLEX_DB
  CHRONICLEX_API_BIND_HOST = $env:CHRONICLEX_API_BIND_HOST
  CHRONICLEX_API_BASE_URL = $env:CHRONICLEX_API_BASE_URL
  CHRONICLEX_DESKTOP_BACKEND_MODE = $env:CHRONICLEX_DESKTOP_BACKEND_MODE
  CHRONICLEX_DESKTOP_READY_FILE = $env:CHRONICLEX_DESKTOP_READY_FILE
}

$apiProcess = $null
$appProcess = $null
$startedApi = $false
$desktopReadyFile = Join-Path $dataRootFullPath "desktop-ready.json"
try {
  Set-EnvValue -Name "CHRONICLEX_HOME" -Value $dataRootFullPath
  Set-EnvValue -Name "CHRONICLEX_DB" -Value $databaseFullPath
  Set-EnvValue -Name "CHRONICLEX_API_BIND_HOST" -Value $apiBindHost
  Set-EnvValue -Name "CHRONICLEX_API_BASE_URL" -Value $apiOrigin
  Set-EnvValue -Name "CHRONICLEX_DESKTOP_BACKEND_MODE" -Value "external"
  if ($DesktopSmokeTest) {
    Set-EnvValue -Name "CHRONICLEX_DESKTOP_READY_FILE" -Value $desktopReadyFile
    if (Test-Path -LiteralPath $desktopReadyFile) {
      Remove-Item -LiteralPath $desktopReadyFile -Force
    }
  }
  else {
    Set-EnvValue -Name "CHRONICLEX_DESKTOP_READY_FILE" -Value $null
  }

  if (Test-ApiHealth -ApiOrigin $apiOrigin) {
    Write-Host "Using existing healthy Chronicle X API at $apiOrigin."
  }
  else {
    Write-Host "Starting Chronicle X API..."
    $apiProcess = Start-Process `
      -FilePath $pythonPath `
      -ArgumentList $backendArgs `
      -WorkingDirectory $PSScriptRoot `
      -RedirectStandardOutput $apiStdoutLog `
      -RedirectStandardError $apiStderrLog `
      -WindowStyle Hidden `
      -PassThru
    $startedApi = $true
    Wait-ApiReady `
      -ApiOrigin $apiOrigin `
      -Process $apiProcess `
      -TimeoutSeconds $ApiStartupTimeoutSeconds `
      -StdoutLog $apiStdoutLog `
      -StderrLog $apiStderrLog
    Write-Host "Chronicle X API is healthy."
  }

  if ($SmokeTest) {
    if ($DesktopSmokeTest) {
      Write-Host "Starting Chronicle X desktop shell for packaged UI smoke test..."
      $appProcess = Start-Process `
        -FilePath $appExe `
        -WorkingDirectory $PSScriptRoot `
        -PassThru

      Wait-DesktopReady `
        -ReadyFilePath $desktopReadyFile `
        -Process $appProcess `
        -TimeoutSeconds $DesktopStartupTimeoutSeconds
    }
    Write-Host "Smoke test complete. Chronicle X API became healthy at $apiOrigin."
  }
  else {
    Write-Host "Starting Chronicle X desktop shell. Close the app window to stop."
    $appProcess = Start-Process `
      -FilePath $appExe `
      -WorkingDirectory $PSScriptRoot `
      -PassThru `
      -Wait
    exit $appProcess.ExitCode
  }
}
finally {
  if ($null -ne $appProcess -and -not $appProcess.HasExited) {
    Write-Host "Stopping Chronicle X desktop process $($appProcess.Id)."
    Stop-Process -Id $appProcess.Id -Force
  }
  if ($startedApi -and $null -ne $apiProcess -and -not $apiProcess.HasExited) {
    Write-Host "Stopping Chronicle X API process $($apiProcess.Id)."
    Stop-Process -Id $apiProcess.Id -Force
  }
  foreach ($key in $previousEnv.Keys) {
    Restore-EnvValue -Name $key -Value $previousEnv[$key]
  }
}
