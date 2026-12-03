from __future__ import annotations

import json
import os
from application_autopilot.filesystem_security import restrict_file_descriptor
import tempfile
from pathlib import Path

from application_autopilot.db import database_path


def skill_overrides_path(data_dir: str | Path | None = None) -> Path:
    directory = Path(data_dir).expanduser() if data_dir else database_path().parent
    return directory / "candidate_skill_overrides.json"


def load_skill_overrides(data_dir: str | Path | None = None) -> dict:
    try:
        value = json.loads(skill_overrides_path(data_dir).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        value = {}
    if not isinstance(value, dict):
        value = {}
    added = value.get("added") if isinstance(value.get("added"), list) else []
    removed = value.get("removed") if isinstance(value.get("removed"), list) else []
    return {
        "schema_version": 1,
        "added": [
            {"english": str(item.get("english") or "").strip()[:120], "german": str(item.get("german") or "").strip()[:120]}
            for item in added
            if isinstance(item, dict) and str(item.get("english") or "").strip()
        ],
        "removed": list(dict.fromkeys(str(item).strip()[:120] for item in removed if str(item).strip())),
    }


def save_skill_overrides(value: dict, data_dir: str | Path | None = None) -> Path:
    target = skill_overrides_path(data_dir)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        target.parent.chmod(0o700)
    except OSError:
        pass
    cleaned = load_skill_overrides(data_dir)
    cleaned["added"] = [
        {"english": str(item.get("english") or "").strip()[:120], "german": str(item.get("german") or "").strip()[:120]}
        for item in value.get("added", [])
        if isinstance(item, dict) and str(item.get("english") or "").strip()
    ] if isinstance(value.get("added"), list) else cleaned["added"]
    cleaned["removed"] = list(dict.fromkeys(
        str(item).strip()[:120] for item in value.get("removed", []) if str(item).strip()
    )) if isinstance(value.get("removed"), list) else cleaned["removed"]
    descriptor, temp_name = tempfile.mkstemp(prefix=".candidate-skills-", dir=target.parent)
    try:
        restrict_file_descriptor(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(cleaned, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, target)
        target.chmod(0o600)
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass
    return target
