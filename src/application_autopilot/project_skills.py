"""Install the project's Claude Code skills into ``.claude/skills`` automatically.

The dashboard's own Claude work (draft queue, reviewer, Humanizer, answers) reads
the skills straight from this package and needs no setup. ``.claude/skills`` only
matters when you open Claude Code yourself in the project folder: then
``/humanizer`` and the application-writing workflow are available there too.

:func:`install` runs when the dashboard starts (and from ``doctor``). It creates
missing skill files, updates files it installed earlier when the package ships a
newer version, and never overwrites a file you changed yourself.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

RESOURCES = Path(__file__).with_name("resources")
SKILLS = {
    "humanizer": {"SKILL.md": RESOURCES / "humanizer" / "SKILL.md", "LICENSE": RESOURCES / "humanizer" / "LICENSE"},
    "application-writing": {
        "SKILL.md": RESOURCES / "application_writing" / "SKILL.md",
        "WRITING_RULES.md": RESOURCES / "application_writing" / "WRITING_RULES.md",
        "LICENSE": RESOURCES / "application_writing" / "LICENSE-ai-job-search",
    },
}
MANIFEST = ".autopilot-installed.json"
# Versions shipped earlier (e.g. the manual claude-skills/ copy of 2026-11-27): safe to replace with the current one.
PREVIOUS = {
    "application-writing/SKILL.md": {"98f9d83c9f399709290f1b424c29db0868e6883dc9a3fb3cfaa8538680414372"},
}
_DONE: set[str] = set()


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def install(project_root: str | Path, *, force_check: bool = False) -> dict:
    """Copy the skills into ``<project>/.claude/skills``. Returns {"installed", "updated", "kept", "error"}."""
    root = Path(project_root).resolve()
    key = str(root)
    result = {"installed": [], "updated": [], "kept": [], "error": ""}
    if key in _DONE and not force_check:
        return result
    if not (root / "pyproject.toml").is_file():
        result["error"] = "Not the project folder."
        return result
    target_root = root / ".claude" / "skills"
    try:
        manifest_path = target_root / MANIFEST
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            manifest = {}
        for skill, files in SKILLS.items():
            for name, source in files.items():
                if not source.is_file():
                    continue
                data = source.read_bytes()
                target = target_root / skill / name
                relative = f"{skill}/{name}"
                if not target.exists():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
                    result["installed"].append(relative)
                else:
                    current = _digest(target.read_bytes())
                    if current == _digest(data):
                        pass
                    elif current == manifest.get(relative) or current in PREVIOUS.get(relative, set()):  # ours, unchanged by you
                        target.write_bytes(data)
                        result["updated"].append(relative)
                    else:
                        result["kept"].append(relative)  # you edited it: leave it alone
                        continue
                manifest[relative] = _digest(data)
        target_root.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        result["error"] = f"Could not write .claude/skills: {exc}"
    _DONE.add(key)
    return result


def status(project_root: str | Path) -> dict:
    root = Path(project_root).resolve() / ".claude" / "skills"
    return {skill: all((root / skill / name).is_file() for name in files) for skill, files in SKILLS.items()}
