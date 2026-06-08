param(
  [string]$ApiHost = "127.0.0.1",
  [int]$ApiPort = 8000,
  [string]$DataRoot = "",
  [string]$DatabasePath = "",
  [int]$ApiStartupTimeoutSeconds = 30,
  [switch]$SmokeTest,
  [switch]$DryRun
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

function Resolve-DefaultDataRoot {
  $configuredHome = [Environment]::GetEnvironmentVariable("CHRONICLEX_HOME")
  if (-not [string]::IsNullOrWhiteSpace($configuredHome)) {
    return [System.IO.Path]::GetFullPath($configuredHome)
  }

  $isWindows = [System.Environment]::OSVersion.Platform -eq [System.PlatformID]::Win32NT
  if ($isWindows) {
    $localAppData = [Environment]::GetEnvironmentVariable("LOCALAPPDATA")
    if ([string]::IsNullOrWhiteSpace($localAppData)) {
      $localAppData = [Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)
    }
    if (-not [string]::IsNullOrWhiteSpace($localAppData)) {
      return [System.IO.Path]::GetFullPath((Join-Path $localAppData "ChronicleX"))
    }
  }

  $xdgDataHome = [Environment]::GetEnvironmentVariable("XDG_DATA_HOME")
  if (-not [string]::IsNullOrWhiteSpace($xdgDataHome)) {
    return [System.IO.Path]::GetFullPath((Join-Path $xdgDataHome "chroniclex"))
  }

  $home = [Environment]::GetFolderPath([Environment+SpecialFolder]::UserProfile)
  if ([string]::IsNullOrWhiteSpace($home)) {
    throw "Unable to resolve a user data directory. Set CHRONICLEX_HOME or pass -DataRoot."
  }
  return [System.IO.Path]::GetFullPath((Join-Path $home ".local/share/chroniclex"))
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

function Get-FreeLoopbackPort {
  param([Parameter(Mandatory = $true)][string]$HostName)

  $bindHost = Normalize-ApiBindHost -HostName $HostName
  $listenAddress = [System.Net.IPAddress]::Loopback
  if ($bindHost.ToLowerInvariant() -ne "localhost") {
    $parsedAddress = $null
    if ([System.Net.IPAddress]::TryParse($bindHost, [ref]$parsedAddress) -and
      $parsedAddress.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetworkV6) {
      $listenAddress = [System.Net.IPAddress]::IPv6Loopback
    }
  }

  $listener = [System.Net.Sockets.TcpListener]::new($listenAddress, 0)
  try {
    $listener.Start()
    return $listener.LocalEndpoint.Port
  }
  finally {
    $listener.Stop()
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

function Write-StartupDiagnostics {
  param(
    [Parameter(Mandatory = $true)][string]$Path,
    [Parameter(Mandatory = $true)][string]$Status,
    [AllowNull()][System.Diagnostics.Process]$Process,
    [AllowNull()][string]$ErrorMessage
  )

  $processId = $null
  $processHasExited = $null
  if ($null -ne $Process) {
    $processId = $Process.Id
    $processHasExited = $Process.HasExited
  }

  $diagnostics = [ordered]@{
    schema = "chroniclex.desktop-preview-startup.v1"
    generated_at_utc = (Get-Date).ToUniversalTime().ToString("o")
    status = $Status
    repository = $repoRoot
    frontend_root = $frontendRoot
    data_root = $dataRootFullPath
    api_origin = $apiOrigin
    api_bind_host = $apiBindHost
    api_port = $ApiPort
    database_path = $databaseFullPath
    python_path = $pythonPath
    backend_command = "python $($backendArgs -join ' ')"
    backend_working_directory = $repoRoot
    backend_stdout_log = $apiStdoutLog
    backend_stderr_log = $apiStderrLog
    backend_process_id = $processId
    backend_process_has_exited = $processHasExited
    smoke_test = [bool]$SmokeTest
    frontend_command = $frontendCommandLine
    error_message = $ErrorMessage
  }

  $diagnostics | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $Path -Encoding UTF8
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

function Set-EnvValue {
  param(
    [Parameter(Mandatory = $true)][string]$Name,
    [Parameter(Mandatory = $true)][string]$Value
  )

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
  throw "ApiHost must be loopback-only for desktop preview, got: $ApiHost"
}
if ($ApiPort -lt 0 -or $ApiPort -gt 65535) {
  throw "ApiPort must be between 0 and 65535, got: $ApiPort"
}
if ($ApiStartupTimeoutSeconds -lt 1) {
  throw "ApiStartupTimeoutSeconds must be positive"
}

$repoRoot = Resolve-RepoRoot
$frontendRoot = Join-Path $repoRoot "frontend"
$apiBindHost = Normalize-ApiBindHost -HostName $ApiHost
if ($ApiPort -eq 0) {
  $ApiPort = Get-FreeLoopbackPort -HostName $apiBindHost
}
$apiOriginHost = Format-LoopbackOriginHost -HostName $ApiHost
$apiOrigin = "http://$apiOriginHost`:$ApiPort"
$dataRootFullPath = if ([string]::IsNullOrWhiteSpace($DataRoot)) {
  Resolve-DefaultDataRoot
}
else {
  Resolve-ConfiguredPath -PathValue $DataRoot -BasePath $repoRoot
}
$databaseFullPath = if ([string]::IsNullOrWhiteSpace($DatabasePath)) {
  Join-Path $dataRootFullPath "chroniclex.sqlite3"
}
else {
  Resolve-ConfiguredPath -PathValue $DatabasePath -BasePath $repoRoot
}
$databaseDirectory = Split-Path -Parent $databaseFullPath
$logDirectory = Join-Path $dataRootFullPath "logs"
$apiStdoutLog = Join-Path $logDirectory "desktop-preview-api.out.log"
$apiStderrLog = Join-Path $logDirectory "desktop-preview-api.err.log"
$startupDiagnosticsPath = Join-Path $dataRootFullPath "desktop-preview-startup.json"

$backendArgs = @(
  "-m",
  "chroniclex.cli",
  "serve-api",
  "--host",
  $apiBindHost,
  "--port",
  "$ApiPort"
)
$frontendCommandLine = "npm run electron:dev"

Write-Host "Chronicle X desktop technical preview"
Write-Host "Repository: $repoRoot"
Write-Host "Data root: $dataRootFullPath"
Write-Host "API origin: $apiOrigin"
Write-Host "Database: $databaseFullPath"
Write-Host "Backend command: python $($backendArgs -join ' ')"
if ($SmokeTest) {
  Write-Host "Frontend command: <skipped for smoke test>"
}
else {
  Write-Host "Frontend command: $frontendCommandLine"
}
Write-Host "Backend logs: $apiStdoutLog ; $apiStderrLog"
Write-Host "Startup diagnostics: $startupDiagnosticsPath"

if ($DryRun) {
  Write-Host "Dry run complete. No processes were started."
  exit 0
}

$pythonPath = Resolve-CommandPath -Candidates @("python")
$npmPath = $null
if (-not $SmokeTest) {
  if (-not (Test-Path -LiteralPath $frontendRoot)) {
    throw "Frontend directory is missing: $frontendRoot"
  }
  if (-not (Test-Path -LiteralPath (Join-Path $frontendRoot "node_modules"))) {
    throw "Frontend dependencies are missing. Run: Push-Location frontend; npm install; Pop-Location"
  }
  $npmPath = Resolve-CommandPath -Candidates @("npm.cmd", "npm")
}

if (-not (Test-Path -LiteralPath $databaseDirectory)) {
  New-Item -ItemType Directory -Force -Path $databaseDirectory | Out-Null
}
if (-not (Test-Path -LiteralPath $logDirectory)) {
  New-Item -ItemType Directory -Force -Path $logDirectory | Out-Null
}

$previousEnv = @{
  CHRONICLEX_HOME = $env:CHRONICLEX_HOME
  CHRONICLEX_DB = $env:CHRONICLEX_DB
  CHRONICLEX_API_BIND_HOST = $env:CHRONICLEX_API_BIND_HOST
  CHRONICLEX_API_BASE_URL = $env:CHRONICLEX_API_BASE_URL
}

$apiProcess = $null
$startedApi = $false
$scriptExitCode = 0

try {
  Set-EnvValue -Name "CHRONICLEX_HOME" -Value $dataRootFullPath
  Set-EnvValue -Name "CHRONICLEX_DB" -Value $databaseFullPath
  Set-EnvValue -Name "CHRONICLEX_API_BIND_HOST" -Value $apiBindHost
  Set-EnvValue -Name "CHRONICLEX_API_BASE_URL" -Value $apiOrigin

  if (Test-ApiHealth -ApiOrigin $apiOrigin) {
    Write-Host "Using existing healthy Chronicle X API at $apiOrigin."
    Write-StartupDiagnostics -Path $startupDiagnosticsPath -Status "existing_api_healthy" -Process $null
  }
  else {
    Write-Host "Starting Chronicle X API..."
    Write-StartupDiagnostics -Path $startupDiagnosticsPath -Status "starting_api" -Process $null
    $apiProcess = Start-Process `
      -FilePath $pythonPath `
      -ArgumentList $backendArgs `
      -WorkingDirectory $repoRoot `
      -RedirectStandardOutput $apiStdoutLog `
      -RedirectStandardError $apiStderrLog `
      -WindowStyle Hidden `
      -PassThru
    $startedApi = $true
    Write-StartupDiagnostics -Path $startupDiagnosticsPath -Status "api_process_started" -Process $apiProcess
    try {
      Wait-ApiReady `
        -ApiOrigin $apiOrigin `
        -Process $apiProcess `
        -TimeoutSeconds $ApiStartupTimeoutSeconds `
        -StdoutLog $apiStdoutLog `
        -StderrLog $apiStderrLog
    }
    catch {
      Write-StartupDiagnostics `
        -Path $startupDiagnosticsPath `
        -Status "api_startup_failed" `
        -Process $apiProcess `
        -ErrorMessage $_.Exception.Message
      throw @"
$($_.Exception.Message)

startup diagnostics tail:
$(Get-LogTail -Path $startupDiagnosticsPath)
"@
    }
    Write-StartupDiagnostics -Path $startupDiagnosticsPath -Status "api_healthy" -Process $apiProcess
    Write-Host "Chronicle X API is healthy."
  }

  if ($SmokeTest) {
    Write-Host "Smoke test complete. Chronicle X API became healthy at $apiOrigin."
  }
  else {
    Write-Host "Starting Electron desktop shell. Press Ctrl+C to stop the preview."
    Push-Location $frontendRoot
    try {
      & $npmPath run electron:dev
      if ($LASTEXITCODE -ne 0) {
        $scriptExitCode = $LASTEXITCODE
      }
    }
    finally {
      Pop-Location
    }
  }
}
finally {
  if ($startedApi -and $null -ne $apiProcess -and -not $apiProcess.HasExited) {
    Write-Host "Stopping Chronicle X API process $($apiProcess.Id)."
    Stop-Process -Id $apiProcess.Id -Force
  }
  foreach ($key in $previousEnv.Keys) {
    Restore-EnvValue -Name $key -Value $previousEnv[$key]
  }
}

exit $scriptExitCode
