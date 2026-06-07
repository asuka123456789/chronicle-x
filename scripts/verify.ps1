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

Invoke-Checked { python -m pytest }

Invoke-Checked { powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\start-desktop-preview.ps1 -DryRun }

$desktopPreviewSmokeDb = Join-Path ([System.IO.Path]::GetTempPath()) "chroniclex-desktop-preview-smoke-$([guid]::NewGuid()).sqlite3"
try {
  Invoke-Checked {
    powershell `
      -NoProfile `
      -ExecutionPolicy Bypass `
      -File .\scripts\start-desktop-preview.ps1 `
      -SmokeTest `
      -ApiPort 0 `
      -DatabasePath $desktopPreviewSmokeDb `
      -ApiStartupTimeoutSeconds 20
  }
}
finally {
  foreach ($path in @($desktopPreviewSmokeDb, "$desktopPreviewSmokeDb-shm", "$desktopPreviewSmokeDb-wal")) {
    if (Test-Path -LiteralPath $path) {
      Remove-Item -LiteralPath $path
    }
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
}
