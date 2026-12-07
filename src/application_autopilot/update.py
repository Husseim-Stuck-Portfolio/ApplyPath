"""Tell users of an installed release when a newer ApplyPath release is out.

A Git clone sitting exactly on a release tag (`v0.2.0`) is an installed release; any other clone (on
`main` or a branch) is a development copy and never checks. A copy downloaded as a release ZIP has no
Git folder: its version is the one written in the code.

The check asks the GitHub API for the latest releases at most once a day, and only when the user
turned it on. The request carries nothing about the user (GitHub sees the IP address, like any
website). The answer is cached in the private data folder so the app works offline.
Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Callable
from urllib.request import Request, urlopen

REPOSITORY = "Husseim-Stuck-Portfolio/ApplyPath"
RELEASES_URL = f"https://api.github.com/repos/{REPOSITORY}/releases?per_page=15"
CACHE_FILE = "update_check.json"
CACHE_FORMAT = 1  # bump when the cached shape changes: an older cache is then fetched again at once
CHECK_INTERVAL = 24 * 3600
FAKE_VERSION_VARIABLE = "APPLYPATH_FAKE_VERSION"  # test the banner from a development copy

_VERSION = re.compile(r"v(\d+)\.(\d+)\.(\d+)")


def parse_version(tag: str) -> tuple[int, int, int] | None:
    """`v1.2.3` -> (1, 2, 3). Anything else (letters, missing parts) -> None, so it's never offered."""
    match = _VERSION.fullmatch(str(tag or "").strip())
    return tuple(int(part) for part in match.groups()) if match else None


def install_kind(project_root: Path) -> str:
    """"git" for a Git clone, "zip" for a copy downloaded as a release ZIP (no .git folder)."""
    return "git" if (Path(project_root) / ".git").exists() else "zip"


def code_version() -> str:
    """The version written in the code; bumped with every release (a test keeps it equal to CHANGELOG)."""
    from application_autopilot import __version__

    return f"v{__version__}"


def installed_version(project_root: Path) -> str | None:
    """The release this copy runs, or None for a development copy.

    A Git clone is a release when it sits exactly on a release tag; any other clone is a development copy.
    A copy without Git was downloaded as a release ZIP, so its version is the one written in the code.
    """
    fake = os.environ.get(FAKE_VERSION_VARIABLE, "").strip()
    if fake:
        return fake if parse_version(fake) else None
    if install_kind(project_root) == "zip":
        version = code_version()
        return version if parse_version(version) else None
    try:
        finished = subprocess.run(["git", "describe", "--tags", "--exact-match", "HEAD"], cwd=str(project_root),
                                  capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None  # no Git, or not a Git folder
    tag = finished.stdout.strip() if finished.returncode == 0 else ""
    return tag if parse_version(tag) else None


def fetch_releases(timeout: float = 8.0) -> list[dict]:
    """Published releases from GitHub, newest first. Drafts, pre-releases and odd tags are left out."""
    request = Request(RELEASES_URL, headers={"Accept": "application/vnd.github+json", "User-Agent": "ApplyPath-update-check"})
    with urlopen(request, timeout=timeout) as response:  # noqa: S310 - fixed https URL
        payload = json.loads(response.read().decode("utf-8"))
    return clean_releases(payload)


def clean_releases(payload) -> list[dict]:
    releases = []
    for item in payload if isinstance(payload, list) else []:
        if not isinstance(item, dict) or item.get("draft") or item.get("prerelease"):
            continue
        tag = str(item.get("tag_name") or "").strip()
        if not parse_version(tag):
            continue
        releases.append({
            "tag": tag,
            "name": str(item.get("name") or "").strip() or f"ApplyPath {tag}",
            "notes": str(item.get("body") or "").strip(),
            "url": str(item.get("html_url") or ""),
            "published": str(item.get("published_at") or ""),
        })
    releases.sort(key=lambda release: parse_version(release["tag"]), reverse=True)
    return releases


def _read_cache(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _write_cache(path: Path, value: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".update-check-", dir=path.parent)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(value, handle, indent=2)
    os.replace(temporary, path)


def cached(data_dir: Path) -> dict:
    """The last answer saved on this computer, without contacting GitHub."""
    cache = _read_cache(Path(data_dir) / CACHE_FILE)
    current = cache.get("format") == CACHE_FORMAT
    return {
        "checked_at": float(cache.get("checked_at") or 0) if current else 0.0,
        "releases": cache.get("releases") if current and isinstance(cache.get("releases"), list) else [],
        "error": str(cache.get("error") or "") if current else "",
    }


def check(data_dir: Path, *, force: bool = False, now: float | None = None,
          fetch: Callable[[], list[dict]] | None = None) -> dict:
    """Releases known to this computer, asking GitHub when the last answer is a day old (or `force`).

    Offline or on any error the previous answer is kept and the error is noted; it never raises.
    """
    path = Path(data_dir) / CACHE_FILE
    now = time.time() if now is None else now
    known = cached(data_dir)
    releases = known["releases"]
    if known["checked_at"] and not force and 0 <= now - known["checked_at"] < CHECK_INTERVAL:  # a clock set back asks again
        return known
    try:
        releases, error = (fetch or fetch_releases)(), ""
    except Exception as exc:  # offline, rate limit, bad answer: keep what we knew
        error = f"Could not reach GitHub ({type(exc).__name__})."
    state = {"format": CACHE_FORMAT, "checked_at": now, "releases": releases, "error": error}
    try:
        _write_cache(path, state)
    except OSError:
        pass
    return {key: state[key] for key in ("checked_at", "releases", "error")}


def missed_releases(installed: str | None, releases: list[dict]) -> list[dict]:
    """Releases newer than the installed one, newest first: everything a user who skipped versions missed."""
    current = parse_version(installed or "")
    if not current:
        return []
    return [release for release in releases if parse_version(release.get("tag", "")) and parse_version(release["tag"]) > current]


_HEADING = re.compile(r"^(#{1,6})(?=\s)", re.MULTILINE)


def _small_headings(notes: str) -> str:
    """Headings in release notes become small (level 5+), so they stay below each release's own title."""
    return _HEADING.sub(lambda match: "#" * max(5, len(match.group(1))), notes)


def whats_new(missed: list[dict]) -> str:
    """Markdown for the "What's new" panel: one release alone, several under their own titles."""
    if len(missed) == 1:
        return _small_headings(missed[0]["notes"]) or "_No notes for this release._"
    return "\n\n".join(f"#### {release['name']}\n\n{_small_headings(release['notes']) or '_No notes for this release._'}" for release in missed)
