"""The Update button: install a newer release in place, keeping the user's data.

Hirondesk is a `git clone`; user data lives in `.application-autopilot`, which Git ignores. An update
therefore moves the clone to the new release tag and reruns the installer in update mode.

The dashboard cannot replace itself while it runs (Windows also locks the files in use), so it writes
a small script and opens it in a new terminal window. The script:
1. stops the dashboard;
2. refuses to continue if files tracked by Git were changed, so nobody's edits are overwritten;
3. fetches the release tags and checks out the new one;
4. reruns the installer with --update (dependencies are only reinstalled when pyproject.toml changed);
5. starts Hirondesk again, which reopens the page in the browser.
If a step fails, it goes back to the version that was running and keeps the window open with the message.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from application_autopilot.update import FAKE_VERSION_VARIABLE, REPOSITORY, install_kind, parse_version

ZIP_UPDATER = Path(__file__).with_name("zip_update.py")


class UpdateError(RuntimeError):
    pass


def can_update(project_root: Path) -> tuple[bool, str]:
    """Whether the Update button may run here, and why not."""
    if os.environ.get(FAKE_VERSION_VARIABLE, "").strip():
        return False, f"{FAKE_VERSION_VARIABLE} is set: this is a development copy pretending to be a release, so Update is off."
    if install_kind(project_root) == "zip":
        if not _venv_python(Path(project_root), sys.platform).exists():
            return False, "Hirondesk's Python environment was not found. Run the installer again, then update."
        return True, ""
    if not shutil.which("git"):
        return False, "Git is not available on this computer, so Hirondesk can't update itself."
    return True, ""


def _venv_python(project_root: Path, platform: str) -> Path:
    return Path(project_root) / (".venv/Scripts/python.exe" if platform == "win32" else ".venv/bin/python")


def bash_zip_script(project_root: Path, tag: str, installed: str, dashboard_pid: int, data_dir: Path,
                    launcher: str = "./run.sh") -> str:
    """Update script for macOS and Linux copies installed from a release ZIP (no Git)."""
    if not parse_version(tag) or not parse_version(installed):
        raise UpdateError(f"Not a release tag: {tag!r} / {installed!r}")
    q = shlex.quote
    return f"""#!/bin/bash
# Written by Hirondesk's Update button. Safe to delete.
ROOT={q(str(project_root))}
TAG={q(tag)}
INSTALLED={q(installed)}
DASHBOARD_PID={int(dashboard_pid)}
PYTHON="$ROOT/.venv/bin/python"
UPDATER={q(str(Path(data_dir) / ZIP_UPDATER.name))}
BACKUP={q(str(Path(data_dir) / "update-backup"))}
fail() {{
  echo
  echo "The update did not complete: $1"
  if [[ -f "$BACKUP/changes.json" ]]; then
    echo "Going back to the version you had..."
    "$PYTHON" "$UPDATER" restore --root "$ROOT" --backup "$BACKUP" && rm -rf "$BACKUP" && (cd "$ROOT" && ./install.sh --update)
  fi
  echo "Your data was not touched. Start Hirondesk as usual to keep using the version you had."
  [[ -n "${{HIRONDESK_UPDATE_NO_PAUSE:-}}" ]] || read -r -p "Press Enter to close this window. " _
  exit 1
}}
echo "Updating Hirondesk from $INSTALLED to $TAG"
echo
sleep "${{HIRONDESK_UPDATE_DELAY:-2}}"  # let the page show its message first
echo "Stopping the dashboard..."
kill "$DASHBOARD_PID" 2>/dev/null
for _ in $(seq 1 60); do kill -0 "$DASHBOARD_PID" 2>/dev/null || break; sleep 0.5; done
kill -0 "$DASHBOARD_PID" 2>/dev/null && fail "the dashboard is still running. Close it and try again."
cd "$ROOT" || fail "the Hirondesk folder was not found."
"$PYTHON" "$UPDATER" apply --root "$ROOT" --repository {q(REPOSITORY)} --installed "$INSTALLED" --target "$TAG" --backup "$BACKUP" \
  || fail "see the message above."
echo "Installing..."
./install.sh --update || fail "the installer stopped with an error (see above)."
rm -rf "$BACKUP"
echo
echo "Hirondesk is now $TAG. Starting it..."
exec {launcher}
"""


def powershell_zip_script(project_root: Path, tag: str, installed: str, dashboard_pid: int, data_dir: Path,
                          launcher: str = ".\\run.ps1") -> str:
    """Update script for Windows copies installed from a release ZIP (no Git)."""
    if not parse_version(tag) or not parse_version(installed):
        raise UpdateError(f"Not a release tag: {tag!r} / {installed!r}")
    q = _powershell_quote
    return f"""# Written by Hirondesk's Update button. Safe to delete.
$Root = {q(str(project_root))}
$Tag = {q(tag)}
$Installed = {q(installed)}
$DashboardPid = {int(dashboard_pid)}
$Python = Join-Path $Root ".venv\\Scripts\\python.exe"
$Updater = {q(str(Path(data_dir) / ZIP_UPDATER.name))}
$Backup = {q(str(Path(data_dir) / "update-backup"))}
function Fail([string]$Reason) {{
    Write-Output ""
    Write-Output "The update did not complete: $Reason"
    if (Test-Path (Join-Path $Backup "changes.json")) {{
        Write-Output "Going back to the version you had..."
        & $Python $Updater restore --root $Root --backup $Backup
        if ($LASTEXITCODE -eq 0) {{
            Remove-Item -Recurse -Force $Backup
            & (Join-Path $Root "install.ps1") -Update
        }}
    }}
    Write-Output "Your data was not touched. Start Hirondesk as usual to keep using the version you had."
    if (-not $env:HIRONDESK_UPDATE_NO_PAUSE) {{ Read-Host "Press Enter to close this window" | Out-Null }}
    exit 1
}}
Write-Output "Updating Hirondesk from $Installed to $Tag"
Write-Output ""
Start-Sleep -Seconds $(if ($env:HIRONDESK_UPDATE_DELAY) {{ [int]$env:HIRONDESK_UPDATE_DELAY }} else {{ 2 }})
Write-Output "Stopping the dashboard..."
Stop-Process -Id $DashboardPid -Force -ErrorAction SilentlyContinue
Wait-Process -Id $DashboardPid -Timeout 30 -ErrorAction SilentlyContinue
if (Get-Process -Id $DashboardPid -ErrorAction SilentlyContinue) {{ Fail "the dashboard is still running. Close it and try again." }}
if (-not (Test-Path $Root)) {{ Fail "the Hirondesk folder was not found." }}
Set-Location $Root
& $Python $Updater apply --root $Root --repository {q(REPOSITORY)} --installed $Installed --target $Tag --backup $Backup
if ($LASTEXITCODE -ne 0) {{ Fail "see the message above." }}
Write-Output "Installing..."
try {{ & (Join-Path $Root "install.ps1") -Update }} catch {{ Fail "the installer stopped with an error: $_" }}
Remove-Item -Recurse -Force $Backup -ErrorAction SilentlyContinue
Write-Output ""
Write-Output "Hirondesk is now $Tag. Starting it..."
& {launcher}
"""


def _powershell_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def bash_script(project_root: Path, tag: str, dashboard_pid: int, launcher: str = "./run.sh") -> str:
    """Update script for macOS and Linux."""
    if not parse_version(tag):
        raise UpdateError(f"Not a release tag: {tag!r}")
    root = shlex.quote(str(project_root))
    return f"""#!/bin/bash
# Written by Hirondesk's Update button. Safe to delete.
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
  echo "Your data was not touched. Start Hirondesk as usual to keep using the version you had."
  [[ -n "${{HIRONDESK_UPDATE_NO_PAUSE:-}}" ]] || read -r -p "Press Enter to close this window. " _
  exit 1
}}
echo "Updating Hirondesk to $TAG"
echo
sleep "${{HIRONDESK_UPDATE_DELAY:-2}}"  # let the page show its message first
echo "Stopping the dashboard..."
kill "$DASHBOARD_PID" 2>/dev/null
for _ in $(seq 1 60); do kill -0 "$DASHBOARD_PID" 2>/dev/null || break; sleep 0.5; done
kill -0 "$DASHBOARD_PID" 2>/dev/null && fail "the dashboard is still running. Close it and try again."
cd "$ROOT" || fail "the Hirondesk folder was not found."
[[ -z "$(git status --porcelain --untracked-files=no)" ]] || fail "files in the Hirondesk folder were changed by hand (see: git status). Keep or undo those changes first."
PREVIOUS="$(git rev-parse HEAD)" || fail "this folder is not a Git copy of Hirondesk."
echo "Downloading $TAG..."
git fetch --tags --force --quiet origin || fail "GitHub could not be reached."
git -c advice.detachedHead=false checkout --quiet "$TAG" || fail "version $TAG could not be opened."
echo "Installing..."
./install.sh --update || fail "the installer stopped with an error (see above)."
echo
echo "Hirondesk is now $TAG. Starting it..."
exec {launcher}
"""


def powershell_script(project_root: Path, tag: str, dashboard_pid: int, launcher: str = ".\\run.ps1") -> str:
    """Update script for Windows."""
    if not parse_version(tag):
        raise UpdateError(f"Not a release tag: {tag!r}")
    return f"""# Written by Hirondesk's Update button. Safe to delete.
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
    Write-Output "Your data was not touched. Start Hirondesk as usual to keep using the version you had."
    if (-not $env:HIRONDESK_UPDATE_NO_PAUSE) {{ Read-Host "Press Enter to close this window" | Out-Null }}
    exit 1
}}
Write-Output "Updating Hirondesk to $Tag"
Write-Output ""
Start-Sleep -Seconds $(if ($env:HIRONDESK_UPDATE_DELAY) {{ [int]$env:HIRONDESK_UPDATE_DELAY }} else {{ 2 }})
Write-Output "Stopping the dashboard..."
Stop-Process -Id $DashboardPid -Force -ErrorAction SilentlyContinue
Wait-Process -Id $DashboardPid -Timeout 30 -ErrorAction SilentlyContinue
if (Get-Process -Id $DashboardPid -ErrorAction SilentlyContinue) {{ Fail "the dashboard is still running. Close it and try again." }}
if (-not (Test-Path $Root)) {{ Fail "the Hirondesk folder was not found." }}
Set-Location $Root
if (& git status --porcelain --untracked-files=no) {{ Fail "files in the Hirondesk folder were changed by hand (see: git status). Keep or undo those changes first." }}
$Previous = (& git rev-parse HEAD)
if ($LASTEXITCODE -ne 0) {{ Fail "this folder is not a Git copy of Hirondesk." }}
Write-Output "Downloading $Tag..."
& git fetch --tags --force --quiet origin
if ($LASTEXITCODE -ne 0) {{ Fail "GitHub could not be reached." }}
& git -c advice.detachedHead=false checkout --quiet $Tag
if ($LASTEXITCODE -ne 0) {{ Fail "version $Tag could not be opened." }}
Write-Output "Installing..."
try {{ & (Join-Path $Root "install.ps1") -Update }} catch {{ Fail "the installer stopped with an error: $_" }}
Write-Output ""
Write-Output "Hirondesk is now $Tag. Starting it..."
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


def write_script(data_dir: Path, project_root: Path, tag: str, dashboard_pid: int, platform: str = sys.platform,
                 installed: str | None = None) -> Path:
    """Write the update script. With `installed` (a copy without Git), it updates from release ZIPs."""
    folder = Path(data_dir)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if installed:
        shutil.copyfile(ZIP_UPDATER, folder / ZIP_UPDATER.name)  # runs from here while the code is replaced
    if platform == "win32":
        path = folder / "update.ps1"
        text = (powershell_zip_script(project_root, tag, installed, dashboard_pid, folder) if installed
                else powershell_script(project_root, tag, dashboard_pid))
        path.write_text(text, encoding="utf-8-sig")  # BOM: Windows PowerShell reads it as UTF-8
    else:
        path = folder / ("update.command" if platform == "darwin" else "update.sh")
        text = (bash_zip_script(project_root, tag, installed, dashboard_pid, folder) if installed
                else bash_script(project_root, tag, dashboard_pid))
        path.write_text(text, encoding="utf-8")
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


def start(project_root: Path, data_dir: Path, tag: str, installed: str | None = None, dashboard_pid: int | None = None) -> Path:
    """Write the update script and open it; the script then stops this dashboard.

    `installed` is the running release; a copy without Git needs it to know which files are code.
    """
    allowed, reason = can_update(project_root)
    if not allowed:
        raise UpdateError(reason)
    zip_from = installed if install_kind(project_root) == "zip" else None
    if install_kind(project_root) == "zip" and not parse_version(installed or ""):
        raise UpdateError("The installed version is unknown, so Hirondesk can't update itself.")
    script = write_script(data_dir, project_root, tag, os.getpid() if dashboard_pid is None else dashboard_pid,
                          installed=zip_from)
    open_in_terminal(script)
    return script


def manual_steps(tag: str, platform: str = sys.platform) -> str:
    """What to run by hand when no terminal can be opened."""
    if platform == "win32":
        return f"git fetch --tags origin\ngit checkout {tag}\n.\\install.ps1 -Update\n.\\run.ps1"
    return f"git fetch --tags origin\ngit checkout {tag}\n./install.sh --update\n./run.sh"
