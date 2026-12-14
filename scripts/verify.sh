#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

PYTHON_BIN="${PYTHON_BIN:-.venv/bin/python}"
RUFF_BIN="${RUFF_BIN:-.venv/bin/ruff}"
PYTEST_BIN="${PYTEST_BIN:-.venv/bin/pytest}"

echo "==> 1/5 Ruff lint"
"$RUFF_BIN" check app tests scripts

echo "==> 2/5 Pytest contract, failover, guardrail & license tests"
"$PYTEST_BIN" -v --cov=app --cov-report=term-missing

echo "==> 3/5 Run >=300-case synthetic evaluation suite (AC2/AC3/AC4/AC5/AC7)"
"$PYTHON_BIN" scripts/run_eval.py

echo "==> 4/5 Production dependency license compliance audit"
"$PYTHON_BIN" scripts/check_licenses.py --prod-from pyproject.toml --min-count 10

echo "==> 5/5 Verify OpenAPI schema export"
"$PYTHON_BIN" scripts/export_openapi.py

echo "==> ALL VERIFICATION CHECKS PASSED!"
