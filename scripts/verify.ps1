$ErrorActionPreference = "Stop"

function Test-PythonModule {
  param([Parameter(Mandatory = $true)][string]$Name)
  python -c "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('$Name') else 1)"
  return $LASTEXITCODE -eq 0
}

python -m pytest

if (Test-PythonModule -Name "ruff") {
  python -m ruff check backend/src backend/tests benchmarks
}

if (Test-PythonModule -Name "mypy") {
  python -m mypy backend/src
}

if (Test-Path -LiteralPath "frontend/node_modules") {
  Push-Location frontend
  try {
    npm run lint
    npm run typecheck
    npm run build
  }
  finally {
    Pop-Location
  }
}
