$ErrorActionPreference = "Stop"

function Invoke-Checked {
  param([Parameter(Mandatory = $true)][scriptblock]$Command)
  & $Command
  if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
  }
}

function Test-PythonModule {
  param([Parameter(Mandatory = $true)][string]$Name)
  python -c "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('$Name') else 1)"
  return $LASTEXITCODE -eq 0
}

function Resolve-FreeTcpPort {
  param(
    [int]$StartPort = 8031,
    [int]$EndPort = 8099
  )

  foreach ($port in $StartPort..$EndPort) {
    $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Parse("127.0.0.1"), $port)
    try {
      $listener.Start()
      return ([System.Net.IPEndPoint]$listener.LocalEndpoint).Port
    }
    catch {
      continue
    }
    finally {
      $listener.Stop()
    }
  }
  throw "Unable to find a free loopback TCP port in range $StartPort-$EndPort."
}

function Assert-DesktopPreviewStartupDiagnostics {
  param([Parameter(Mandatory = $true)][string]$DataRoot)

  $resolvedDataRoot = [System.IO.Path]::GetFullPath($DataRoot)
  $diagnosticPath = Join-Path $resolvedDataRoot "desktop-preview-startup.json"
  if (-not (Test-Path -LiteralPath $diagnosticPath)) {
    throw "Desktop preview startup diagnostics are missing: $diagnosticPath"
  }

  $diagnostics = Get-Content -LiteralPath $diagnosticPath -Raw | ConvertFrom-Json
  if ($diagnostics.schema -ne "chroniclex.desktop-preview-startup.v1") {
    throw "Desktop preview startup diagnostics schema is unexpected: $($diagnostics.schema)"
  }
  if ($diagnostics.status -notin @("api_healthy", "existing_api_healthy")) {
    throw "Desktop preview startup diagnostics status is unexpected after smoke: $($diagnostics.status)"
  }
  if ($diagnostics.data_root -ne $resolvedDataRoot) {
    throw "Desktop preview startup diagnostics data_root is unexpected: $($diagnostics.data_root)"
  }
  if ([int]$diagnostics.api_port -lt 1 -or [int]$diagnostics.api_port -gt 65535) {
    throw "Desktop preview startup diagnostics api_port is outside the valid range: $($diagnostics.api_port)"
  }
  if ($diagnostics.smoke_test -ne $true) {
    throw "Desktop preview startup diagnostics smoke_test should be true for verifier smoke."
  }
  foreach ($field in @("api_origin", "database_path", "python_path", "backend_command", "backend_stdout_log", "backend_stderr_log")) {
    if ($null -eq $diagnostics.$field -or [string]::IsNullOrWhiteSpace([string]$diagnostics.$field)) {
      throw "Desktop preview startup diagnostics missing required field: $field"
    }
  }
}

Invoke-Checked { python -m pytest }

Invoke-Checked { powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\start-desktop-preview.ps1 -DryRun }
Invoke-Checked { powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\package-desktop-preview.ps1 -DryRun }
Invoke-Checked { powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\smoke-package-preview.ps1 -DryRun }

$desktopPreviewSmokeRoot = Join-Path ([System.IO.Path]::GetTempPath()) "chroniclex-desktop-preview-smoke-$([guid]::NewGuid())"
try {
  Invoke-Checked {
    powershell `
      -NoProfile `
      -ExecutionPolicy Bypass `
      -File .\scripts\start-desktop-preview.ps1 `
      -SmokeTest `
      -ApiPort 0 `
      -DataRoot $desktopPreviewSmokeRoot `
      -ApiStartupTimeoutSeconds 45
  }
  Assert-DesktopPreviewStartupDiagnostics -DataRoot $desktopPreviewSmokeRoot
}
finally {
  $resolvedSmokeRoot = [System.IO.Path]::GetFullPath($desktopPreviewSmokeRoot)
  $tempRoot = [System.IO.Path]::GetFullPath([System.IO.Path]::GetTempPath())
  if (
    $resolvedSmokeRoot.StartsWith($tempRoot, [System.StringComparison]::OrdinalIgnoreCase) -and
    (Test-Path -LiteralPath $resolvedSmokeRoot)
  ) {
    Remove-Item -LiteralPath $resolvedSmokeRoot -Recurse -Force
  }
}

if (Test-PythonModule -Name "ruff") {
  Invoke-Checked { python -m ruff check backend/src backend/tests benchmarks }
}

if (Test-PythonModule -Name "mypy") {
  Invoke-Checked { python -m mypy backend/src }
}

if (Test-Path -LiteralPath "frontend/node_modules") {
  Push-Location frontend
  try {
    Invoke-Checked { npm run lint }
    Invoke-Checked { npm run typecheck }
    Invoke-Checked { npm run security:electron }
    Invoke-Checked { npm run build }
  }
  finally {
    Pop-Location
  }

  $packagedPreviewPort = Resolve-FreeTcpPort
  Invoke-Checked {
    powershell `
      -NoProfile `
      -ExecutionPolicy Bypass `
      -File .\scripts\smoke-package-preview.ps1 `
      -SkipBuild `
      -ApiPort $packagedPreviewPort
  }
}
