"""Fingerprint of what an install depends on in pyproject.toml, for install.sh and install.ps1.

The installers reinstall the dependencies during an update only when this fingerprint changed. It covers
everything in pyproject.toml except the project's own version and description, so a release that only bumps
the version updates in seconds, while a new dependency, script or build setting still reinstalls.

Standard library only: the installers run it with the project's Python before anything is installed.
usage: python dependency_fingerprint.py [path/to/pyproject.toml]
"""

from __future__ import annotations

import hashlib
import json
import sys
import tomllib
from pathlib import Path

IGNORED = ("version", "description", "readme")  # in [project]: changing them needs no reinstall


def fingerprint(pyproject: Path) -> str:
    settings = tomllib.loads(Path(pyproject).read_text(encoding="utf-8"))
    project = {key: value for key, value in settings.get("project", {}).items() if key not in IGNORED}
    relevant = {**settings, "project": project}
    return hashlib.sha256(json.dumps(relevant, sort_keys=True).encode("utf-8")).hexdigest()


if __name__ == "__main__":
    print(fingerprint(Path(sys.argv[1] if len(sys.argv) > 1 else "pyproject.toml")))
