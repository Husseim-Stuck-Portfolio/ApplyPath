"""Archive for historical tracker records that have no original posting link.

Records imported from Reactive Resume without the employer's link cannot be opened, applied
to or synced. Once the user acknowledges that, they are archived: marked Rejected in the local
pipeline (Reactive Resume is not changed) and listed here, so they leave the working lists
but stay in Job overview → Outcomes and in the six-month reapplication checks.
"""

from __future__ import annotations

from datetime import datetime, timezone

from application_autopilot.private_store import load_json, save_json

ARCHIVE_FILE = "archived_history.json"


def load(directory=None) -> dict[str, dict]:
    value = load_json(ARCHIVE_FILE, {}, directory)
    return {str(key): item for key, item in value.items() if str(key).isdigit() and isinstance(item, dict)} if isinstance(value, dict) else {}


def archived_ids(directory=None) -> set[int]:
    return {int(key) for key in load(directory)}


def archive(jobs: list[dict], directory=None) -> int:
    """Mark linkless records Rejected locally and remember them as archived. Records with a link are skipped."""
    from application_autopilot.db import connect, log_activity, update_status

    entries = load(directory)
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    archived = []
    connection = connect(directory)
    try:
        with connection:
            for job in jobs:
                if str(job.get("url") or "").strip():
                    continue
                job_id = int(job["id"])
                update_status(connection, job_id, "rejected")
                entries[str(job_id)] = {"archived_at": stamp, "previous_status": str(job.get("status") or ""),
                                        "title": str(job.get("title") or ""), "company": str(job.get("company") or "")}
                archived.append(job_id)
            if archived:
                log_activity(connection, "Archived linkless history as rejected", source="Local", outcome="completed",
                             result_count=len(archived))
    finally:
        connection.close()
    save_json(ARCHIVE_FILE, entries, directory)
    return len(archived)
