#!/usr/bin/env bash
set -euo pipefail
CHECK_ONLY=0
if [[ "${1:-}" == "--check" ]]; then CHECK_ONLY=1; fi
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
PYTHON_BIN=""
if [[ -x .venv/bin/python ]] && .venv/bin/python -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'; then
  PYTHON_BIN="$ROOT/.venv/bin/python"
fi
if [[ -z "$PYTHON_BIN" ]]; then
  for candidate in python3 python3.13 python3.12 python3.11; do
    candidate_path="$(command -v "$candidate" || true)"
    if [[ -n "$candidate_path" ]] && "$candidate_path" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'; then
      PYTHON_BIN="$candidate_path"
      break
    fi
  done
fi
if [[ -z "$PYTHON_BIN" ]] && command -v brew >/dev/null 2>&1; then
  if [[ "$CHECK_ONLY" == "0" ]]; then brew install python@3.11; fi
  BREW_PYTHON="$(brew --prefix python@3.11 2>/dev/null)/bin/python3.11"
  [[ -x "$BREW_PYTHON" ]] && PYTHON_BIN="$BREW_PYTHON"
fi
if [[ -z "$PYTHON_BIN" ]]; then
  echo "Python 3.11 or newer is required. Install Python 3.11, then rerun this installer."
  exit 1
fi
if [[ "$CHECK_ONLY" == "1" ]]; then
  "$PYTHON_BIN" --version
  [[ -x .venv/bin/python ]] && echo "Project environment: available" || echo "Project environment: missing"
  [[ -x .venv/bin/streamlit ]] && echo "Dashboard dependency: available" || echo "Dashboard dependency: missing"
  exit 0
fi
if [[ ! -x .venv/bin/python ]]; then "$PYTHON_BIN" -m venv .venv; fi
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -e '.[browser]'
PLAYWRIGHT_BROWSERS_PATH="$ROOT/.playwright-browsers" .venv/bin/python -m playwright install chromium
echo "ApplyPath is installed. Start it with ./run.sh"
