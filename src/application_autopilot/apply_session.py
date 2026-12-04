"""Dashboard-driven application sessions.

The dashboard starts ``python -m application_autopilot.apply_session --jobs 231 245``
in the background. It runs the normal one-role application flow for each job in
order, in a visible browser, but every question the flow would ask in Terminal
(APPLY 231, OPEN APPLICATION 231, cookie banners, sign-in choices, SUBMIT 231 …)
appears in the dashboard as buttons. The answer is written back to a small file
and the run continues.

If one application fails, the error is recorded for that role, the role stays in
the Apply now queue, and the session continues with the next role. A stop button
ends the session cleanly (the browser closes without submitting anything).

Files (private data folder):
  apply_sessions/current/session.json   live state for the dashboard
  apply_sessions/current/answer.json    the user's answer to the open question
  apply_sessions/current/control.json   {"stop": true} to end the session
  apply_sessions/current/log.txt        everything the flow printed
  apply_sessions/current/screen.png     latest browser screenshot
  apply_progress.json                   per-role outcome shown in Apply now
"""

from __future__ import annotations

import argparse
import builtins
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import traceback
import uuid
from datetime import datetime, timezone
from pathlib import Path

from application_autopilot import file_lock

PROGRESS_FILE = "apply_progress.json"
SESSION_DIR = Path("apply_sessions") / "current"
STATE_LABELS = {
    "queued": ("Queued", "blue"), "running": ("Running", "violet"), "waiting": ("Waiting for you", "yellow"),
    "applied": ("Applied ✓", "green"), "uncertain": ("Submitted? Check confirmation", "yellow"), "cancelled": ("Cancelled", "grey"),
    "skipped": ("Skipped · come back later", "grey"), "paused_questions": ("Needs answers", "yellow"), "error": ("Needs attention", "red"),
    "stopped": ("Stopped", "grey"),
}


class SessionStopped(BaseException):
    """Raised inside the flow when the user presses Stop (BaseException so no handler swallows it)."""


class MarkedApplied(BaseException):
    """Raised inside the flow when the user marked the current role as applied from the dashboard (they submitted it themselves)."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _data_dir(directory=None) -> Path:
    if directory:
        return Path(directory).expanduser()
    configured = os.environ.get("APPLICATION_AUTOPILOT_DATA_DIR")
    return Path(configured).expanduser() if configured else Path.cwd() / ".application-autopilot"


def session_dir(directory=None) -> Path:
    return _data_dir(directory) / SESSION_DIR


def _write_json(path: Path, value) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, temp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
    os.chmod(temp, 0o600)
    os.replace(temp, path)


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


# ------------------------------------------------------------------ progress per role
def load_progress(directory=None) -> dict[str, dict]:
    value = _read_json(_data_dir(directory) / PROGRESS_FILE, {})
    return value if isinstance(value, dict) else {}


def set_progress(job_id: int, state: str, message: str = "", directory=None, **extra) -> None:
    path = _data_dir(directory) / PROGRESS_FILE
    with open(path.with_suffix(".lock"), "a+") as lock:
        file_lock.lock(lock)
        progress = load_progress(directory)
        entry = progress.get(str(job_id), {})
        history = entry.get("history", [])[-19:]
        history.append({"at": _now(), "state": state, "message": message[:500]})
        progress[str(job_id)] = {**entry, **extra, "state": state, "message": message[:1000], "updated_at": _now(), "history": history}
        _write_json(path, progress)


def clear_progress(job_id: int, directory=None) -> None:
    path = _data_dir(directory) / PROGRESS_FILE
    progress = load_progress(directory)
    if progress.pop(str(job_id), None) is not None:
        _write_json(path, progress)


# ------------------------------------------------------------------ dashboard side
def read_session(directory=None) -> dict:
    state = _read_json(session_dir(directory) / "session.json", {})
    if not isinstance(state, dict):
        return {}
    pid = int(state.get("pid") or 0)
    alive = False
    if pid:
        try:
            os.kill(pid, 0)
            alive = time.time() - float(state.get("heartbeat") or 0) < 90
        except OSError:
            alive = False
    state["alive"] = alive and state.get("status") not in {"finished", "stopped"}
    return state


def answer(request_id: str, value: str, remember: bool = False, directory=None) -> None:
    _write_json(session_dir(directory) / "answer.json", {"request_id": request_id, "value": value, "remember": bool(remember), "at": _now()})


def request_autofill(directory=None, mode: str = "autofill") -> str:
    """Dashboard button: fill the page open in the session's browser now.

    ``mode="ai_check"`` runs the next step instead: the selected AI provider checks the prefilled answers
    and fills the empty questions it can answer truthfully (``form_ai_check``).
    """
    request_id = uuid.uuid4().hex[:8]
    _write_json(session_dir(directory) / "autofill.json", {"id": request_id, "at": _now(), "mode": mode if mode in {"ai_check", "next"} else "autofill"})
    return request_id


def request_next_page(directory=None) -> str:
    """Form helper: press the open page's Next/Continue/Weiter button, then autofill the new page."""
    return request_autofill(directory, mode="next")


def request_submit(job_id: int, directory=None) -> None:
    """Form helper: you reviewed the form and want it submitted now (your approval for this one application).

    The session acts on it only while it waits on the form for this job; otherwise it says why and drops it.
    """
    _write_json(session_dir(directory) / "submit.json", {"id": uuid.uuid4().hex[:8], "job_id": int(job_id), "at": _now(), "ts": time.time()})


def request_mark_applied(job_id: int, directory=None) -> None:
    """Dashboard button: the role open in the session is applied (recorded by the dashboard); close it and go on with the next one."""
    _write_json(session_dir(directory) / "applied.json", {"id": uuid.uuid4().hex[:8], "job_id": int(job_id), "at": _now()})


def request_stop(directory=None) -> None:
    _write_json(session_dir(directory) / "control.json", {"stop": True, "at": _now()})


def log_tail(lines: int = 40, directory=None) -> str:
    try:
        text = (session_dir(directory) / "log.txt").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return "\n".join(text.splitlines()[-lines:])


def start_session(job_ids: list[int], directory=None, project_root: Path | None = None) -> bool:
    """Launch the background session unless one is already running."""
    if read_session(directory).get("alive"):
        return False
    folder = session_dir(directory)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name in ("answer.json", "control.json", "screen.png", "autofill.json", "applied.json", "submit.json"):
        try:
            (folder / name).unlink()
        except FileNotFoundError:
            pass
    for job_id in job_ids:
        set_progress(job_id, "queued", "Waiting for its turn in this session.", directory)
    _write_json(folder / "session.json", {"status": "starting", "jobs": [int(job_id) for job_id in job_ids], "started_at": _now(), "heartbeat": time.time(), "pid": 0})
    log = open(folder / "log.txt", "w", encoding="utf-8")
    process = subprocess.Popen(
        [sys.executable, "-m", "application_autopilot.apply_session", "--data-dir", str(_data_dir(directory)), "--jobs", *[str(int(job_id)) for job_id in job_ids]],
        cwd=str(project_root) if project_root else None,
        stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True, close_fds=True,
    )
    state = _read_json(folder / "session.json", {})
    state["pid"] = process.pid
    _write_json(folder / "session.json", state)
    return True


# ------------------------------------------------------------------ bridge (session side)
SUBMIT_ORDER_TTL = 20  # seconds: a Submit press older than this (Autopilot was busy) is dropped, never acted on later
PHRASE = re.compile(r"\b(?i:type) ([A-Z]{3,}(?: [A-Z]{3,})*(?: \d+)?)")


def prompt_options(prompt: str) -> list[dict]:
    """Turn a Terminal prompt into buttons: exact phrases, Continue (Enter) and Cancel."""
    options: list[dict] = []
    for phrase in dict.fromkeys(PHRASE.findall(prompt)):
        if phrase == "CANCEL":
            continue
        tone = "danger" if phrase.startswith("SUBMIT ") else "primary"
        options.append({"key": phrase, "label": phrase, "tone": tone})
    if re.search(r"press (enter|return)", prompt, re.I):
        label = "↻ Check again & fill new fields" if re.search(r"checks again|so autopilot fills", prompt, re.I) else "Continue"
        options.append({"key": "", "label": label, "tone": "primary"})
    if "CANCEL" in prompt or "SKIP" in prompt or "STOP" in prompt:
        for word in ("SKIP", "STOP", "CANCEL"):
            if re.search(rf"\b{word}\b", prompt):
                options.append({"key": word, "label": word.title(), "tone": "secondary"})
    return options


class Bridge:
    def __init__(self, folder: Path, directory: Path):
        self.folder = folder
        self.directory = directory
        self.current_job: int | None = None

    def _state(self, **changes) -> None:
        path = self.folder / "session.json"
        state = _read_json(path, {})
        state.update(changes, heartbeat=time.time(), pid=os.getpid())
        _write_json(path, state)

    def _stop_requested(self) -> bool:
        return bool(_read_json(self.folder / "control.json", {}).get("stop"))

    def _check_marked_applied(self) -> None:
        order = _read_json(self.folder / "applied.json", {})
        order_id = str(order.get("id") or "")
        if order_id and order_id != getattr(self, "_last_applied", "") and self.current_job is not None and int(order.get("job_id") or 0) == self.current_job:
            self._last_applied = order_id
            print(f"\n[you pressed] Mark as applied · job {self.current_job}: closing this application without submitting anything.", flush=True)
            self._state(status="running", request=None)
            raise MarkedApplied()

    def _check_submit(self) -> None:
        order = _read_json(self.folder / "submit.json", {})
        order_id = str(order.get("id") or "")
        if not order_id or order_id == getattr(self, "_last_submit", ""):
            return
        self._last_submit = order_id
        from application_autopilot import interaction

        if self.current_job is None or int(order.get("job_id") or 0) != self.current_job:
            return
        if time.time() - float(order.get("ts") or 0) > SUBMIT_ORDER_TTL:
            message = "Submit was pressed while Autopilot was busy and is no longer current. Check the form, then press Submit again."
            print(f"\n[you pressed] Submit · {message}", flush=True)
            self._state(autofill={"id": order_id, "at": _now(), "mode": "submit", "ok": False, "lines": [message]})
            return
        if not interaction.SUBMIT_WAIT["ready"]:
            message = "Submit works when Autopilot is waiting for you on the form. Answer the open question first, then press Submit again."
            print(f"\n[you pressed] Submit · {message}", flush=True)
            self._state(autofill={"id": order_id, "at": _now(), "mode": "submit", "ok": False, "lines": [message]})
            return
        print(f"\n[you pressed] Submit · job {self.current_job}", flush=True)
        self._state(status="running", request=None, submit_ready=False,
                    autofill={"id": order_id, "at": _now(), "mode": "submit", "ok": True, "lines": ["Checking the form and pressing its Submit button…"]})
        raise interaction.SubmitRequested()

    def _screenshot(self) -> None:
        try:
            from application_autopilot import browser_apply

            if browser_apply.ACTIVE_SESSION is not None:
                browser_apply.ACTIVE_SESSION.screenshot(self.folder / "screen.png")
        except BaseException:
            pass

    def request(self, kind: str, prompt: str, options: list[dict], *, allow_remember: bool = False, context: str = "") -> tuple[str, bool]:
        if self._stop_requested():
            raise SessionStopped()
        self._check_marked_applied()
        request_id = uuid.uuid4().hex[:10]
        self._screenshot()
        from application_autopilot import interaction

        self._state(status="waiting", submit_ready=bool(interaction.SUBMIT_WAIT["ready"]), request={"id": request_id, "kind": kind, "prompt": prompt.strip(), "options": options,
                                               "allow_remember": allow_remember, "context": context[:600], "asked_at": _now()})
        if self.current_job is not None:
            set_progress(self.current_job, "waiting", prompt.strip()[:300], self.directory)
        print(f"\n[waiting for you] {prompt.strip()}", flush=True)
        answer_path = self.folder / "answer.json"
        last_shot = time.time()
        while True:
            if self._stop_requested():
                raise SessionStopped()
            self._check_marked_applied()
            reply = _read_json(answer_path, {})
            if reply.get("request_id") == request_id:
                try:
                    answer_path.unlink()
                except FileNotFoundError:
                    pass
                value = str(reply.get("value") or "")
                print(f"[you chose] {value or 'Continue'}", flush=True)
                self._state(status="running", request=None, submit_ready=False)
                if self.current_job is not None:
                    set_progress(self.current_job, "running", "Working…", self.directory)
                return value, bool(reply.get("remember"))
            self._maybe_autofill()
            self._check_submit()
            if time.time() - last_shot > 8:
                self._screenshot()
                last_shot = time.time()
            self._state()
            time.sleep(0.5)

    def _maybe_autofill(self) -> None:
        order = _read_json(self.folder / "autofill.json", {})
        request_id = str(order.get("id") or "")
        if not request_id or request_id == getattr(self, "_last_autofill", ""):
            return
        self._last_autofill = request_id
        from application_autopilot import form_prefill
        from application_autopilot.interaction import HANDLERS

        mode = order.get("mode") if order.get("mode") in {"ai_check", "next"} else "autofill"
        label = {"ai_check": "AI check", "next": "Next page"}.get(mode, "Autofill")
        handler = HANDLERS.get(mode)
        print(f"\n[you pressed] {({'ai_check': 'AI check & complete', 'next': 'Next page'}).get(mode, 'Autofill this page now')}", flush=True)
        if handler is None:
            result = {"ok": False, "lines": [f"{label} works once the employer page is open in the browser."]}
        else:
            try:
                report = handler()
                if mode in {"ai_check", "next"}:
                    lines = report.get("lines") or ["Nothing to check."]
                else:
                    lines = form_prefill.summary_lines(report) or [f"Nothing new to fill ({report.get('fields', 0)} field(s) checked)."]
                result = {"ok": True, "lines": lines}
            except Exception as exc:  # noqa: BLE001 - shown in the dashboard
                result = {"ok": False, "lines": [f"{label} failed: {str(exc).splitlines()[0][:200]}"]}
                print(result["lines"][0], flush=True)
        self._state(autofill={"id": request_id, "at": _now(), "mode": mode, **result})
        self._screenshot()

    def input(self, prompt: str = "") -> str:
        value, _ = self.request("text", prompt, prompt_options(prompt))
        return value

    def choice(self, question: str, options: list[tuple[str, str]], *, allow_remember: bool = False, context: str = "") -> tuple[str, bool]:
        formatted = [{"key": key, "label": label, "tone": "secondary" if key in {"skip", "self", "leave", "cancel"} else "primary"} for key, label in options]
        return self.request("choice", question, formatted, allow_remember=allow_remember, context=context)


def _outcome(job_id: int, code: int, directory: Path) -> tuple[str, str]:
    from application_autopilot.application_runner import LAST_RESULT
    from application_autopilot.db import connect, get_job

    state = str(LAST_RESULT.get("state") or "")
    message = str(LAST_RESULT.get("message") or "")
    mapping = {"submitted_verified": "applied", "submission_unknown": "uncertain", "cancelled": "cancelled",
               "paused_for_answer_catalogue": "paused_questions", "skipped": "skipped", "error": "error"}
    if state in mapping:
        defaults = {"applied": "Employer confirmation detected; recorded locally and in Reactive Resume.",
                    "uncertain": "Submit was clicked but no clear confirmation appeared. Check the employer site or email before anything else.",
                    "cancelled": "Stopped before submitting. The role stays ready.",
                    "paused_questions": "New application questions were added to Answer library. Approve answers, then start again.",
                    "skipped": "Skipped by you. Come back to it any time."}
        return mapping[state], message or defaults.get(mapping[state], "")
    connection = connect(directory)
    try:
        job, _ = get_job(connection, job_id)
    finally:
        connection.close()
    status = str(job["status"]) if job else ""
    if status == "submitted_verified":
        return "applied", "Recorded as applied."
    return ("error" if code else "cancelled"), message or ("The run ended with an error." if code else "Ended without submitting.")


def run_session(job_ids: list[int], directory: Path) -> int:
    folder = session_dir(directory)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(folder / "session.lock", "a+") as lock:
        try:
            file_lock.lock(lock, blocking=False)
        except BlockingIOError:
            print("Another application session is already running.")
            return 1
        from application_autopilot import interaction
        from application_autopilot.application_runner import LAST_RESULT, start_application
        from application_autopilot.db import connect, get_job
        from application_autopilot.draft_queue import ensure_named_documents

        bridge = Bridge(folder, directory)
        builtins.input = bridge.input
        interaction.HANDLERS["choice"] = bridge.choice
        bridge._state(status="running", jobs=job_ids, results={}, request=None)
        results: dict[str, str] = {}
        stopped = False
        for position, job_id in enumerate(job_ids, start=1):
            if bridge._stop_requested():
                stopped = True
            if stopped:
                set_progress(job_id, "stopped", "Not started: the session was stopped.", directory)
                results[str(job_id)] = "stopped"
                continue
            bridge.current_job = job_id
            connection = connect(directory)
            try:
                row, _ = get_job(connection, job_id)
            finally:
                connection.close()
            if row is None:
                set_progress(job_id, "error", "This job no longer exists locally.", directory)
                results[str(job_id)] = "error"
                continue
            job = dict(row)
            bridge._state(current_job=job_id, current_title=f"{job['title']} @ {job['company']}", position=position, total=len(job_ids))
            set_progress(job_id, "running", "Opening the application…", directory)
            print("\n" + "=" * 72 + f"\nApplication {position} of {len(job_ids)}: job {job_id} · {job['title']} @ {job['company']}", flush=True)
            documents = ensure_named_documents(job, directory)
            if not documents["resume"]:
                set_progress(job_id, "error", "No reviewed CV PDF is saved for this role. Approve its drafts in Application desk first.", directory)
                results[str(job_id)] = "error"
                continue
            LAST_RESULT.clear()
            try:
                code = start_application(job_id, None, None, directory, resume_pdf_path=documents["resume"], letter_pdf_path=documents["letter"])
                state, message = _outcome(job_id, code, directory)
            except SessionStopped:
                set_progress(job_id, "stopped", "Stopped by you before submitting.", directory)
                results[str(job_id)] = "stopped"
                stopped = True
                continue
            except MarkedApplied:  # recorded by the dashboard already (locally and in Reactive Resume)
                from application_autopilot.interaction import HANDLERS

                for name in ("autofill", "ai_check", "next"):
                    HANDLERS.pop(name, None)
                set_progress(job_id, "applied", "Marked as applied by you during the live session.", directory, finished_at=_now())
                results[str(job_id)] = "applied"
                bridge._state(results=results, request=None)
                print(f"Result for job {job_id}: applied (marked by you)", flush=True)
                continue
            except Exception as exc:  # record and continue with the next role
                traceback.print_exc()
                state, message = "error", f"{type(exc).__name__}: {exc}"
            from application_autopilot.interaction import HANDLERS

            for name in ("autofill", "ai_check", "next"):  # that role's browser is closed now
                HANDLERS.pop(name, None)
            set_progress(job_id, state, message, directory, finished_at=_now())
            results[str(job_id)] = state
            bridge._state(results=results)
            print(f"Result for job {job_id}: {STATE_LABELS.get(state, (state,))[0]} · {message}", flush=True)
        bridge.current_job = None
        bridge._state(status="stopped" if stopped else "finished", results=results, request=None, finished_at=_now())
        print("\nSession finished: " + ", ".join(f"job {key} {value}" for key, value in results.items()), flush=True)
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run applications from the dashboard, one after another.")
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--jobs", type=int, nargs="+", required=True)
    args = parser.parse_args(argv)
    directory = Path(args.data_dir).expanduser().resolve()
    os.environ["APPLICATION_AUTOPILOT_DATA_DIR"] = str(directory)
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except AttributeError:
        pass
    from application_autopilot.config import load_local_environment

    load_local_environment()
    return run_session(args.jobs, directory)


if __name__ == "__main__":
    raise SystemExit(main())
