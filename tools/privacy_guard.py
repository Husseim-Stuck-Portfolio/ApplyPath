#!/usr/bin/env python3
"""Block common private runtime files from entering the public repository."""
from __future__ import annotations
import argparse
import re
import subprocess
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BLOCKED_PARTS = {
    ".application-autopilot", "prepared_documents", "claude_workspaces",
    "browser-profile", "browser-profile-test", "apply_sessions",
    "application_runs", "private", "personal",
}
BLOCKED_NAMES = {
    "application_answers.json", "application_profile.json", "role_marks.json",
    "jobs.sqlite3", "followups.json", "form_ai_memory.json",
    "site_playbooks.json", "tracker_pull.json",
}
BLOCKED_SUFFIXES = {".sqlite", ".sqlite3", ".db", ".pem", ".key"}
TEXT_SUFFIXES = {".py", ".md", ".txt", ".json", ".yml", ".yaml", ".toml", ".csv", ".html", ".js", ".ps1", ".sh"}
IGNORED_DIRS = {".git", ".venv", "venv", "__pycache__", ".pytest_cache", "node_modules", "build", "dist", ".mypy_cache", ".ruff_cache"}
SECRET_PATTERNS = (
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{25,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{15,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{24,}\b"),
    re.compile(r"\bsb_secret_[A-Za-z0-9_-]{16,}\b"),  # Supabase secret key: never in the repo
)
LOCAL_PATH_PATTERN = re.compile(r"(?:/Users/[^/\s]+/|/home/[^/\s]+/|[A-Za-z]:\\Users\\[^\\\s]+\\)", re.I)
EMAIL_PATTERN = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.I)
EXAMPLE_EMAIL_DOMAINS = ("example.com", "example.net", "example.org", "example.test", "example.invalid", "example")

def paths(staged: bool) -> list[str]:
    if not (ROOT / ".git").exists() and not staged:
        found: list[str] = []
        for current, directories, filenames in os.walk(ROOT):
            directories[:] = [name for name in directories if name.casefold() not in IGNORED_DIRS and not name.casefold().endswith(".egg-info")]
            for name in filenames:
                if name == ".DS_Store" or name in {"Thumbs.db", "desktop.ini"}:
                    continue
                found.append((Path(current) / name).relative_to(ROOT).as_posix())
        return found
    args = ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z"] if staged else ["git", "ls-files", "-co", "--exclude-standard", "-z"]
    result = subprocess.run(args, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", "replace").strip() or "Git is unavailable.")
    return [p for p in result.stdout.decode("utf-8", "surrogateescape").split("\0") if p]

def is_private(path: str) -> bool:
    p = Path(path)
    parts = {part.casefold() for part in p.parts}
    name = p.name.casefold()
    return bool(parts & BLOCKED_PARTS) or name in BLOCKED_NAMES or p.suffix.casefold() in BLOCKED_SUFFIXES or (name.startswith(".env") and name != ".env.example")

def content_findings(path: Path) -> list[str]:
    if path.suffix.casefold() not in TEXT_SUFFIXES or not path.is_file():
        return []
    # The scanner includes a regex that describes local paths, so do not scan its own source.
    if path.resolve() == Path(__file__).resolve():
        return []
    try:
        content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    findings = []
    if LOCAL_PATH_PATTERN.search(content):
        findings.append("machine-local absolute path")
    emails = EMAIL_PATTERN.findall(content)
    if any(not any(email.casefold().split("@", 1)[-1] == domain or email.casefold().split("@", 1)[-1].endswith("." + domain) for domain in EXAMPLE_EMAIL_DOMAINS) for email in emails):
        findings.append("non-example email address")
    if any(pattern.search(content) for pattern in SECRET_PATTERNS):
        findings.append("credential-like token")
    return findings

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--staged", action="store_true", help="Check staged paths only; default checks tracked and untracked non-ignored paths.")
    args = parser.parse_args()
    checked = paths(args.staged)
    flagged = [p for p in checked if is_private(p)]
    content_flagged = [(p, content_findings(ROOT / p)) for p in checked if not is_private(p)]
    content_flagged = [(p, findings) for p, findings in content_flagged if findings]
    if flagged:
        print("Private or credential-like paths must not be published:")
        for path in flagged: print(f"  {path}")
    if content_flagged:
        print("Review possible private content before publishing:")
        for path, findings in content_flagged: print(f"  {path}: {', '.join(findings)}")
    if flagged or content_flagged:
        return 1
    print(f"Privacy check passed ({len(checked)} paths checked).")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
