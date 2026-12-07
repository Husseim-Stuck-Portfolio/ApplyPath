"""Is ApplyPath already running? Lets a second launch reopen the page instead of starting a second copy.

Each launch used to start another dashboard (on the next free port) and open another browser tab. Old
tabs then reconnected with old values. The dashboard records its process and address in the data folder;
run.sh / run.ps1 call `python -m application_autopilot.launcher`, which prints the address and exits 0
when that dashboard still answers, so the launcher only opens the browser.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from urllib.request import urlopen

from application_autopilot import file_lock
from application_autopilot.config import load_local_environment

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DASHBOARD_FILE = "dashboard.json"


def data_dir(project_root: Path = PROJECT_ROOT) -> Path:
    """The same folder the dashboard uses: APPLICATION_AUTOPILOT_DATA_DIR, else .application-autopilot."""
    configured = Path(os.environ.get("APPLICATION_AUTOPILOT_DATA_DIR", "").strip() or ".application-autopilot").expanduser()
    return configured if configured.is_absolute() else Path(project_root) / configured


def record(directory: Path, pid: int, url: str) -> None:
    folder = Path(directory)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    (folder / DASHBOARD_FILE).write_text(json.dumps({"pid": int(pid), "url": url}), encoding="utf-8")


def running_url(directory: Path, timeout: float = 2.0) -> str | None:
    """The address of the dashboard recorded in `directory`, if that process runs and answers."""
    try:
        state = json.loads((Path(directory) / DASHBOARD_FILE).read_text(encoding="utf-8"))
        pid, url = int(state["pid"]), str(state["url"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not url.startswith("http://127.0.0.1:") or not file_lock.process_alive(pid):
        return None
    try:
        with urlopen(f"{url}/_stcore/health", timeout=timeout) as response:  # noqa: S310 - local address only
            return url if response.status == 200 else None
    except OSError:
        return None


def main() -> int:
    load_local_environment(PROJECT_ROOT / ".env")
    url = running_url(data_dir())
    if url:
        print(url)
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
