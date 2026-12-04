"""Your own Google Chrome, with a lasting Autopilot profile, for applications.

Chrome (since version 136) refuses automation of its default profile — the one
with your everyday sign-ins — to stop cookie theft, so Autopilot cannot drive
the Chrome windows you already use. Instead it starts your installed Google
Chrome *normally* (no "controlled by automated software" mode) with its own
profile folder under the data directory. You sign in there only to the job
sites you choose. Keep Chrome sync off and do not save unrelated account
credentials in this separate profile. Autopilot then attaches to that window
over a local, randomly chosen DevTools port and opens each application in a
new tab. The window stays open between applications.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from application_autopilot import file_lock

MAC_PATHS = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "~/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
)
LINUX_NAMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser")
WINDOWS_PATHS = (
    r"%PROGRAMFILES%\Google\Chrome\Application\chrome.exe",
    r"%PROGRAMFILES(X86)%\Google\Chrome\Application\chrome.exe",
    r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
)


_LAUNCHED: list = []  # keeps the Popen handles; Chrome is meant to outlive each application


class AutopilotChromeError(RuntimeError):
    pass


def profile_dir(data_dir: str | Path) -> Path:
    return Path(data_dir).expanduser() / "browser-profile"


def chrome_executable() -> str | None:
    configured = os.environ.get("APPLICATION_AUTOPILOT_CHROME", "").strip()
    if configured:
        return configured if Path(configured).expanduser().exists() else None
    if sys.platform == "darwin":
        candidates = [str(Path(path).expanduser()) for path in MAC_PATHS]
    elif os.name == "nt":
        candidates = [os.path.expandvars(path) for path in WINDOWS_PATHS]
    else:
        candidates = [shutil.which(name) or "" for name in LINUX_NAMES]
    return next((path for path in candidates if path and Path(path).exists()), None)


def _port_file(directory: Path) -> Path:
    return directory / "DevToolsActivePort"


def _endpoint_alive(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1.5) as response:  # noqa: S310 - localhost only
            return response.status == 200
    except Exception:
        return False


def running_endpoint(data_dir: str | Path) -> str | None:
    """The DevTools address of an Autopilot Chrome that is already open, if any."""
    try:
        port = int(_port_file(profile_dir(data_dir)).read_text().splitlines()[0])
    except (OSError, ValueError, IndexError):
        return None
    return f"http://127.0.0.1:{port}" if _endpoint_alive(port) else None


def _profile_in_use(directory: Path) -> bool:
    """True when another Chrome (without the automation link) holds the profile."""
    lock = directory / "SingletonLock"
    try:
        target = os.readlink(lock)
    except OSError:
        return False
    try:
        pid = int(target.rsplit("-", 1)[-1])
    except ValueError:
        return False
    return file_lock.process_alive(pid)


def ensure_running(data_dir: str | Path, start_url: str = "", timeout: float = 25.0) -> str:
    """Return the DevTools address of the Autopilot Chrome, starting it if needed."""
    directory = profile_dir(data_dir)
    endpoint = running_endpoint(data_dir)
    if endpoint:
        return endpoint
    executable = chrome_executable()
    if not executable:
        raise AutopilotChromeError(
            "Google Chrome was not found. Install it, or set APPLICATION_AUTOPILOT_CHROME to its program path, "
            "or switch 'Browser for applications' to the built-in test browser in Apply now → Website handling."
        )
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if _profile_in_use(directory):
        raise AutopilotChromeError(
            "The Autopilot Chrome profile is already open in a window Autopilot cannot reach (it was opened before this update "
            "or by another tool). Quit that Chrome window (Chrome → Quit, or Cmd+Q while it is in front) and press Apply again."
        )
    try:
        _port_file(directory).unlink()
    except FileNotFoundError:
        pass
    arguments = [
        executable,
        f"--user-data-dir={directory}",
        "--remote-debugging-port=0",  # random free port, local only; Chrome writes it to DevToolsActivePort
        "--remote-debugging-address=127.0.0.1",
        "--no-first-run",
        "--no-default-browser-check",
        *[item for item in os.environ.get("APPLICATION_AUTOPILOT_CHROME_EXTRA_ARGS", "").split() if item],
    ]
    if start_url:
        arguments.append(start_url)
    _LAUNCHED.append(subprocess.Popen(arguments, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True))
    deadline = time.time() + timeout
    while time.time() < deadline:
        endpoint = running_endpoint(data_dir)
        if endpoint:
            return endpoint
        time.sleep(0.3)
    raise AutopilotChromeError(
        "Chrome started but did not open its local automation link. Quit every window of the Autopilot Chrome and try again."
    )


def open_for_sign_in(data_dir: str | Path) -> str:
    """Open (or bring up) the Autopilot Chrome on the Google sign-in page."""
    url = "https://accounts.google.com/"
    endpoint = running_endpoint(data_dir)
    if endpoint:
        try:
            request = urllib.request.Request(f"{endpoint}/json/new?{url}", method="PUT")
            urllib.request.urlopen(request, timeout=3).close()  # noqa: S310 - localhost only
        except Exception:
            pass
        return endpoint
    return ensure_running(data_dir, start_url=url)


def browser_mode(data_dir: str | Path | None = None) -> str:
    """'chrome' (your Google Chrome with the Autopilot profile, default) or 'bundled' (Playwright's test browser)."""
    forced = os.environ.get("APPLICATION_AUTOPILOT_BROWSER", "").strip().lower()
    if forced in {"chrome", "bundled"}:
        return forced
    try:
        from application_autopilot.site_playbooks import load_playbooks

        value = str(load_playbooks(data_dir)["defaults"].get("browser") or "chrome")
    except Exception:
        value = "chrome"
    return value if value in {"chrome", "bundled"} else "chrome"
