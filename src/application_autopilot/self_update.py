"""The Update button: install a newer release in place, keeping the user's data.

ApplyPath is a `git clone`; user data lives in `.application-autopilot`, which Git ignores. An update
therefore moves the clone to the new release tag and reruns the installer in update mode.

The dashboard cannot replace itself while it runs (Windows also locks the files in use), so it writes
a small script and opens it in a new terminal window. The script:
1. stops the dashboard;
2. refuses to continue if files tracked by Git were changed, so nobody's edits are overwritten;
3. fetches the release tags and checks out the new one;
4. reruns the installer with --update (dependencies are only reinstalled when pyproject.toml changed);
5. starts ApplyPath again, which reopens the page in the browser.
If a step fails, it goes back to the version that was running and keeps the window open with the message.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from application_autopilot.update import FAKE_VERSION_VARIABLE, parse_version


class UpdateError(RuntimeError):
    pass


def can_update(project_root: Path) -> tuple[bool, str]:
    """Whether the Update button may run here, and why not."""
    if os.environ.get(FAKE_VERSION_VARIABLE, "").strip():
        return False, f"{FAKE_VERSION_VARIABLE} is set: this is a development copy pretending to be a release, so Update is off."
    if not (Path(project_root) / ".git").exists():
        return False, "This folder was not installed with Git, so it can't update itself. Download the new release and install it again."
    if not shutil.which("git"):
        return False, "Git is not available on this computer, so ApplyPath can't update itself."
    return True, ""


def _powershell_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def bash_script(project_root: Path, tag: str, dashboard_pid: int, launcher: str = "./run.sh") -> str:
    """Update script for macOS and Linux."""
    if not parse_version(tag):
        raise UpdateError(f"Not a release tag: {tag!r}")
    root = shlex.quote(str(project_root))
    return f"""#!/bin/bash
# Written by ApplyPath's Update button. Safe to delete.
ROOT={root}
TAG={shlex.quote(tag)}
DASHBOARD_PID={int(dashboard_pid)}
fail() {{
  echo
  echo "The update did not complete: $1"
  if [[ -n "${{PREVIOUS:-}}" ]] && [[ "$(git -C "$ROOT" rev-parse HEAD 2>/dev/null)" != "$PREVIOUS" ]]; then
    echo "Going back to the version you had..."
    git -C "$ROOT" -c advice.detachedHead=false checkout --quiet "$PREVIOUS" && (cd "$ROOT" && ./install.sh --update)
  fi
  echo "Your data was not touched. Start ApplyPath as usual to keep using the version you had."
  [[ -n "${{APPLYPATH_UPDATE_NO_PAUSE:-}}" ]] || read -r -p "Press Enter to close this window. " _
  exit 1
}}
echo "Updating ApplyPath to $TAG"
echo
sleep "${{APPLYPATH_UPDATE_DELAY:-2}}"  # let the page show its message first
echo "Stopping the dashboard..."
kill "$DASHBOARD_PID" 2>/dev/null
for _ in $(seq 1 60); do kill -0 "$DASHBOARD_PID" 2>/dev/null || break; sleep 0.5; done
kill -0 "$DASHBOARD_PID" 2>/dev/null && fail "the dashboard is still running. Close it and try again."
cd "$ROOT" || fail "the ApplyPath folder was not found."
[[ -z "$(git status --porcelain --untracked-files=no)" ]] || fail "files in the ApplyPath folder were changed by hand (see: git status). Keep or undo those changes first."
PREVIOUS="$(git rev-parse HEAD)" || fail "this folder is not a Git copy of ApplyPath."
echo "Downloading $TAG..."
git fetch --tags --force --quiet origin || fail "GitHub could not be reached."
git -c advice.detachedHead=false checkout --quiet "$TAG" || fail "version $TAG could not be opened."
echo "Installing..."
./install.sh --update || fail "the installer stopped with an error (see above)."
echo
echo "ApplyPath is now $TAG. Starting it..."
exec {launcher}
"""


def powershell_script(project_root: Path, tag: str, dashboard_pid: int, launcher: str = ".\\run.ps1") -> str:
    """Update script for Windows."""
    if not parse_version(tag):
        raise UpdateError(f"Not a release tag: {tag!r}")
    return f"""# Written by ApplyPath's Update button. Safe to delete.
$Root = {_powershell_quote(str(project_root))}
$Tag = {_powershell_quote(tag)}
$DashboardPid = {int(dashboard_pid)}
$Previous = $null
function Fail([string]$Reason) {{
    Write-Output ""
    Write-Output "The update did not complete: $Reason"
    if ($Previous -and ((& git -C $Root rev-parse HEAD) -ne $Previous)) {{
        Write-Output "Going back to the version you had..."
        & git -C $Root -c advice.detachedHead=false checkout --quiet $Previous
        if ($LASTEXITCODE -eq 0) {{ & (Join-Path $Root "install.ps1") -Update }}
    }}
    Write-Output "Your data was not touched. Start ApplyPath as usual to keep using the version you had."
    if (-not $env:APPLYPATH_UPDATE_NO_PAUSE) {{ Read-Host "Press Enter to close this window" | Out-Null }}
    exit 1
}}
Write-Output "Updating ApplyPath to $Tag"
Write-Output ""
Start-Sleep -Seconds $(if ($env:APPLYPATH_UPDATE_DELAY) {{ [int]$env:APPLYPATH_UPDATE_DELAY }} else {{ 2 }})
Write-Output "Stopping the dashboard..."
Stop-Process -Id $DashboardPid -Force -ErrorAction SilentlyContinue
Wait-Process -Id $DashboardPid -Timeout 30 -ErrorAction SilentlyContinue
if (Get-Process -Id $DashboardPid -ErrorAction SilentlyContinue) {{ Fail "the dashboard is still running. Close it and try again." }}
if (-not (Test-Path $Root)) {{ Fail "the ApplyPath folder was not found." }}
Set-Location $Root
if (& git status --porcelain --untracked-files=no) {{ Fail "files in the ApplyPath folder were changed by hand (see: git status). Keep or undo those changes first." }}
$Previous = (& git rev-parse HEAD)
if ($LASTEXITCODE -ne 0) {{ Fail "this folder is not a Git copy of ApplyPath." }}
Write-Output "Downloading $Tag..."
& git fetch --tags --force --quiet origin
if ($LASTEXITCODE -ne 0) {{ Fail "GitHub could not be reached." }}
& git -c advice.detachedHead=false checkout --quiet $Tag
if ($LASTEXITCODE -ne 0) {{ Fail "version $Tag could not be opened." }}
Write-Output "Installing..."
try {{ & (Join-Path $Root "install.ps1") -Update }} catch {{ Fail "the installer stopped with an error: $_" }}
Write-Output ""
Write-Output "ApplyPath is now $Tag. Starting it..."
& {launcher}
"""


# Linux terminals and how each one runs a command (Ptyxis and GNOME Console have no -e).
LINUX_TERMINALS = (
    ("ptyxis", ["--"]),
    ("kgx", ["--"]),
    ("gnome-terminal", ["--"]),
    ("konsole", ["-e"]),
    ("xfce4-terminal", ["-x"]),
    ("x-terminal-emulator", ["-e"]),
    ("xterm", ["-e"]),
)


def write_script(data_dir: Path, project_root: Path, tag: str, dashboard_pid: int, platform: str = sys.platform) -> Path:
    folder = Path(data_dir)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if platform == "win32":
        path = folder / "update.ps1"
        path.write_text(powershell_script(project_root, tag, dashboard_pid), encoding="utf-8-sig")  # BOM: Windows PowerShell reads it as UTF-8
    else:
        path = folder / ("update.command" if platform == "darwin" else "update.sh")
        path.write_text(bash_script(project_root, tag, dashboard_pid), encoding="utf-8")
        path.chmod(0o700)
    return path


def open_in_terminal(script: Path, platform: str = sys.platform) -> None:
    """Run the script in a new, visible terminal window. Raises UpdateError when none can be opened."""
    try:
        if platform == "darwin":
            subprocess.Popen(["open", "-a", "Terminal", str(script)], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return
        if platform == "win32":
            subprocess.Popen(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                             creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
            return
        for name, run_option in LINUX_TERMINALS:
            if shutil.which(name):
                subprocess.Popen([name, *run_option, str(script)], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                return
    except OSError as exc:
        raise UpdateError(f"No terminal window could be opened ({exc}).") from exc
    raise UpdateError("No terminal window could be opened.")


def start(project_root: Path, data_dir: Path, tag: str, dashboard_pid: int | None = None) -> Path:
    """Write the update script and open it; the script then stops this dashboard."""
    allowed, reason = can_update(project_root)
    if not allowed:
        raise UpdateError(reason)
    script = write_script(data_dir, project_root, tag, os.getpid() if dashboard_pid is None else dashboard_pid)
    open_in_terminal(script)
    return script


def manual_steps(tag: str, platform: str = sys.platform) -> str:
    """What to run by hand when no terminal can be opened."""
    if platform == "win32":
        return f"git fetch --tags origin\ngit checkout {tag}\n.\\install.ps1 -Update\n.\\run.ps1"
    return f"git fetch --tags origin\ngit checkout {tag}\n./install.sh --update\n./run.sh"
