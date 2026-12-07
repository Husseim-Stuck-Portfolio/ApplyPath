from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path


# Where the Claude Code installers put the `claude` command. A dashboard started from a desktop shortcut
# can have a shorter PATH than your Terminal, so these are checked too.
CLAUDE_FALLBACK_LOCATIONS = (
    "~/.local/bin/claude",
    "~/.claude/local/claude",
    "~/.npm-global/bin/claude",
    "/opt/homebrew/bin/claude",
    "/usr/local/bin/claude",
)


def claude_code_path() -> str | None:
    found = shutil.which("claude")
    if found:
        return found
    for location in CLAUDE_FALLBACK_LOCATIONS:
        candidate = Path(location).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def _write_terminal_launcher(path: Path, working_directory: Path, claude_path: str, command_args: list[str]) -> Path:
    safe_working_directory = shlex.quote(str(working_directory))
    safe_claude_path = shlex.quote(str(claude_path))
    safe_command = " ".join(shlex.quote(str(argument)) for argument in command_args)
    launcher = path
    launcher.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    launcher.write_text(
        "#!/bin/zsh\n"
        f"cd -- {safe_working_directory}\n"
        "exec /usr/bin/env -i "
        'HOME="$HOME" PATH="$PATH" USER="${USER:-}" SHELL=/bin/zsh '
        'TERM="${TERM:-xterm-256color}" LANG="${LANG:-en_US.UTF-8}" '
        f"{safe_claude_path} {safe_command}\n",
        encoding="utf-8",
    )
    launcher.chmod(0o700)
    return launcher


def _open_terminal_command(launcher: Path) -> None:
    if os.name != "posix" or shutil.which("open") is None:
        raise RuntimeError("Opening Claude Code in Terminal is currently supported on macOS only.")
    env = {
        key: value
        for key, value in os.environ.items()
        if not any(marker in key.upper() for marker in ("API_KEY", "_TOKEN", "_SECRET", "_PASSWORD", "_CREDENTIAL"))
    }
    try:
        subprocess.Popen(
            ["open", "-a", "Terminal", str(launcher)],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as exc:
        raise RuntimeError("macOS Terminal could not be opened. Open the generated .command file manually.") from exc


def open_claude_login_terminal(data_dir: str | Path) -> Path:
    executable = claude_code_path()
    if not executable:
        raise RuntimeError("Claude Code CLI was not found. Install it first, then reopen the dashboard.")
    login_directory = Path(tempfile.mkdtemp(prefix="autopilot-claude-login-"))
    login_directory.chmod(0o700)
    launcher = _write_terminal_launcher(
        login_directory / "connect_claude.command",
        login_directory,
        executable,
        ["auth", "login"],
    )
    _open_terminal_command(launcher)
    return launcher


def open_claude_brief_terminal(workspace: str | Path, data_dir: str | Path) -> Path:
    executable = claude_code_path()
    if not executable:
        raise RuntimeError("Claude Code CLI was not found. Install it first, then reopen the dashboard.")
    root = (Path(data_dir).expanduser() / "claude_workspaces").resolve()
    job_workspace = Path(workspace).expanduser().resolve()
    try:
        job_workspace.relative_to(root)
    except ValueError as exc:
        raise RuntimeError("Claude Code can only be opened from an isolated ApplyPath job workspace.") from exc
    if not (job_workspace / "application_brief.md").is_file():
        raise RuntimeError("This job workspace has no application brief. Create a fresh brief and try again.")
    prompt = (
        "Read and follow application_brief.md. Work only inside this selected job workspace. "
        "Save requested documents and audit files in the drafts folder, report gaps for user review, "
        "and never submit an application or contact anyone."
    )
    launcher = _write_terminal_launcher(
        job_workspace / "open_in_claude_code.command",
        job_workspace,
        executable,
        [prompt],
    )
    _open_terminal_command(launcher)
    return launcher
