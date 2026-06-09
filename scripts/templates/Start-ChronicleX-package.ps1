param(
  [string]$ApiHost = "127.0.0.1",
  [int]$ApiPort = 8000,
  [string]$DataRoot = "",
  [int]$ApiStartupTimeoutSeconds = 30,
  [int]$DesktopStartupTimeoutSeconds = 20,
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

function Resolve-ElectronReadableDirectory {
  param(
    [Parameter(Mandatory = $true)][string]$SourceDirectory,
    [Parameter(Mandatory = $true)][string]$DataRootDirectory,
    [Parameter(Mandatory = $true)][string]$LinkName
  )

  $linkPath = [System.IO.Path]::GetFullPath((Join-Path $DataRootDirectory $LinkName))
  $dataRootFullPath = [System.IO.Path]::GetFullPath($DataRootDirectory)
  if (-not $linkPath.StartsWith($dataRootFullPath, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "Refusing to manage Electron resource junction outside data root: $linkPath"
  }

  try {
    if (Test-Path -LiteralPath $linkPath) {
      $existing = Get-Item -LiteralPath $linkPath -Force
      if (($existing.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
        Remove-Item -LiteralPath $linkPath -Force
      }
    }
    New-Item -ItemType Directory -Force -Path $linkPath | Out-Null
    & robocopy.exe $SourceDirectory $linkPath /MIR /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) {
      throw "robocopy failed with exit code $LASTEXITCODE"
    }
    return $linkPath
  }
  catch {
    Write-Warning "Unable to mirror Electron resource directory at $linkPath; falling back to package path. $($_.Exception.Message)"
    return $SourceDirectory
  }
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
    [AllowNull()][System.Diagnostics.Process]$Process
  )

  $processId = $null
  $processHasExited = $null
  if ($null -ne $Process) {
    $processId = $Process.Id
    $processHasExited = $Process.HasExited
  }

  $diagnostics = [ordered]@{
    schema = "chroniclex.desktop-package-startup.v1"
    generated_at_utc = (Get-Date).ToUniversalTime().ToString("o")
    status = $Status
    package_path = $PSScriptRoot
    data_root = $dataRootFullPath
    api_origin = $apiOrigin
    api_bind_host = $apiBindHost
    api_port = $ApiPort
    database_path = $databaseFullPath
    backend_mode = "external"
    python_path = $pythonPath
    backend_command = "python $($backendArgs -join ' ')"
    backend_working_directory = $backendWorkingDirectory
    backend_stdout_log = $apiStdoutLog
    backend_stderr_log = $apiStderrLog
    backend_process_id = $processId
    backend_process_has_exited = $processHasExited
    electron_executable = $appExe
    electron_main_directory = $electronReadableMainDirectory
    renderer_dist_directory = $electronReadableRendererDistDirectory
    desktop_smoke_test = [bool]$DesktopSmokeTest
    desktop_ready_file = $desktopReadyFile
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
        if ($marker.status -eq "error") {
          throw "Packaged desktop readiness marker reported startup error: $($marker.message)"
        }
        throw "Packaged desktop readiness marker has unexpected status: $($marker.status)"
      }
      if ([string]::IsNullOrWhiteSpace($marker.loadedUrl)) {
        throw "Packaged desktop readiness marker is missing loadedUrl."
      }
      if ($marker.packaged -ne $true) {
        throw "Packaged desktop readiness marker did not come from a packaged Electron app."
      }
      if ($null -eq $marker.rendererProbe) {
        throw "Packaged desktop readiness marker is missing rendererProbe."
      }
      if ($marker.rendererProbe.hasRootElement -ne $true) {
        throw "Packaged desktop readiness marker did not observe the renderer root element."
      }
      if ($marker.rendererProbe.documentTitle -ne "Chronicle X") {
        throw "Packaged desktop readiness marker observed unexpected document title: $($marker.rendererProbe.documentTitle)"
      }
      if ($marker.rendererProbe.headlineText -ne "Reconstruct your digital life from local evidence.") {
        throw "Packaged desktop readiness marker observed unexpected headline: $($marker.rendererProbe.headlineText)"
      }
      if (-not ([string]$marker.rendererProbe.mainTextPreview).Contains("Start a local reconstruction")) {
        throw "Packaged desktop readiness marker did not observe the expected reconstruction panel text."
      }
      Write-Host "Packaged desktop shell reported ready at $($marker.loadedUrl)."
      return
    }
    Start-Sleep -Milliseconds 250
  }

  $traceLogPath = "$ReadyFilePath.log"
  throw @"
Packaged desktop shell did not write readiness marker within $TimeoutSeconds seconds: $ReadyFilePath
readiness trace tail:
$(Get-LogTail -Path $traceLogPath)
"@
}

function Stop-ProcessTree {
  param(
    [Parameter(Mandatory = $true)][System.Diagnostics.Process]$Process,
    [Parameter(Mandatory = $true)][string]$Description
  )

  $processId = $Process.Id
  if ($Process.HasExited) {
    return
  }
  Write-Host "Stopping $Description process tree $processId."
  & taskkill.exe /PID $processId /T /F 2>$null | Out-Host
}

function Stop-PackagedDesktopProcessesByPath {
  param([Parameter(Mandatory = $true)][string]$ExecutablePath)

  $resolvedExecutablePath = [System.IO.Path]::GetFullPath($ExecutablePath)
  $processes = @(Get-Process -Name "Chronicle X" -ErrorAction SilentlyContinue |
    Where-Object {
      try {
        -not [string]::IsNullOrWhiteSpace($_.Path) -and
          [System.IO.Path]::GetFullPath($_.Path) -eq $resolvedExecutablePath
      }
      catch {
        $false
      }
    })

  foreach ($process in $processes) {
    Write-Host "Stopping stale packaged desktop process $($process.Id)."
    Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
  }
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
$rendererDistDirectory = Join-Path $PSScriptRoot "resources/app/dist"
$electronMainDirectory = Join-Path $PSScriptRoot "resources/app/dist-electron/electron"
$databaseFullPath = Join-Path $dataRootFullPath "chroniclex.sqlite3"
$logDirectory = Join-Path $dataRootFullPath "logs"
$backendWorkingDirectory = $dataRootFullPath
$apiStdoutLog = Join-Path $logDirectory "desktop-package-api.out.log"
$apiStderrLog = Join-Path $logDirectory "desktop-package-api.err.log"
$startupDiagnosticsPath = Join-Path $dataRootFullPath "desktop-package-startup.json"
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
Write-Host "Backend working directory: $backendWorkingDirectory"
Write-Host "Backend logs: $apiStdoutLog ; $apiStderrLog"
Write-Host "Startup diagnostics: $startupDiagnosticsPath"
if ($SmokeTest -and -not $DesktopSmokeTest) {
  Write-Host "Desktop command: <skipped for smoke test>"
}
else {
  Write-Host "Desktop command: $appExe"
}

$pythonPath = Resolve-CommandPath -Candidates @("python")
New-Item -ItemType Directory -Force -Path $dataRootFullPath | Out-Null
New-Item -ItemType Directory -Force -Path $logDirectory | Out-Null
$electronReadableRendererDistDirectory = Resolve-ElectronReadableDirectory `
  -SourceDirectory $rendererDistDirectory `
  -DataRootDirectory $dataRootFullPath `
  -LinkName "renderer-dist"
$electronReadableMainDirectory = Resolve-ElectronReadableDirectory `
  -SourceDirectory $electronMainDirectory `
  -DataRootDirectory $dataRootFullPath `
  -LinkName "electron-main"

$previousEnv = @{
  CHRONICLEX_HOME = $env:CHRONICLEX_HOME
  CHRONICLEX_DB = $env:CHRONICLEX_DB
  CHRONICLEX_API_BIND_HOST = $env:CHRONICLEX_API_BIND_HOST
  CHRONICLEX_API_BASE_URL = $env:CHRONICLEX_API_BASE_URL
  CHRONICLEX_DESKTOP_BACKEND_MODE = $env:CHRONICLEX_DESKTOP_BACKEND_MODE
  CHRONICLEX_ELECTRON_MAIN_DIR = $env:CHRONICLEX_ELECTRON_MAIN_DIR
  CHRONICLEX_RENDERER_DIST_DIR = $env:CHRONICLEX_RENDERER_DIST_DIR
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
  Set-EnvValue -Name "CHRONICLEX_ELECTRON_MAIN_DIR" -Value $electronReadableMainDirectory
  Set-EnvValue -Name "CHRONICLEX_RENDERER_DIST_DIR" -Value $electronReadableRendererDistDirectory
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
    Write-StartupDiagnostics -Path $startupDiagnosticsPath -Status "existing_api_healthy" -Process $null
  }
  else {
    Write-Host "Starting Chronicle X API..."
    Write-StartupDiagnostics -Path $startupDiagnosticsPath -Status "starting_api" -Process $null
    $apiProcess = Start-Process `
      -FilePath $pythonPath `
      -ArgumentList $backendArgs `
      -WorkingDirectory $backendWorkingDirectory `
      -RedirectStandardOutput $apiStdoutLog `
      -RedirectStandardError $apiStderrLog `
      -WindowStyle Hidden `
      -PassThru
    $startedApi = $true
    Write-StartupDiagnostics -Path $startupDiagnosticsPath -Status "api_process_started" -Process $apiProcess
    Wait-ApiReady `
      -ApiOrigin $apiOrigin `
      -Process $apiProcess `
      -TimeoutSeconds $ApiStartupTimeoutSeconds `
      -StdoutLog $apiStdoutLog `
      -StderrLog $apiStderrLog
    Write-StartupDiagnostics -Path $startupDiagnosticsPath -Status "api_healthy" -Process $apiProcess
    Write-Host "Chronicle X API is healthy."
  }

  if ($SmokeTest) {
    if ($DesktopSmokeTest) {
      Stop-PackagedDesktopProcessesByPath -ExecutablePath $appExe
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
  if ($null -ne $appProcess) {
    Stop-ProcessTree -Process $appProcess -Description "Chronicle X desktop"
    Stop-PackagedDesktopProcessesByPath -ExecutablePath $appExe
  }
  if ($startedApi -and $null -ne $apiProcess -and -not $apiProcess.HasExited) {
    Stop-ProcessTree -Process $apiProcess -Description "Chronicle X API"
  }
  foreach ($key in $previousEnv.Keys) {
    Restore-EnvValue -Name $key -Value $previousEnv[$key]
  }
}
