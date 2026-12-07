from __future__ import annotations

import os
import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
# Filled by load_local_environment so `application-autopilot doctor` can explain what was loaded.
LOADED_ENV: dict = {"path": "", "loaded": [], "shell_overrides": [], "unknown_names": []}
KNOWN_NAMES = {
    "RXRESUME_BASE_URL", "RXRESUME_API_KEY", "RXRESUME_WRITE_API_KEY", "APPLICATION_AUTOPILOT_DATA_DIR",
    "APPLICATION_AUTOPILOT_CLAUDE_TIMEOUT_SECONDS",
    "APPLICATION_AUTOPILOT_DRAFT_TIMEOUT_SECONDS", "APPLICATION_AUTOPILOT_PDF_BROWSER", "HIRONDESK_COMMUNITY_URL", "HIRONDESK_COMMUNITY_KEY",
    "APPLYPATH_COMMUNITY_URL", "APPLYPATH_COMMUNITY_KEY", "APPLYPATH_AI_API_KEY",
}
# Settings from features that were removed; doctor says they can be deleted instead of guessing a typo.
RETIRED_NAMES = {"APPLICATION_AUTOPILOT_API_URL", "APPLICATION_AUTOPILOT_API_TOKEN"}


def env_file_path(path: str | Path | None = None) -> Path:
    """The .env to use: an explicit path, else ./.env, else the project root's .env."""
    if path:
        return Path(path)
    cwd_env = Path.cwd() / ".env"
    return cwd_env if cwd_env.is_file() else PROJECT_ROOT / ".env"


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for original in path.read_text(encoding="utf-8").splitlines():
        line = original.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, value = (part.strip() for part in line.split("=", 1))
        if key == "Autopilot job tracking":
            key = "RXRESUME_WRITE_API_KEY"
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        values[key] = value
    return values


def load_local_environment(path: str | Path | None = None) -> None:
    """Load simple KEY=VALUE entries without overriding the process environment.

    Works from any working directory: without ./.env it falls back to the project's own .env.
    A variable already exported in the shell wins; doctor reports when that differs from .env.
    """
    env_path = env_file_path(path)
    if not env_path.is_file():
        return
    values = read_env_file(env_path)
    LOADED_ENV["path"] = str(env_path)
    LOADED_ENV["unknown_names"] = sorted(key for key in values if key not in KNOWN_NAMES)
    LOADED_ENV["retired_names"] = sorted(key for key in values if key in RETIRED_NAMES)
    for key, value in values.items():
        if key in os.environ and os.environ[key] != value:
            if key not in LOADED_ENV["shell_overrides"]:
                LOADED_ENV["shell_overrides"].append(key)
        os.environ.setdefault(key, value)
        if key not in LOADED_ENV["loaded"]:
            LOADED_ENV["loaded"].append(key)
