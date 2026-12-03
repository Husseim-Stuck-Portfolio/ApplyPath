"""`application-autopilot doctor`: check the local setup and any configured integrations.

Read-only by default. It never prints secret values: keys and tokens are only
reported as "set (N characters)". Network checks use GET requests, except the
optional integrations are checked only when configured. ``--retry-sync``
re-sends one job record to the user's own private Supabase through the Worker
(an idempotent upsert).
"""

from __future__ import annotations

import difflib
import json
import os
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from application_autopilot.config import KNOWN_NAMES, LOADED_ENV, PROJECT_ROOT, read_env_file

OK, WARN, FAIL = "✓", "!", "✗"
APPLY_STATUSES = {"shortlisted", "preparing", "ready_for_review", "submitted_verified"}


class Report:
    def __init__(self) -> None:
        self.failures = 0
        self.warnings = 0

    def line(self, mark: str, text: str, hint: str = "") -> None:
        if mark == FAIL:
            self.failures += 1
        elif mark == WARN:
            self.warnings += 1
        print(f"  {mark} {text}")
        if hint:
            for row in hint.splitlines():
                print(f"      → {row}")

    def section(self, title: str) -> None:
        print(f"\n{title}")


def _masked(value: str) -> str:
    return f"set ({len(value)} characters)" if value else "missing"


def _http_get(url: str, headers: dict[str, str], timeout: int = 20) -> tuple[int | None, str]:
    request = Request(url, headers={"User-Agent": "ApplicationAutopilot/doctor", "Accept": "application/json", **headers}, method="GET")
    try:
        with urlopen(request, timeout=timeout) as response:
            return response.status, response.read(2000).decode("utf-8", errors="replace")
    except HTTPError as exc:
        try:
            body = exc.read(2000).decode("utf-8", errors="replace")
        except OSError:
            body = ""
        return exc.code, body
    except (URLError, TimeoutError, OSError) as exc:
        return None, str(getattr(exc, "reason", exc))


def _error_text(body: str) -> str:
    try:
        value = json.loads(body)
    except (json.JSONDecodeError, TypeError):
        return ""
    if isinstance(value, dict):
        return str(value.get("error") or value.get("message") or "")[:200]
    return ""


def check_python(report: Report) -> None:
    report.section("1 · Python environment")
    executable = Path(sys.executable)
    venv = PROJECT_ROOT / ".venv"
    in_project_venv = str(executable).startswith(str(venv)) or Path(sys.prefix).resolve() == venv.resolve()
    if in_project_venv:
        report.line(OK, f"Running from the project virtual environment ({executable})")
    else:
        report.line(FAIL, f"Running from {executable}, not the project .venv",
                    f'Use: source "{venv}/bin/activate"  (or call "{venv}/bin/application-autopilot" directly)')
    if os.environ.get("CONDA_DEFAULT_ENV"):
        report.line(OK if in_project_venv else WARN, f"conda environment `{os.environ['CONDA_DEFAULT_ENV']}` is also active in this shell"
                    + (" (harmless while the .venv comes first)" if in_project_venv else ""))


def check_browser(report: Report) -> None:
    report.section("2 · Browser support (Playwright)")
    try:
        from playwright.sync_api import sync_playwright
        import playwright
    except ImportError:
        report.line(FAIL, "Playwright is not importable from this Python",
                    f'"{sys.executable}" -m pip install -e ".[browser]"\n"{sys.executable}" -m playwright install chromium')
        return
    try:
        from importlib.metadata import version as package_version

        version = package_version("playwright")
    except Exception:
        version = getattr(playwright, "__version__", "")
    report.line(OK, f"Playwright {version} imports from {sys.executable}".replace("  ", " "))
    try:
        with sync_playwright() as runtime:
            path = Path(runtime.chromium.executable_path)
    except Exception as exc:  # the driver itself failed to start
        report.line(FAIL, f"Playwright driver did not start: {exc}", f'"{sys.executable}" -m playwright install chromium')
        return
    if path.exists():
        report.line(OK, "Chromium for Playwright is installed")
    else:
        report.line(FAIL, "Chromium for Playwright is not installed", f'"{sys.executable}" -m playwright install chromium')


def check_env(report: Report) -> dict[str, str]:
    report.section("3 · Settings in .env (values are never shown)")
    path = Path(LOADED_ENV.get("path") or PROJECT_ROOT / ".env")
    if not path.is_file():
        report.line(OK, f"No .env file at {path}; local-only use does not require one.",
                    "Add integration settings only if you choose Reactive Resume Apply now/tracker features or optional cloud sync.")
        file_values = {}
    else:
        report.line(OK, f"Loaded {path}")
        file_values = read_env_file(path)
    details = {
        "RXRESUME_API_KEY": "Reactive Resume read-only key; needed for the built-in Apply now workflow.",
        "RXRESUME_WRITE_API_KEY": "Reactive Resume Full access tracker key; needed to create or update Apply now records.",
        "APPLICATION_AUTOPILOT_API_URL": "Cloud Worker URL; only for optional cloud copies of selected job records.",
        "APPLICATION_AUTOPILOT_API_TOKEN": "Cloud Worker token; only for optional cloud copies of selected job records.",
        "RXRESUME_BASE_URL": "Optional Reactive Resume server override (default https://rxresu.me).",
    }
    for name in ("RXRESUME_API_KEY", "RXRESUME_WRITE_API_KEY", "APPLICATION_AUTOPILOT_API_URL",
                 "APPLICATION_AUTOPILOT_API_TOKEN", "RXRESUME_BASE_URL"):
        value = os.environ.get(name, "")
        label = "RXRESUME_WRITE_API_KEY (`Autopilot job tracking`)" if name == "RXRESUME_WRITE_API_KEY" else name
        shown = value if name in {"RXRESUME_BASE_URL", "APPLICATION_AUTOPILOT_API_URL"} else _masked(value)
        if value:
            report.line(OK, f"{label}: {shown}")
        else:
            report.line(OK, f"{label}: not set (optional). {details[name]}")
    for name in LOADED_ENV.get("shell_overrides", []):
        report.line(WARN, f"{name} is also exported in your shell with a different value; the shell value wins over .env",
                    f"Remove the old export (e.g. from ~/.zshrc or a conda env), or run: unset {name}")
    for name in LOADED_ENV.get("unknown_names", []):
        guess = difflib.get_close_matches(name, sorted(KNOWN_NAMES), n=1, cutoff=0.8)
        if guess:
            report.line(WARN, f"Unknown setting `{name}` in .env – did you mean `{guess[0]}`?", f"Rename it to {guess[0]} in {path}")
    _ = file_values
    return file_values


def check_rxresume(report: Report) -> None:
    report.section("4 · Reactive Resume API (read-only GET requests)")
    if not os.environ.get("RXRESUME_API_KEY", "").strip() and not os.environ.get("RXRESUME_WRITE_API_KEY", "").strip():
        report.line(OK, "Not configured; Reactive Resume keys are needed only for the built-in Apply now and tracker integration.")
        return
    base = os.environ.get("RXRESUME_BASE_URL", "https://rxresu.me").strip().rstrip("/") or "https://rxresu.me"
    if urlsplit(base).scheme != "https":
        report.line(FAIL, f"RXRESUME_BASE_URL must be https: {base}")
        return
    api = f"{base}/api/openapi"
    report.line(OK, f"Base URL {base} · endpoints {api}/resumes and {api}/applications")
    keys = (("RXRESUME_API_KEY", "read-only key"), ("RXRESUME_WRITE_API_KEY", "tracker key (GET only here)"))
    results: dict[tuple[str, str], int | None] = {}
    for name, label in keys:
        key = os.environ.get(name, "").strip()
        if not key:
            continue
        for path in ("resumes", "applications"):
            status, body = _http_get(f"{api}/{path}?{urlencode({'limit': 1})}", {"x-api-key": key})
            results[(name, path)] = status
            if status is None:
                report.line(FAIL, f"Could not reach Reactive Resume ({body[:120]})", "Check your internet connection or VPN, then run doctor again.")
                return
            if status == 200:
                report.line(OK, f"{label}: GET /{path} → 200")
            elif status in {401, 403}:
                report.line(WARN, f"{label}: GET /{path} → {status} (key rejected or lacks this permission)")
            else:
                report.line(WARN, f"{label}: GET /{path} → {status} {_error_text(body)}")
    read_resumes = results.get(("RXRESUME_API_KEY", "resumes"))
    if read_resumes in {401, 403}:
        report.line(FAIL, "The read-only key (RXRESUME_API_KEY) is rejected: it is expired, revoked, mistyped or from another account",
                    "In Reactive Resume open Settings → Developer → API keys, create a new key and replace RXRESUME_API_KEY in .env.")
    applications_ok = 200 in {results.get(("RXRESUME_API_KEY", "applications")), results.get(("RXRESUME_WRITE_API_KEY", "applications"))}
    if not applications_ok:
        report.line(FAIL, "No key can read the Applications list, so `apply start/queue` stops with HTTP 401",
                    "In Reactive Resume open Settings → Developer → API keys, create a new key,\n"
                    "and replace RXRESUME_API_KEY and/or the `Autopilot job tracking` value in .env. Then run doctor again.")
    elif results.get(("RXRESUME_API_KEY", "applications")) != 200:
        report.line(OK, "Application runs fall back to the tracker key for the Applications list (GET only)")
    if results.get(("RXRESUME_WRITE_API_KEY", "applications")) in {401, 403}:
        report.line(FAIL, "The tracker key is rejected; Saved/Applied tracker updates will fail",
                    "Create a new Full access key named `Autopilot job tracking` and replace it in .env.")


def check_worker(report: Report, retry_job: int | None, data_dir) -> None:
    report.section("5 · Cloudflare Worker + Supabase")
    url = os.environ.get("APPLICATION_AUTOPILOT_API_URL", "").strip().rstrip("/")
    token = os.environ.get("APPLICATION_AUTOPILOT_API_TOKEN", "").strip()
    if not url and not token and retry_job is None:
        report.line(OK, "Not configured; Cloudflare and Supabase are optional and only used for selected-job cloud copies.")
        return
    if not url:
        report.line(FAIL, "APPLICATION_AUTOPILOT_API_URL is not set", "Configure your optional cloud Worker or leave cloud sync disabled.")
        return
    if not token:
        report.line(FAIL, "APPLICATION_AUTOPILOT_API_TOKEN is not set", "Configure your optional cloud Worker token or leave cloud sync disabled.")
        return
    report.line(OK, f"Worker {url} (deployed from ./cloudflare in your own Cloudflare account)")
    status, body = _http_get(f"{url}/health", {})
    if status == 200:
        report.line(OK, "GET /health → 200")
    else:
        if status is None:
            report.line(FAIL, f"Could not reach the Worker ({body[:120]})", "Check your internet connection or VPN, then run doctor again.")
        else:
            report.line(FAIL, f"GET /health → {status} {body[:120]}", "Check the Worker in the Cloudflare dashboard, or redeploy: cd cloudflare && npx wrangler deploy")
        return
    if not token:
        report.line(FAIL, "APPLICATION_AUTOPILOT_API_TOKEN is not set")
        return
    status, body = _http_get(f"{url}/api/v1/jobs?limit=1", {"Authorization": f"Bearer {token}"})
    if status == 200:
        report.line(OK, "Authenticated GET /api/v1/jobs → 200 (token, Worker secrets and Supabase read all work)")
    elif status == 401:
        report.line(FAIL, "Authenticated GET → 401: the token in .env does not match the Worker secret AUTOPILOT_API_TOKEN",
                    "cd cloudflare && npx wrangler secret put AUTOPILOT_API_TOKEN   (paste the same value as in .env)")
    else:
        report.line(FAIL, f"Authenticated GET → {status}: {_error_text(body) or body[:120]}",
                    "Check SUPABASE_URL / SUPABASE_SECRET_KEY on the Worker: cd cloudflare && npx wrangler secret list")
    if retry_job is not None:
        from application_autopilot.cloud_sync import CloudSyncError, sync_local_jobs

        try:
            result = sync_local_jobs(data_dir, [retry_job])
            report.line(OK, f"Re-sent job {retry_job} to Supabase: {result}")
        except CloudSyncError as exc:
            hint = ""
            if "invalid response" in str(exc).lower():
                hint = ("The deployed Worker still has the empty-reply bug. Deploy the fixed Worker:\n"
                        f"cd \"{PROJECT_ROOT / 'cloudflare'}\" && npx wrangler deploy")
            report.line(FAIL, f"Re-sending job {retry_job} failed: {exc}", hint)
    else:
        report.line(OK, "Write path not tested (add --retry-sync with --job to re-send one job record)")


def check_ai_provider(report: Report) -> None:
    report.section("6 · Selected AI provider")
    try:
        from application_autopilot.ai_provider import provider_status, selected_ai_provider

        provider = selected_ai_provider()
        ready, reason = provider_status(provider, force=True)
        report.line(OK if ready or provider == "manual" else WARN, reason)
    except Exception as exc:
        report.line(WARN, f"Selected AI provider check failed: {exc}")
        provider = ""
    if provider == "claude_code":
        try:
            from application_autopilot.project_skills import install

            project_root = Path(__file__).resolve().parents[2]
            result = install(project_root, force_check=True)
            if result["error"]:
                report.line(WARN, "Project skills for Claude Code: " + result["error"])
            else:
                changed = result["installed"] + result["updated"]
                report.line(OK, "Project skills humanizer + application-writing are in .claude/skills" + (f" (just installed {len(changed)} file(s))" if changed else ""),
                            "Kept your own edits: " + ", ".join(result["kept"]) if result["kept"] else "")
        except Exception as exc:
            report.line(WARN, f"Project skills check failed: {exc}")


def check_job(report: Report, job_id: int, data_dir) -> None:
    report.section(f"7 · Job {job_id}")
    from application_autopilot.db import connect, get_job, list_integration_syncs
    from application_autopilot.draft_queue import latest_drafts, prepared_documents

    connection = connect(data_dir)
    try:
        job, _ = get_job(connection, job_id)
        syncs = {row["integration"]: dict(row) for row in list_integration_syncs(connection) if int(row["job_id"]) == job_id}
    finally:
        connection.close()
    if not job:
        report.line(FAIL, f"Job {job_id} does not exist in the local database")
        return
    job = dict(job)
    report.line(OK, f"{job['title']} @ {job['company']} · status `{job['status']}`")
    if job["status"] in APPLY_STATUSES:
        report.line(OK, "Status allows an application run (no reset or requeue needed)")
    elif job["status"] == "submission_unknown":
        report.line(FAIL, "A previous run ended with an uncertain submission",
                    f"Check the employer site/email. If it was sent: application-autopilot apply confirm {job_id} --reference '…'.\n"
                    "If not, move it back to Prepare in the dashboard Pipeline.")
    else:
        report.line(FAIL, f"Status `{job['status']}` cannot start an application", "Move it to Shortlist or Prepare in the dashboard Pipeline.")
    if not str(job.get("url") or "").strip():
        report.line(FAIL, "No original posting URL")
    directory = Path(data_dir) if data_dir else None
    documents = prepared_documents(job_id, directory)
    if documents["resume"]:
        report.line(OK, f"Reviewed PDFs: {documents['resume'].name}" + (f", {documents['letter'].name}" if documents["letter"] else " (no letter)"))
    else:
        report.line(WARN, "No reviewed PDFs saved; `apply queue` will skip this job")
    drafts = latest_drafts(job_id, directory)
    if drafts.get("unanswered"):
        report.line(WARN, f"The AI brief listed {drafts['unanswered']} application question(s) without an approved answer; the run will pause until they are approved in Answer library")
    supabase = syncs.get("supabase")
    if supabase and supabase.get("state") == "failed":
        report.line(WARN, f"Last cloud sync failed ({supabase.get('updated_at')}): {supabase.get('detail')}")
    print(f"\n  Next: application-autopilot apply queue {job_id}")


def run_doctor(job_id: int | None = None, retry_sync: bool = False, data_dir=None, skip_network: bool = False) -> int:
    from application_autopilot.db import database_path

    directory = database_path(data_dir).parent
    report = Report()
    print("ApplyPath doctor — secrets are never printed.")
    check_python(report)
    check_browser(report)
    check_env(report)
    if not skip_network:
        check_rxresume(report)
        check_worker(report, job_id if retry_sync else None, directory)
    check_ai_provider(report)
    if job_id is not None:
        check_job(report, job_id, directory)
    print(f"\nSummary: {report.failures} problem(s), {report.warnings} warning(s).")
    return 1 if report.failures else 0
