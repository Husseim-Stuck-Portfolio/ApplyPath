"""Reactive Resume → Autopilot: pick up what you marked in the Reactive Resume app.

You move applications on your phone (Reactive Resume app): Rejected (Closed ·
Not selected), Interview (with or without a scheduled interview), Offer,
Closed · No response, Applied. ``pull`` reads the Applications list (GET only)
and applies every *change* it has not seen before to the local pipeline:

========================  =====================================================
Reactive Resume           Autopilot
========================  =====================================================
Applied                   Applied (only when the role was still before applying)
Screening                 Screening + reply "Recruiter call / e-mail"
Interview                 Interview + reply "Interview invitation"; each
                          scheduled interview is copied to the role (🎤, date,
                          time, who, notes) and kept up to date
Offer / Closed·Accepted   Offer
Closed · Not selected     Rejected + reply "Rejection"
Closed · No response      Closed + reply "Closed · no response" (👻)
Closed · I withdrew       Not interested
Closed · other            Closed
========================  =====================================================

Only changes count: a stage is applied once, when it first appears or changes in
Reactive Resume, so a later local edit is not overwritten every three hours.
Forward only for the open stages (Applied never moves an interview back);
a role you rejected locally is never reopened (``db.update_status``).

After the pull, ``followups.close_ghosted`` closes applications with no answer
after ``auto_close_after_days`` (default 50).

Runs: the dashboard starts it in the background when it is due (default every
3 hours, while the dashboard is open), the "Sync now" button runs it at once,
and ``install_schedule`` adds a macOS LaunchAgent so it also runs while the
dashboard is closed (``application-autopilot rx pull``).
"""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from application_autopilot import file_lock
from application_autopilot.private_store import data_dir, load_json, save_json

STATE_FILE = "tracker_pull.json"
LOCK_FILE = "tracker_pull.lock"
LOG_FILE = "tracker_pull.log"
AGENT_LABEL = "com.application-autopilot.rxresume-sync"
DETAIL_STAGES = {"screening", "interview", "offer"}
PRE_APPLICATION = {"discovered", "reviewing", "shortlisted", "preparing", "ready_for_review", "rxresume_saved"}
FORWARD_RANK = {**{status: 0 for status in PRE_APPLICATION}, "submission_unknown": 1, "submitted_verified": 1, "screening": 2, "interview": 3, "offer": 4}
CLOSED_TARGETS = {"not-selected": "rejected", "no-response": "closed", "withdrew": "not_interested", "accepted": "offer", "accepted-other": "closed"}
REPLY_FOR = {"screening": "recruiter_call", "interview": "interview_invite", "offer": "other_reply"}
CLOSED_REPLY_FOR = {"not-selected": "rejection", "no-response": "no_response"}
STAGE_LABELS = {"saved": "Saved", "applied": "Applied", "screening": "Screening", "interview": "Interview", "offer": "Offer", "closed": "Closed"}
REASON_LABELS = {"not-selected": "Not selected", "no-response": "No response", "withdrew": "I withdrew", "accepted": "Accepted offer",
                 "accepted-other": "Accepted another offer"}
INTERVIEW_KINDS = {"screening": "Recruiter screen", "technical": "Technical / case", "behavioral": "Team / culture", "onsite": "Final", "other": "Other"}
_RUNNING = threading.Lock()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(value: datetime | None = None) -> str:
    return (value or _now()).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse(value) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value or "").strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


# ------------------------------------------------------------------ settings and state
def load_state(directory=None) -> dict:
    value = load_json(STATE_FILE, {}, directory)
    try:
        hours = max(1, min(24, int(value.get("every_hours", 3))))
    except (TypeError, ValueError):
        hours = 3
    return {
        "enabled": bool(value.get("enabled", False)),
        "every_hours": hours,
        "last_run_at": str(value.get("last_run_at") or ""),
        "last_ok_at": str(value.get("last_ok_at") or ""),
        "last_result": value.get("last_result") if isinstance(value.get("last_result"), dict) else {},
        "seen": value.get("seen") if isinstance(value.get("seen"), dict) else {},
        "changes": [item for item in value.get("changes", []) if isinstance(item, dict)][-60:],
    }


def save_settings(directory=None, *, enabled: bool | None = None, every_hours: int | None = None) -> dict:
    state = load_state(directory)
    if enabled is not None:
        state["enabled"] = bool(enabled)
    if every_hours is not None:
        state["every_hours"] = max(1, min(24, int(every_hours)))
    save_json(STATE_FILE, state, directory)
    return state


def next_due(state: dict) -> datetime | None:
    last = _parse(state.get("last_run_at"))
    return None if last is None else last + timedelta(hours=state["every_hours"])


def is_due(directory=None, now: datetime | None = None) -> bool:
    state = load_state(directory)
    if not state["enabled"]:
        return False
    due = next_due(state)
    return due is None or (now or _now()) >= due


# ------------------------------------------------------------------ matching
def _local_index(connection) -> dict:
    from application_autopilot.db import canonicalize_url

    index: dict[str, dict] = {"by_rx": {}, "by_url": {}}
    for row in connection.execute("SELECT job_id, external_id FROM integration_syncs WHERE integration = 'rxresume' AND external_id != ''"):
        index["by_rx"][str(row["external_id"])] = int(row["job_id"])
    for row in connection.execute("SELECT job_id, source_key FROM job_sources WHERE source = 'rxresume_import'"):
        index["by_rx"].setdefault(str(row["source_key"]), int(row["job_id"]))
    for row in connection.execute("SELECT id, canonical_url FROM jobs"):
        index["by_url"][str(row["canonical_url"])] = int(row["id"])
    index["canonical"] = canonicalize_url
    return index


def _match(application: dict, index: dict) -> int | None:
    app_id = str(application.get("id") or "")
    if app_id in index["by_rx"]:
        return index["by_rx"][app_id]
    url = str(application.get("sourceUrl") or "").strip()
    if url:
        try:
            return index["by_url"].get(index["canonical"](url))
        except ValueError:
            return None
    return None


def target_status(status: str, reason: str) -> str:
    """The local stage for a Reactive Resume stage ("" = nothing to do)."""
    if status == "closed":
        return CLOSED_TARGETS.get(reason, "closed")
    return {"applied": "submitted_verified", "screening": "screening", "interview": "interview", "offer": "offer"}.get(status, "")


def describe(status: str, reason: str) -> str:
    label = STAGE_LABELS.get(status, status.title() or "Unknown")
    return label + (f" · {REASON_LABELS.get(reason, reason)}" if status == "closed" and reason else "")


# ------------------------------------------------------------------ interviews
def _interview_fields(entry: dict) -> dict:
    start = _parse(entry.get("at"))
    local = start.astimezone() if start else None
    try:
        minutes = int(entry.get("durationMinutes") or 60)
    except (TypeError, ValueError):
        minutes = 60
    kind = str(entry.get("kind") or "other")
    audience = str(entry.get("audience") or "")
    stage = "Hiring manager" if audience == "hiring-manager" and kind in {"other", "behavioral"} else INTERVIEW_KINDS.get(kind, "Other")
    location = str(entry.get("location") or "").strip()
    lowered = location.casefold()
    if kind == "onsite":
        fmt = "On-site"
    elif any(word in lowered for word in ("zoom", "teams", "meet", "webex", "http", "video")):
        fmt = "Video call"
    elif any(word in lowered for word in ("phone", "telefon", "call")):
        fmt = "Phone"
    else:
        fmt = "Not known yet"
    people = [" ".join(filter(None, (str(item.get("name") or "").strip(), f"({item['role']})" if item.get("role") else "")))
              for item in entry.get("participants") or [] if isinstance(item, dict) and item.get("name")]
    note = " · ".join(filter(None, (str(entry.get("notes") or "").strip(), f"Where: {location}" if location else "")))
    done = bool(start and start + timedelta(minutes=minutes) < _now())
    return {"date": local.date().isoformat() if local else "", "time": local.strftime("%H:%M") if local else "", "stage": stage,
            "format": fmt, "with": ", ".join(people)[:160], "note": ("From Reactive Resume. " + note).strip()[:1500], "done": done}


def sync_interviews(job_id: int, detail: dict, *, company: str = "", directory=None) -> list[str]:
    """Copy the interviews scheduled in Reactive Resume to the role (🎤), update the ones copied before."""
    from application_autopilot import role_marks

    changes: list[str] = []
    existing = {item.get("rx_id"): item for item in role_marks.interviews_for(job_id, directory=directory) if item.get("rx_id")}
    for entry in detail.get("activity") or []:
        if not isinstance(entry, dict) or entry.get("type") != "interview" or not entry.get("id"):
            continue
        fields = _interview_fields(entry)
        current = existing.get(str(entry["id"]))
        if current is None:
            role_marks.add_interview(job_id, on=fields["date"], at=fields["time"], stage=fields["stage"], format=fields["format"],
                                     with_whom=fields["with"], note=fields["note"], done=fields["done"], company=company,
                                     directory=directory, rx_id=str(entry["id"]))
            changes.append(f"interview added · {fields['date'] or 'date to be confirmed'} {fields['time']}".strip())
            continue
        update = {key: fields[key] for key in ("date", "time", "with") if fields[key] and current.get(key) != fields[key]}
        if fields["done"] and not current.get("done"):
            update["done"] = True
        if update:
            role_marks.update_interview(job_id, current["id"], directory=directory, **update)
            changes.append("interview updated · " + ", ".join(sorted(update)))
    return changes


# ------------------------------------------------------------------ the pull
def _fetchers():
    from application_autopilot.rxresume import RxResumeClient

    client = RxResumeClient.for_application_history_from_environment()
    return client.list_applications, client.get_application


def _apply_stage(connection, job: dict, status: str, reason: str, application: dict, directory) -> str:
    """Move the local role for one changed Reactive Resume stage. Returns a short description or ""."""
    from application_autopilot.db import record_application, update_status
    from application_autopilot.followups import load_followup_log, record_reply

    job_id = int(job["id"])
    target = target_status(status, reason)
    local = str(job.get("status") or "")
    if not target or local == target:
        return ""
    changed_on = (_parse(application.get("updatedAt")) or _now()).astimezone().date()
    applied_day = (_parse(application.get("appliedAt")) or _now()).astimezone().date()
    applied_day = min(applied_day, date.today())
    if status == "applied":
        if local not in PRE_APPLICATION:
            return ""
        with connection:
            if not record_application(connection, job_id, applied_day.isoformat(),
                                      evidence_reference=f"Marked Applied in Reactive Resume ({application.get('id')})",
                                      notes="Synced from Reactive Resume"):
                return ""
        return "Applied"
    local_rank = FORWARD_RANK.get(local)
    if status in FORWARD_RANK and local_rank is not None and local_rank >= FORWARD_RANK[status]:
        return ""  # open stages only move forward; a closed local role reopens (never a rejected one: update_status)
    with connection:
        has_history = connection.execute("SELECT 1 FROM application_history WHERE job_id = ? LIMIT 1", (job_id,)).fetchone()
        if not has_history and status != "saved":
            connection.execute(
                "INSERT OR IGNORE INTO application_history (job_id, applied_on, evidence_reference, notes, created_at) VALUES (?, ?, ?, ?, ?)",
                (job_id, applied_day.isoformat(), f"Reactive Resume stage: {status}", "Synced from Reactive Resume", _stamp()),
            )
        if not update_status(connection, job_id, target):
            return ""
    reply = CLOSED_REPLY_FOR.get(reason) if status == "closed" else REPLY_FOR.get(status)
    if reply:
        replies = [item for item in load_followup_log(directory).get(str(job_id), []) if item.get("kind") == "reply"]
        if not any(item.get("outcome") == reply for item in replies):
            record_reply(job_id, reply, changed_on, note="Marked in Reactive Resume.", directory=directory)
    return {"rejected": "Rejected", "closed": "Closed", "not_interested": "Not interested", "offer": "Offer", "interview": "Interview",
            "screening": "Screening"}.get(target, target)


def pull(directory=None, *, fetch_list=None, fetch_detail=None, close_ghosts: bool = True, push_ghosts: bool = True) -> dict:
    """Read Reactive Resume and apply the new stage changes locally. Safe to run any time; one run at a time."""
    from application_autopilot.db import connect, log_activity

    folder = data_dir(directory)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(folder / LOCK_FILE, "a+") as lock:
        try:
            file_lock.lock(lock, blocking=False)
        except BlockingIOError:
            return {"ok": False, "error": "Another sync is running.", "changes": []}
        state = load_state(directory)
        started = _stamp()
        state["last_run_at"] = started
        result: dict = {"ok": True, "at": started, "checked": 0, "matched": 0, "unmatched": 0, "changes": [], "ghosts_closed": 0, "error": ""}
        try:
            if fetch_list is None or fetch_detail is None:
                default_list, default_detail = _fetchers()
                fetch_list = fetch_list or default_list
                fetch_detail = fetch_detail or default_detail
            applications = [item for item in fetch_list() if isinstance(item, dict) and item.get("id") and not item.get("trashedAt")]
        except Exception as exc:  # noqa: BLE001 - shown in the dashboard, retried at the next run
            result.update(ok=False, error=str(exc).splitlines()[0][:300] if str(exc) else type(exc).__name__)
            state["last_result"] = result
            save_json(STATE_FILE, state, directory)
            return result
        seen: dict = state["seen"]
        connection = connect(directory)
        try:
            index = _local_index(connection)
            for application in applications:
                result["checked"] += 1
                app_id = str(application["id"])
                status = str(application.get("status") or "").casefold()
                reason = str(application.get("closedReason") or "").casefold().replace("_", "-")
                updated = str(application.get("updatedAt") or "")
                before = seen.get(app_id) or {}
                job_id = _match(application, index)
                if job_id is None:
                    result["unmatched"] += 1
                    seen[app_id] = {"status": status, "reason": reason, "updated": updated, "job_id": None}
                    continue
                result["matched"] += 1
                row = connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                if row is None:
                    continue
                job = dict(row)
                notes: list[str] = []
                if not before or before.get("status") != status or before.get("reason") != reason:
                    try:
                        moved = _apply_stage(connection, job, status, reason, application, directory)
                    except ValueError as exc:  # e.g. the six-month rule
                        moved = ""
                        notes.append(f"not moved: {exc}")
                    if moved:
                        notes.append(f"{moved} (Reactive Resume: {describe(status, reason)})")
                needs_detail = status in DETAIL_STAGES or (before.get("status") in DETAIL_STAGES and status == "closed")
                if needs_detail and (not before or before.get("updated") != updated or before.get("status") != status):
                    try:
                        detail = fetch_detail(app_id)
                        notes += sync_interviews(job_id, detail, company=str(job.get("company") or ""), directory=directory)
                        if status == "interview" and not any(item.get("type") == "interview" for item in detail.get("activity") or []):
                            from application_autopilot import role_marks

                            if not role_marks.interviews_for(job_id, directory=directory):
                                role_marks.add_interview(job_id, note="Marked Interview in Reactive Resume · no date yet.", company=str(job.get("company") or ""),
                                                         directory=directory)
                                notes.append("interview expected · date to be confirmed")
                    except Exception as exc:  # noqa: BLE001 - the stage moved; interviews come with the next run
                        notes.append(f"interviews not read: {str(exc).splitlines()[0][:120]}")
                        updated = before.get("updated", "")  # read them again next time
                seen[app_id] = {"status": status, "reason": reason, "updated": updated, "job_id": job_id}
                if notes:
                    result["changes"].append({"at": started, "job_id": job_id, "title": str(job.get("title") or ""),
                                              "company": str(job.get("company") or ""), "change": "; ".join(notes)})
            if result["changes"]:
                with connection:
                    log_activity(connection, "Reactive Resume stages synced", source="Reactive Resume", outcome="completed",
                                 result_count=len(result["changes"]), detail="; ".join(f"#{item['job_id']} {item['change']}" for item in result["changes"])[:1900])
        finally:
            connection.close()
        if close_ghosts:
            from application_autopilot.followups import close_ghosted

            try:
                for item in close_ghosted(directory, push=push_ghosts):
                    result["ghosts_closed"] += 1
                    result["changes"].append({"at": started, "job_id": item["job_id"], "title": item["title"], "company": item["company"],
                                              "change": f"👻 Closed · no answer after {item['days']} days"
                                                        + (f" (Reactive Resume: {item['rxresume']})" if item["rxresume"] else "")})
            except Exception as exc:  # noqa: BLE001
                result["error"] = f"Ghost check failed: {exc}"
        state = load_state(directory) | {"seen": seen, "last_run_at": started}
        state["last_ok_at"] = started
        state["last_result"] = {key: value for key, value in result.items() if key != "changes"} | {"change_count": len(result["changes"])}
        state["changes"] = (state["changes"] + result["changes"])[-60:]
        save_json(STATE_FILE, state, directory)
        return result


def run_in_background_if_due(directory=None) -> bool:
    """Dashboard: start a pull in a background thread when it is due. Returns True when one was started."""
    if not is_due(directory) or not _RUNNING.acquire(blocking=False):
        return False

    def work():
        try:
            pull(directory)
        except Exception:  # noqa: BLE001 - recorded at the next run
            pass
        finally:
            _RUNNING.release()

    threading.Thread(target=work, name="rxresume-pull", daemon=True).start()
    return True


def is_running() -> bool:
    return _RUNNING.locked()


# ------------------------------------------------------------------ macOS background schedule
def agent_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{AGENT_LABEL}.plist"


def schedule_status() -> dict:
    path = agent_path()
    if not path.is_file():
        return {"installed": False, "every_hours": 0, "path": str(path)}
    try:
        value = plistlib.loads(path.read_bytes())
    except Exception:  # noqa: BLE001
        value = {}
    return {"installed": True, "every_hours": int(value.get("StartInterval", 0)) // 3600, "path": str(path)}


def install_schedule(project_root: str | Path, directory=None, *, every_hours: int = 3, python: str | None = None) -> dict:
    """Run ``application-autopilot rx pull`` every few hours with launchd, also while the dashboard is closed (macOS)."""
    if sys.platform != "darwin":
        raise RuntimeError("The background schedule uses macOS launchd. On other systems the dashboard syncs while it is open.")
    folder = data_dir(directory)
    hours = max(1, min(24, int(every_hours)))
    payload = {
        "Label": AGENT_LABEL,
        "ProgramArguments": [python or sys.executable, "-m", "application_autopilot", "--data-dir", str(folder), "rx", "pull"],
        "WorkingDirectory": str(Path(project_root)),
        "StartInterval": hours * 3600,
        "RunAtLoad": True,
        "StandardOutPath": str(folder / LOG_FILE),
        "StandardErrorPath": str(folder / LOG_FILE),
        "ProcessType": "Background",
    }
    path = agent_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    domain = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", domain, str(path)], capture_output=True, check=False)
    path.write_bytes(plistlib.dumps(payload))
    loaded = subprocess.run(["launchctl", "bootstrap", domain, str(path)], capture_output=True, text=True, check=False)
    if loaded.returncode != 0:
        raise RuntimeError("launchd did not accept the schedule: " + (loaded.stderr.strip() or f"exit {loaded.returncode}"))
    save_settings(directory, every_hours=hours)
    return schedule_status()


def remove_schedule() -> dict:
    path = agent_path()
    if path.is_file():
        subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}", str(path)], capture_output=True, check=False)
        path.unlink()
    return schedule_status()
