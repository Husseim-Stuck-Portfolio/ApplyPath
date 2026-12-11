from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from .deduplication import add_months, same_role

STATUSES = (
    "discovered",
    "reviewing",
    "shortlisted",
    "preparing",
    "ready_for_review",
    "submitted_verified",
    "submission_unknown",
    "rxresume_saved",
    "screening",
    "interview",
    "offer",
    "rejected",
    "not_interested",
    "closed",
)

SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    canonical_url TEXT NOT NULL UNIQUE,
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    location TEXT NOT NULL DEFAULT '',
    workplace_type TEXT NOT NULL DEFAULT '',
    employment_type TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL,
    description_html TEXT NOT NULL DEFAULT '',
    description_text TEXT NOT NULL DEFAULT '',
    published_at TEXT NOT NULL DEFAULT '',
    content_sha256 TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'discovered',
    submission_evidence TEXT NOT NULL DEFAULT '',
    status_updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS job_sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    source TEXT NOT NULL,
    source_key TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    UNIQUE(source, source_key)
);
CREATE TABLE IF NOT EXISTS activity_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    action TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    query TEXT NOT NULL DEFAULT '',
    region TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL,
    result_count INTEGER NOT NULL DEFAULT 0,
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS integration_syncs (
    integration TEXT NOT NULL,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    external_id TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (integration, job_id)
);
CREATE TABLE IF NOT EXISTS application_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    applied_on TEXT NOT NULL,
    evidence_reference TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE(job_id, applied_on, evidence_reference)
);
CREATE TABLE IF NOT EXISTS job_deduplications (
    duplicate_job_id INTEGER PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
    kept_job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    marked_at TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT 'same employer, title and location',
    CHECK (duplicate_job_id <> kept_job_id)
);
CREATE TABLE IF NOT EXISTS reapply_overrides (
    job_id INTEGER PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
    confirmed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS status_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    status TEXT NOT NULL,
    changed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_status_events_job ON status_events(job_id, changed_at);
CREATE INDEX IF NOT EXISTS idx_jobs_status_seen ON jobs(status, last_seen_at DESC);
CREATE INDEX IF NOT EXISTS idx_job_sources_job_id ON job_sources(job_id);
CREATE INDEX IF NOT EXISTS idx_activity_events_created ON activity_events(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_integration_syncs_job ON integration_syncs(job_id, integration);
CREATE INDEX IF NOT EXISTS idx_application_history_job_date ON application_history(job_id, applied_on DESC);
CREATE INDEX IF NOT EXISTS idx_job_deduplications_kept ON job_deduplications(kept_job_id);
"""


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def canonicalize_url(url: str) -> str:
    parsed = urlsplit(url.strip())
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Job URL must be a valid http or https URL.")
    if parsed.username or parsed.password:
        raise ValueError("Job URLs must not contain embedded credentials.")
    netloc = parsed.netloc.lower()
    return urlunsplit((parsed.scheme.lower(), netloc, parsed.path, parsed.query, ""))


def database_path(data_dir: str | Path | None = None) -> Path:
    configured = data_dir or os.environ.get("APPLICATION_AUTOPILOT_DATA_DIR")
    directory = Path(configured).expanduser() if configured else Path.cwd() / ".application-autopilot"
    return directory / "jobs.sqlite3"


def connect(data_dir: str | Path | None = None) -> sqlite3.Connection:
    path = database_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.executescript(SCHEMA)
    connection.execute(
        """INSERT OR IGNORE INTO application_history (job_id, applied_on, evidence_reference, notes, created_at)
           SELECT id, substr(status_updated_at, 1, 10), submission_evidence,
                  'Imported from the existing application status', status_updated_at
           FROM jobs WHERE status IN ('submitted_verified', 'submission_unknown')"""
    )
    connection.commit()
    return connection


def upsert_job(connection: sqlite3.Connection, item: dict) -> tuple[int, bool]:
    required = ("source", "source_key", "company", "title", "url")
    missing = [key for key in required if not str(item.get(key, "")).strip()]
    if missing:
        raise ValueError("Missing job fields: " + ", ".join(missing))

    canonical_url = canonicalize_url(item["url"])
    seen = now_utc()
    payload = json.dumps(item.get("source_payload", {}), ensure_ascii=False, sort_keys=True)
    content = "\n".join((item.get("title", ""), item.get("location", ""), item.get("description_text", "")))
    content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()

    source_row = connection.execute(
        "SELECT job_id FROM job_sources WHERE source = ? AND source_key = ?",
        (item["source"], item["source_key"]),
    ).fetchone()
    job_row = source_row or connection.execute(
        "SELECT id AS job_id FROM jobs WHERE canonical_url = ?", (canonical_url,)
    ).fetchone()
    created = job_row is None

    if created:
        cursor = connection.execute(
            """INSERT INTO jobs (
                canonical_url, company, title, location, workplace_type, employment_type,
                url, description_html, description_text, published_at, content_sha256,
                first_seen_at, last_seen_at, status_updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                canonical_url, item["company"].strip(), item["title"].strip(),
                item.get("location", "").strip(), item.get("workplace_type", "").strip(),
                item.get("employment_type", "").strip(), item["url"].strip(),
                item.get("description_html", ""), item.get("description_text", ""),
                item.get("published_at", ""), content_hash, seen, seen, seen,
            ),
        )
        job_id = int(cursor.lastrowid)
    else:
        job_id = int(job_row["job_id"])
        connection.execute(
            """UPDATE jobs SET company = ?, title = ?, location = ?, workplace_type = ?,
               employment_type = ?, url = ?, description_html = ?, description_text = ?,
               published_at = ?, content_sha256 = ?, last_seen_at = ? WHERE id = ?""",
            (
                item["company"].strip(), item["title"].strip(), item.get("location", "").strip(),
                item.get("workplace_type", "").strip(), item.get("employment_type", "").strip(),
                item["url"].strip(), item.get("description_html", ""),
                item.get("description_text", ""), item.get("published_at", ""),
                content_hash, seen, job_id,
            ),
        )

    connection.execute(
        """INSERT INTO job_sources (job_id, source, source_key, first_seen_at, last_seen_at, payload_json)
           VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT(source, source_key) DO UPDATE SET
             job_id = excluded.job_id, last_seen_at = excluded.last_seen_at,
             payload_json = excluded.payload_json""",
        (job_id, item["source"], item["source_key"], seen, seen, payload),
    )
    return job_id, created


def list_jobs(connection: sqlite3.Connection, status: str | None = None, limit: int = 50) -> list[sqlite3.Row]:
    if status:
        return connection.execute(
            """SELECT j.*, (SELECT COUNT(*) FROM job_sources s WHERE s.job_id = j.id) AS source_count
               FROM jobs j WHERE j.status = ? ORDER BY j.last_seen_at DESC, j.id DESC LIMIT ?""",
            (status, limit),
        ).fetchall()
    return connection.execute(
        """SELECT j.*, (SELECT COUNT(*) FROM job_sources s WHERE s.job_id = j.id) AS source_count
           FROM jobs j ORDER BY j.last_seen_at DESC, j.id DESC LIMIT ?""",
        (limit,),
    ).fetchall()


def get_job(connection: sqlite3.Connection, job_id: int) -> tuple[sqlite3.Row | None, list[sqlite3.Row]]:
    job = connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if job is None:
        return None, []
    sources = connection.execute(
        "SELECT source, source_key, first_seen_at, last_seen_at FROM job_sources WHERE job_id = ? ORDER BY source",
        (job_id,),
    ).fetchall()
    return job, sources


BEFORE_SHORTLIST = {"discovered", "reviewing", "rxresume_saved"}


def mark_documents_approved(connection: sqlite3.Connection, job_id: int) -> str | None:
    """After the person approves a role's CV and letter: shortlist it if it was not yet, then mark it ready to apply.

    Before, only a role already in Shortlist or Prepare moved on; a role drafted straight from Discover stayed there,
    showed up in Apply now and then failed with "Move this role to Shortlist or Prepare". Returns the new status.
    """
    row = connection.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        return None
    status = str(row["status"])
    if status in BEFORE_SHORTLIST and update_status(connection, job_id, "shortlisted"):
        status = "shortlisted"
    if status in {"shortlisted", "preparing"} and update_status(connection, job_id, "ready_for_review"):
        status = "ready_for_review"
    return status


def update_status(connection: sqlite3.Connection, job_id: int, status: str, evidence: str = "") -> bool:
    if status not in STATUSES:
        raise ValueError("Unsupported status: " + status)
    if status == "submitted_verified" and not evidence.strip():
        raise ValueError("A reference to submission evidence is required for submitted_verified.")
    previous = connection.execute("SELECT status, submission_evidence FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if previous is None:
        return False
    if previous["status"] == "rejected" and status != "rejected":
        return False
    applied_statuses = {"submitted_verified", "submission_unknown"}
    if status in applied_statuses and previous["status"] not in applied_statuses:
        current_job = connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        _validate_application_spacing(connection, dict(current_job), date.today())
    if evidence.strip():
        connection.execute(
            "UPDATE jobs SET status = ?, submission_evidence = ?, status_updated_at = ? WHERE id = ?",
            (status, evidence.strip(), now_utc(), job_id),
        )
    else:
        connection.execute(
            "UPDATE jobs SET status = ?, status_updated_at = ? WHERE id = ?",
            (status, now_utc(), job_id),
        )
    if status != previous["status"]:  # dated history of status changes (rejections, interviews) for reports
        connection.execute("INSERT INTO status_events (job_id, status, changed_at) VALUES (?, ?, ?)", (int(job_id), status, now_utc()))
    if status in applied_statuses and previous["status"] not in applied_statuses:
        now = now_utc()
        connection.execute(
            """INSERT OR IGNORE INTO application_history
               (job_id, applied_on, evidence_reference, notes, created_at)
               VALUES (?, ?, ?, ?, ?)""",
            (int(job_id), now[:10], evidence.strip(), "Recorded from the application stage", now),
        )
    elif status == "submitted_verified" and evidence.strip() and previous["status"] in applied_statuses:
        connection.execute(
            """UPDATE application_history SET evidence_reference = ?
               WHERE id = (SELECT id FROM application_history WHERE job_id = ? ORDER BY applied_on DESC, id DESC LIMIT 1)""",
            (evidence.strip(), int(job_id)),
        )
    return True


def delete_jobs(connection: sqlite3.Connection, job_ids: list[int]) -> int:
    """Permanently remove selected local job records and their dependent local history."""
    normalized = sorted({int(job_id) for job_id in job_ids if int(job_id) > 0})
    if not normalized:
        return 0
    placeholders = ",".join("?" for _ in normalized)
    cursor = connection.execute(f"DELETE FROM jobs WHERE id IN ({placeholders})", normalized)
    deleted = int(cursor.rowcount)
    if deleted:
        log_activity(
            connection,
            "Local job records deleted",
            source="dashboard",
            outcome="completed",
            result_count=deleted,
            detail=f"Deleted local job IDs: {', '.join(map(str, normalized))[:1500]}",
        )
    return deleted


def log_activity(
    connection: sqlite3.Connection,
    action: str,
    *,
    source: str = "",
    query: str = "",
    region: str = "",
    outcome: str = "completed",
    result_count: int = 0,
    detail: str = "",
) -> None:
    """Record a small local-only operational event; never sync this table to the cloud."""
    connection.execute(
        """INSERT INTO activity_events
           (action, source, query, region, outcome, result_count, detail, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            action[:100], source[:100], query[:1000], region[:100], outcome[:40],
            max(0, int(result_count)), detail[:2000], now_utc(),
        ),
    )
    connection.execute(
        "DELETE FROM activity_events WHERE id <= (SELECT COALESCE(MAX(id), 0) - 1000 FROM activity_events)"
    )


def list_activity(connection: sqlite3.Connection, limit: int = 50) -> list[sqlite3.Row]:
    bounded_limit = min(max(int(limit), 1), 500)
    return connection.execute(
        "SELECT * FROM activity_events ORDER BY created_at DESC, id DESC LIMIT ?",
        (bounded_limit,),
    ).fetchall()


def allow_early_reapply(connection: sqlite3.Connection, job_id: int) -> None:
    """You confirmed that you want to apply to this role again although your last application is under six months old.
    Valid for the next application of this role only."""
    connection.execute(
        "INSERT INTO reapply_overrides (job_id, confirmed_at) VALUES (?, ?) ON CONFLICT(job_id) DO UPDATE SET confirmed_at = excluded.confirmed_at",
        (int(job_id), now_utc()),
    )
    log_activity(connection, "Early re-application confirmed", source="dashboard", outcome="completed", result_count=1,
                 detail=f"Job #{int(job_id)} · applying again within six months, confirmed by you")


def early_reapply_allowed(connection: sqlite3.Connection, job_id: int) -> bool:
    return connection.execute("SELECT 1 FROM reapply_overrides WHERE job_id = ?", (int(job_id),)).fetchone() is not None


def early_reapply_ids(connection: sqlite3.Connection) -> set[int]:
    return {int(row[0]) for row in connection.execute("SELECT job_id FROM reapply_overrides")}


def _validate_application_spacing(connection: sqlite3.Connection, job: dict, applied_day: date) -> None:
    rows = connection.execute(
        """SELECT h.applied_on, j.company, j.title, j.location
           FROM application_history h JOIN jobs j ON j.id = h.job_id"""
    ).fetchall()
    prior_dates = sorted(
        date.fromisoformat(str(row["applied_on"])[:10])
        for row in rows
        if same_role(job, dict(row))
    )
    for existing_day in prior_dates:
        if existing_day == applied_day:
            raise ValueError("An application for this same position is already recorded for that date.")

    if job.get("id") is not None and early_reapply_allowed(connection, int(job["id"])):
        return  # you confirmed applying again within six months
    timeline = sorted([*prior_dates, applied_day])
    for earlier, later in zip(timeline, timeline[1:]):
        next_eligible_day = add_months(earlier, 6)
        if later < next_eligible_day:
            raise ValueError(
                f"This position was applied to on {earlier.isoformat()}. "
                f"The next application can be recorded from {next_eligible_day.isoformat()}."
            )


def record_application(
    connection: sqlite3.Connection,
    job_id: int,
    applied_on: str | None = None,
    *,
    evidence_reference: str = "",
    notes: str = "",
    confirmed: bool = False,
) -> bool:
    """Record an application attempt. A reference or explicit confirmation verifies it."""
    applied_day = date.fromisoformat((applied_on or date.today().isoformat())[:10]).isoformat()
    application_date = date.fromisoformat(applied_day)
    if application_date > date.today():
        raise ValueError("Application date cannot be in the future.")
    job_row = connection.execute("SELECT * FROM jobs WHERE id = ?", (int(job_id),)).fetchone()
    if not job_row:
        raise ValueError("The selected posting is no longer in the local inventory.")
    if job_row["status"] == "rejected":
        raise ValueError("This position was marked rejected and cannot be moved back into the application process.")

    reference = evidence_reference.strip()[:500]
    if connection.execute(
        """SELECT 1 FROM application_history
           WHERE job_id = ? AND applied_on = ? AND evidence_reference = ?""",
        (int(job_id), applied_day, reference),
    ).fetchone():
        return False
    _validate_application_spacing(connection, dict(job_row), application_date)

    note = notes.strip()[:2000]
    created = now_utc()
    cursor = connection.execute(
        """INSERT OR IGNORE INTO application_history
           (job_id, applied_on, evidence_reference, notes, created_at)
           VALUES (?, ?, ?, ?, ?)""",
        (int(job_id), applied_day, reference, note, created),
    )
    if not cursor.rowcount:
        return False
    connection.execute("DELETE FROM reapply_overrides WHERE job_id = ?", (int(job_id),))  # an early re-application uses it up

    next_status = "submitted_verified" if confirmed or reference else "submission_unknown"
    # Stamp the status on the application day: connect() backfills history from status_updated_at, and a backdated
    # application stamped "now" would get a second history row dated today (and look freshly applied).
    connection.execute(
        "UPDATE jobs SET status = ?, submission_evidence = ?, status_updated_at = ? WHERE id = ?",
        (next_status, reference, applied_day + created[10:], int(job_id)),
    )
    log_activity(
        connection,
        "Application recorded",
        source="dashboard",
        outcome="completed",
        result_count=1,
        detail=f"Job #{int(job_id)} · applied {applied_day}",
    )
    return True


def list_application_history(connection: sqlite3.Connection) -> list[sqlite3.Row]:
    return connection.execute(
        """SELECT h.*, j.company, j.title, j.location, j.url
           FROM application_history h JOIN jobs j ON j.id = h.job_id
           ORDER BY h.applied_on DESC, h.id DESC"""
    ).fetchall()


def list_status_events(connection: sqlite3.Connection) -> list[sqlite3.Row]:
    return connection.execute("SELECT job_id, status, changed_at FROM status_events ORDER BY changed_at, id").fetchall()


def list_job_deduplications(connection: sqlite3.Connection) -> list[sqlite3.Row]:
    return connection.execute(
        """SELECT d.duplicate_job_id, d.kept_job_id, d.marked_at, d.reason,
                  duplicate.company AS duplicate_company, duplicate.title AS duplicate_title,
                  kept.company AS kept_company, kept.title AS kept_title
           FROM job_deduplications d
           JOIN jobs duplicate ON duplicate.id = d.duplicate_job_id
           JOIN jobs kept ON kept.id = d.kept_job_id
           ORDER BY d.marked_at DESC"""
    ).fetchall()


def mark_job_duplicate(
    connection: sqlite3.Connection,
    duplicate_job_id: int,
    kept_job_id: int,
    *,
    reason: str = "same employer, title and location",
) -> None:
    duplicate_id = int(duplicate_job_id)
    kept_id = int(kept_job_id)
    if duplicate_id == kept_id:
        raise ValueError("A posting cannot be marked as a duplicate of itself.")
    existing = connection.execute(
        "SELECT COUNT(*) FROM jobs WHERE id IN (?, ?)", (duplicate_id, kept_id)
    ).fetchone()[0]
    if int(existing) != 2:
        raise ValueError("Both postings must still exist in the local inventory.")
    connection.execute(
        """INSERT INTO job_deduplications (duplicate_job_id, kept_job_id, marked_at, reason)
           VALUES (?, ?, ?, ?)
           ON CONFLICT(duplicate_job_id) DO UPDATE SET
             kept_job_id = excluded.kept_job_id, marked_at = excluded.marked_at, reason = excluded.reason""",
        (duplicate_id, kept_id, now_utc(), reason[:300]),
    )
    log_activity(
        connection,
        "Duplicate posting hidden",
        source="dashboard",
        outcome="completed",
        result_count=1,
        detail=f"Job #{duplicate_id} hidden as a duplicate of job #{kept_id}",
    )


def restore_job_duplicate(connection: sqlite3.Connection, job_id: int) -> bool:
    cursor = connection.execute("DELETE FROM job_deduplications WHERE duplicate_job_id = ?", (int(job_id),))
    if cursor.rowcount:
        log_activity(
            connection,
            "Duplicate posting restored",
            source="dashboard",
            outcome="completed",
            result_count=1,
            detail=f"Job #{int(job_id)} restored to the active inventory",
        )
    return bool(cursor.rowcount)


def set_integration_sync(
    connection: sqlite3.Connection,
    integration: str,
    job_id: int,
    state: str,
    *,
    external_id: str = "",
    detail: str = "",
) -> None:
    allowed_integrations = {"rxresume"}
    allowed_states = {"synced", "already_exists", "failed"}
    if integration not in allowed_integrations or state not in allowed_states:
        raise ValueError("Unsupported integration sync state.")
    connection.execute(
        """INSERT INTO integration_syncs (integration, job_id, external_id, state, detail, updated_at)
           VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT(integration, job_id) DO UPDATE SET
             external_id = excluded.external_id,
             state = excluded.state,
             detail = excluded.detail,
             updated_at = excluded.updated_at""",
        (integration, int(job_id), external_id[:500], state, detail[:2000], now_utc()),
    )


def list_integration_syncs(connection: sqlite3.Connection, integration: str | None = None) -> list[sqlite3.Row]:
    if integration:
        return connection.execute(
            "SELECT * FROM integration_syncs WHERE integration = ? ORDER BY updated_at DESC",
            (integration,),
        ).fetchall()
    return connection.execute(
        "SELECT * FROM integration_syncs ORDER BY updated_at DESC"
    ).fetchall()
