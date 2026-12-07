"""Run the dashboard's own Terminal commands for the user.

Two modes, both started only by an explicit button click:

* **Run in Terminal** writes a small private ``.command`` launcher that changes
  to the project folder, activates the project's virtual environment and runs
  the command in a visible macOS Terminal window. Interactive prompts such as
  ``APPLY 12`` and ``SUBMIT 12`` keep working there.
* **Run in background** starts a non-interactive command detached from the
  dashboard and writes its output to a private log; the dashboard shows the
  status and the last lines of the log.

Only commands that the dashboard itself generates are accepted: every line
must start with an allow-listed program.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

from application_autopilot import file_lock

ALLOWED_PREFIXES = (
    "hirondesk ",
    "applypath ",  # name before the rename to Hirondesk
    "application-autopilot ",
    "pip install ",
    "python -m pip install ",
    "playwright install",
    "python -m playwright install",
    "claude",
    "streamlit run ",
)
SETUP_LINE = re.compile(r"^(cd\s+.+|source\s+\.venv/bin/activate)$")
TASKS_FILE = "background_tasks.json"
SECRET_MARKERS = ("API_KEY", "_TOKEN", "_SECRET", "_PASSWORD", "_CREDENTIAL")


class CommandError(RuntimeError):
    pass


def command_lines(command: str) -> list[str]:
    """Split a displayed command block; drop the cd/activate lines the launcher adds itself."""
    lines = [line.strip() for line in command.strip().splitlines() if line.strip() and not line.strip().startswith("#")]
    useful = [line for line in lines if not SETUP_LINE.match(line)]
    if not useful:
        raise CommandError("There is no command to run.")
    for line in useful:
        if not line.startswith(ALLOWED_PREFIXES):
            raise CommandError(f"Only Hirondesk's own commands can be run from the dashboard: {line[:60]}")
        if any(token in line for token in ("`", "$(", ";", "&&", "||", "|", ">", "<")):
            raise CommandError("Commands with shell operators cannot be run from the dashboard.")
        shlex.split(line)  # raises ValueError for unbalanced quotes
    return useful


def _venv_activate(project_root: Path) -> str:
    activate = project_root / ".venv" / "bin" / "activate"
    if activate.is_file():
        return f"source {shlex.quote(str(activate))}"
    return f'export PATH={shlex.quote(str(Path(sys.executable).parent))}:"$PATH"'


def _private_dir(data_dir: Path, name: str) -> Path:
    folder = Path(data_dir) / name
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return folder


def run_in_terminal(command: str, *, project_root: Path, data_dir: Path, title: str = "Hirondesk") -> Path:
    """Open macOS Terminal and run the command there (visible and interactive)."""
    lines = command_lines(command)
    if sys.platform != "darwin" or shutil.which("open") is None:
        raise CommandError("Opening Terminal from the dashboard works on macOS. Copy the command into your terminal instead.")
    launcher = _private_dir(Path(data_dir), "launchers") / f"{datetime.now().strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:6]}.command"
    body = [
        "#!/bin/zsh",
        f"printf '\\e]0;%s\\a' {shlex.quote(title)}",
        f"cd -- {shlex.quote(str(project_root))} || exit 1",
        _venv_activate(Path(project_root)),
        f"echo {shlex.quote('▶ ' + title)}",
    ]
    for line in lines:
        body += [f"echo {shlex.quote('$ ' + line)}", line]
    body += ["echo", "echo 'Finished. You can close this window.'", "exec $SHELL -l"]
    launcher.write_text("\n".join(body) + "\n", encoding="utf-8")
    launcher.chmod(0o700)
    environment = {key: value for key, value in os.environ.items() if not any(marker in key.upper() for marker in SECRET_MARKERS)}
    try:
        subprocess.Popen(["open", "-a", "Terminal", str(launcher)], env=environment, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        raise CommandError(f"Terminal could not be opened: {exc}. You can run {launcher} yourself.") from exc
    return launcher


def _load_tasks(data_dir: Path) -> list[dict]:
    try:
        value = json.loads((Path(data_dir) / TASKS_FILE).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return value if isinstance(value, list) else []


def _save_tasks(data_dir: Path, tasks: list[dict]) -> None:
    path = Path(data_dir) / TASKS_FILE
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(tasks[-50:], indent=2), encoding="utf-8")
    temp.chmod(0o600)
    os.replace(temp, path)


# Windows has no /bin/bash: the same steps as the bash script, in Python. Lines were already checked
# by command_lines (allowed commands, no shell operators), so running each one through the shell is safe.
_PYTHON_RUNNER = """
import json, os, subprocess, sys
lines, root, exit_path = json.loads(sys.argv[1]), sys.argv[2], sys.argv[3]
env = dict(os.environ)
scripts = [os.path.join(root, ".venv", "Scripts"), os.path.join(root, ".venv", "bin"), os.path.dirname(sys.executable)]
env["PATH"] = os.pathsep.join([path for path in scripts if os.path.isdir(path)] + [env.get("PATH", "")])
status = 0
for line in lines:
    print("$ " + line, flush=True)
    code = subprocess.run(line, shell=True, cwd=root, env=env, stdin=subprocess.DEVNULL).returncode
    status = code or status
with open(exit_path, "w") as handle:
    handle.write(str(status))
sys.exit(status)
"""


def _python_runner_args(lines: list[str], project_root: Path, exit_path: Path) -> list[str]:
    return [sys.executable, "-c", _PYTHON_RUNNER, json.dumps(lines), str(project_root), str(exit_path)]


def run_in_background(command: str, *, project_root: Path, data_dir: Path, label: str = "") -> dict:
    """Start a non-interactive command detached from the dashboard; output goes to a private log."""
    lines = command_lines(command)
    task_id = uuid.uuid4().hex[:10]
    logs = _private_dir(Path(data_dir), "command_logs")
    log_path = logs / f"{task_id}.log"
    exit_path = logs / f"{task_id}.exit"
    script = "\n".join([
        "set -o pipefail 2>/dev/null",
        f"cd -- {shlex.quote(str(project_root))} || exit 1",
        _venv_activate(Path(project_root)),
        "status=0",
        *[f"echo {shlex.quote('$ ' + line)}; {line} < /dev/null || status=$?" for line in lines],
        f"echo $status > {shlex.quote(str(exit_path))}",
        "exit $status",
    ])
    with open(log_path, "w", encoding="utf-8") as log:
        if sys.platform == "win32":
            process = subprocess.Popen(_python_runner_args(lines, Path(project_root), exit_path), stdin=subprocess.DEVNULL, stdout=log,
                                       stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP, close_fds=True)
        else:
            process = subprocess.Popen(["/bin/bash", "-c", script], stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                       start_new_session=True, close_fds=True)
    log_path.chmod(0o600)
    task = {"id": task_id, "label": label or lines[0][:60], "command": "\n".join(lines), "pid": process.pid,
            "started": time.time(), "log": str(log_path), "exit_file": str(exit_path)}
    tasks = _load_tasks(Path(data_dir))
    tasks.append(task)
    _save_tasks(Path(data_dir), tasks)
    return task


def _alive(pid: int) -> bool:
    if hasattr(os, "WNOHANG"):  # macOS/Linux: collect a finished child so it is not reported as running
        try:
            finished, _ = os.waitpid(pid, os.WNOHANG)
            if finished == pid:
                return False
        except ChildProcessError:
            pass
        except OSError:
            return False
    return file_lock.process_alive(pid)


def background_tasks(data_dir: Path, limit: int = 8) -> list[dict]:
    rows = []
    for task in reversed(_load_tasks(Path(data_dir))[-limit:]):
        exit_file = Path(task.get("exit_file", ""))
        exit_code = None
        if exit_file.is_file():
            try:
                exit_code = int(exit_file.read_text().strip() or 0)
            except ValueError:
                exit_code = 1
        running = exit_code is None and _alive(int(task.get("pid") or 0))
        state = "running" if running else ("done" if exit_code == 0 else "failed" if exit_code is not None else "stopped")
        rows.append({**task, "state": state, "exit_code": exit_code})
    return rows


def tail(path: str | Path, lines: int = 30) -> str:
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return "\n".join(text.splitlines()[-lines:])


def stop_task(data_dir: Path, task_id: str) -> bool:
    for task in _load_tasks(Path(data_dir)):
        if task["id"] == task_id:
            try:
                file_lock.terminate_process_group(int(task["pid"]))
                return True
            except OSError:
                return False
    return False


def clear_finished_tasks(data_dir: Path) -> None:
    keep = [task for task in background_tasks(Path(data_dir), limit=50) if task["state"] == "running"]
    _save_tasks(Path(data_dir), [{key: value for key, value in task.items() if key not in {"state", "exit_code"}} for task in reversed(keep)])
