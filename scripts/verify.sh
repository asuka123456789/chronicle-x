#!/usr/bin/env bash
set -euo pipefail

python -m pytest

if python -c "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('ruff') else 1)"; then
  python -m ruff check backend/src backend/tests benchmarks
fi

if python -c "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('mypy') else 1)"; then
  python -m mypy backend/src
fi

if [ -d "frontend/node_modules" ]; then
  (cd frontend && npm run typecheck && npm run build)
fi

