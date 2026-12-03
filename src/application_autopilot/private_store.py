"""Small helpers for private JSON files under the local data folder."""

from __future__ import annotations

import json
import os
from application_autopilot.filesystem_security import restrict_file_descriptor
import tempfile
from pathlib import Path

from application_autopilot.db import database_path


def data_dir(value: str | Path | None = None) -> Path:
    return Path(value).expanduser() if value else database_path().parent


def load_json(name: str, default, directory: str | Path | None = None):
    path = data_dir(directory) / name
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default
    if isinstance(default, dict) and not isinstance(value, dict):
        return default
    if isinstance(default, list) and not isinstance(value, list):
        return default
    return value


def save_json(name: str, value, directory: str | Path | None = None) -> Path:
    """Write atomically with owner-only permissions."""
    folder = data_dir(directory)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = folder / name
    descriptor, temp_name = tempfile.mkstemp(prefix=f".{target.stem}-", dir=folder)
    try:
        restrict_file_descriptor(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2, sort_keys=True)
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


def save_text(path: Path, text: str) -> Path:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, temp_name = tempfile.mkstemp(prefix=f".{path.stem}-", dir=path.parent)
    try:
        restrict_file_descriptor(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
        path.chmod(0o600)
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass
    return path
