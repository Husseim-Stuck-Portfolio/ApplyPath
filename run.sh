#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
if [[ ! -x .venv/bin/streamlit ]]; then
  echo "ApplyPath is not installed yet. Run ./install.sh first."
  exit 1
fi
# Already running? Reopen it instead of starting a second copy (which also left old tabs behind).
if URL="$(.venv/bin/python -m application_autopilot.launcher)"; then
  echo "ApplyPath is already running at $URL - opening it in your browser."
  if command -v open >/dev/null 2>&1; then open "$URL" || true; elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$URL" || true; fi
  exit 0
fi
export PLAYWRIGHT_BROWSERS_PATH="$ROOT/.playwright-browsers"
exec .venv/bin/streamlit run src/application_autopilot/web.py --server.address=127.0.0.1 --browser.gatherUsageStats=false
