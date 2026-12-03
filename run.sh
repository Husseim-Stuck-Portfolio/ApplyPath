#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
if [[ ! -x .venv/bin/streamlit ]]; then
  echo "ApplyPath is not installed yet. Run ./install.sh first."
  exit 1
fi
export PLAYWRIGHT_BROWSERS_PATH="$ROOT/.playwright-browsers"
exec .venv/bin/streamlit run src/application_autopilot/web.py --server.address=127.0.0.1 --browser.gatherUsageStats=false
