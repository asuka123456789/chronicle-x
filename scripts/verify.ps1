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
