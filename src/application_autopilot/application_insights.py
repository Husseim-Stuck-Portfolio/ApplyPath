from __future__ import annotations

import json
import hashlib
import os
from application_autopilot.filesystem_security import restrict_file_descriptor
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import quote

from application_autopilot.db import connect, database_path, log_activity, now_utc, set_integration_sync, upsert_job
from application_autopilot.rxresume import RxResumeClient, RxResumeError


SNAPSHOT_SCHEMA_VERSION = 2
SNAPSHOT_MAX_AGE_SECONDS = 300
RETRY_AFTER_ERROR_SECONDS = 180
_APPLICATION_FIELDS = (
    "id",
    "company",
    "role",
    "location",
    "status",
    "closedReason",
    "sourceUrl",
    "appliedAt",
    "createdAt",
    "updatedAt",
)


def snapshot_path(data_dir: str | Path | None = None) -> Path:
    directory = Path(data_dir).expanduser() if data_dir else database_path().parent
    return directory / "rxresume_applications_snapshot.json"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(value: datetime | None = None) -> str:
    return (value or _now()).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_stamp(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def _clean_application(item: dict) -> dict[str, str]:
    """Keep only fields needed for counts, the applied-date rule, and job matching."""
    return {
        field: str(item.get(field) or "").strip()[:2000]
        for field in _APPLICATION_FIELDS
        if item.get(field) is not None
    }


def _private_write(path: Path, payload: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        path.parent.chmod(0o700)
    except OSError:
        pass
    descriptor, temporary = tempfile.mkstemp(prefix=".rxresume-applications-", dir=path.parent)
    try:
        restrict_file_descriptor(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        path.chmod(0o600)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _read_snapshot(path: Path) -> dict:
    try:
        if path.stat().st_size > 8_000_000:
            raise ValueError
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"applications": [], "fetched_at": "", "last_attempt_at": "", "key_scope": "", "error": ""}
    except (OSError, json.JSONDecodeError, ValueError):
        return {
            "applications": [],
            "fetched_at": "",
            "last_attempt_at": "",
            "key_scope": "",
            "error": "The local Reactive Resume snapshot could not be read. Refresh it from the Applications page.",
        }
    if not isinstance(value, dict) or value.get("schema_version") != SNAPSHOT_SCHEMA_VERSION:
        return {"applications": [], "fetched_at": "", "last_attempt_at": "", "key_scope": "", "error": ""}
    items = value.get("applications")
    return {
        "applications": [
            _clean_application(item)
            for item in items[:20_000]
            if isinstance(item, dict)
        ] if isinstance(items, list) else [],
        "fetched_at": str(value.get("fetched_at") or ""),
        "last_attempt_at": str(value.get("last_attempt_at") or ""),
        "key_scope": str(value.get("key_scope") or ""),
        "error": str(value.get("error") or ""),
    }


def get_rxresume_application_snapshot(
    data_dir: str | Path | None = None,
    *,
    force_refresh: bool = False,
) -> dict:
    """Return a private, minimal local cache, refreshing it from RxResume when due."""
    path = snapshot_path(data_dir)
    cached = _read_snapshot(path)
    now = _now()
    fetched_at = _parse_stamp(cached.get("fetched_at"))
    last_attempt = _parse_stamp(cached.get("last_attempt_at"))
    if not force_refresh and fetched_at and (now - fetched_at).total_seconds() < SNAPSHOT_MAX_AGE_SECONDS:
        return {**cached, "fresh": True}
    if not force_refresh and last_attempt and (now - last_attempt).total_seconds() < RETRY_AFTER_ERROR_SECONDS:
        return {**cached, "fresh": False}

    attempted_at = _stamp(now)
    try:
        client = RxResumeClient.for_application_history_from_environment()
        try:
            fetched_items = client.list_applications()
        except RxResumeError as read_error:
            tracking_key = os.environ.get("RXRESUME_WRITE_API_KEY", "").strip()
            auth_rejected = "HTTP 401" in str(read_error) or "HTTP 403" in str(read_error)
            if client.key_scope != "read-only API key" or not tracking_key or not auth_rejected:
                raise
            client = RxResumeClient(tracking_key, os.environ.get("RXRESUME_BASE_URL", "https://rxresu.me"))
            client.key_scope = "full-access tracker key used for GET requests only"
            fetched_items = client.list_applications()
        applications = [_clean_application(item) for item in fetched_items]
    except RxResumeError as exc:
        failed = {
            "schema_version": SNAPSHOT_SCHEMA_VERSION,
            "applications": cached.get("applications", []),
            "fetched_at": cached.get("fetched_at", ""),
            "last_attempt_at": attempted_at,
            "key_scope": cached.get("key_scope", ""),
            "error": str(exc),
        }
        _private_write(path, failed)
        return {key: failed[key] for key in ("applications", "fetched_at", "last_attempt_at", "key_scope", "error")} | {"fresh": False}

    refreshed = {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "applications": applications,
        "fetched_at": attempted_at,
        "last_attempt_at": attempted_at,
        "key_scope": client.key_scope,
        "error": "",
    }
    _private_write(path, refreshed)
    return {key: refreshed[key] for key in ("applications", "fetched_at", "last_attempt_at", "key_scope", "error")} | {"fresh": True}


def import_linked_applications(
    applications: list[dict],
    data_dir: str | Path | None = None,
    *,
    source_url_overrides: dict[str, str] | None = None,
    include_missing_urls: bool = False,
) -> dict[str, int]:
    """Import RxResume records locally; missing source URLs remain explicit and non-actionable."""
    from application_autopilot.db import canonicalize_url

    source_url_overrides = source_url_overrides or {}
    counts = {"created": 0, "created_without_url": 0, "matched": 0, "skipped_missing_url": 0, "already_imported": 0}
    status_counts: dict[str, int] = {}
    connection = connect(data_dir)
    try:
        with connection:
            for application in applications:
                if not isinstance(application, dict):
                    counts["skipped_missing_url"] += 1
                    continue
                application_id = str(application.get("id") or "").strip()
                source_key = application_id or f"missing-id-{hashlib.sha256(json.dumps(application, sort_keys=True).encode()).hexdigest()[:24]}"
                url = str(source_url_overrides.get(application_id) or application.get("sourceUrl") or "").strip()
                missing_url = not bool(url)
                if missing_url:
                    if not include_missing_urls or not application_id:
                        counts["skipped_missing_url"] += 1
                        continue
                    # A private internal key identifies this tracker-only record; it is never shown as a link.
                    canonical_url = f"rxresume-history://applications/{quote(application_id, safe='')}"
                else:
                    try:
                        canonical_url = canonicalize_url(url)
                    except ValueError:
                        counts["skipped_missing_url"] += 1
                        continue

                remote_status = str(application.get("status") or "unknown").strip().casefold().replace(" ", "_")
                closed_reason = str(application.get("closedReason") or "").strip().casefold().replace("_", "-")
                local_status = {
                    "saved": "rxresume_saved",
                    "applied": "submitted_verified",
                    "screening": "screening",
                    "interview": "interview",
                    "interviewing": "interview",
                    "offer": "offer",
                    "offered": "offer",
                    "closed": "rejected" if closed_reason == "not-selected" else "closed",
                    "rejected": "rejected",
                }.get(remote_status, "rxresume_saved")
                role = str(application.get("role") or "").strip() or "Role not listed"
                company = str(application.get("company") or "").strip() or "Company not listed"
                location = str(application.get("location") or "").strip()
                payload = {
                    "rxresume_application_id": application_id,
                    "rxresume_status": remote_status,
                    "applied_at": str(application.get("appliedAt") or ""),
                    "created_at": str(application.get("createdAt") or ""),
                    "updated_at": str(application.get("updatedAt") or ""),
                    "posting_url_was_supplied_during_import": bool(source_url_overrides.get(application_id)),
                    "posting_url_missing": missing_url,
                }
                source = "rxresume_import"
                existing_source = connection.execute(
                    "SELECT job_id FROM job_sources WHERE source = ? AND source_key = ?",
                    (source, source_key),
                ).fetchone()
                existing_job = connection.execute(
                    "SELECT id, status FROM jobs WHERE canonical_url = ?",
                    (canonical_url,),
                ).fetchone()
                if existing_source:
                    job_id = int(existing_source["job_id"])
                    connection.execute(
                        "UPDATE job_sources SET last_seen_at = ?, payload_json = ? WHERE source = ? AND source_key = ?",
                        (now_utc(), json.dumps(payload, ensure_ascii=False, sort_keys=True), source, source_key),
                    )
                    counts["already_imported"] += 1
                elif existing_job:
                    job_id = int(existing_job["id"])
                    connection.execute(
                        """INSERT INTO job_sources (job_id, source, source_key, first_seen_at, last_seen_at, payload_json)
                           VALUES (?, ?, ?, ?, ?, ?)
                           ON CONFLICT(source, source_key) DO UPDATE SET
                             job_id = excluded.job_id, last_seen_at = excluded.last_seen_at,
                             payload_json = excluded.payload_json""",
                        (job_id, source, source_key, now_utc(), now_utc(), json.dumps(payload, ensure_ascii=False, sort_keys=True)),
                    )
                    counts["matched"] += 1
                else:
                    if missing_url:
                        seen = now_utc()
                        content_hash = hashlib.sha256(f"{company}\n{role}\n{location}".encode("utf-8")).hexdigest()
                        cursor = connection.execute(
                            """INSERT INTO jobs (
                                   canonical_url, company, title, location, url, description_text,
                                   content_sha256, first_seen_at, last_seen_at, status, status_updated_at
                               ) VALUES (?, ?, ?, ?, '', '', ?, ?, ?, ?, ?)""",
                            (canonical_url, company, role, location, content_hash, seen, seen, local_status, seen),
                        )
                        job_id = int(cursor.lastrowid)
                        counts["created_without_url"] += 1
                    else:
                        job_id, _ = upsert_job(connection, {
                            "source": source,
                            "source_key": source_key,
                            "company": company,
                            "title": role,
                            "location": location,
                            "url": canonical_url,
                            "source_payload": payload,
                        })
                    counts["created"] += 1

                # Preserve an explicit local outcome the user already chose.
                current = connection.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()
                if current and current["status"] not in {"rejected", "not_interested"}:
                    applied_at = str(application.get("appliedAt") or "").strip()
                    applied_day = ""
                    try:
                        applied_day = date.fromisoformat(applied_at[:10]).isoformat() if applied_at else ""
                    except ValueError:
                        applied_day = ""
                    evidence = f"Imported from Reactive Resume application {application_id}" if remote_status == "applied" else ""
                    if applied_day and remote_status not in {"saved", "draft", "new", "wishlist", "interested"}:
                        connection.execute(
                            """INSERT OR IGNORE INTO application_history
                               (job_id, applied_on, evidence_reference, notes, created_at)
                               VALUES (?, ?, ?, ?, ?)""",
                            (job_id, applied_day, evidence or f"Reactive Resume stage: {remote_status}", "Imported from the Reactive Resume Applications list", now_utc()),
                        )
                    connection.execute(
                        "UPDATE jobs SET status = ?, submission_evidence = ?, status_updated_at = ? WHERE id = ?",
                        (local_status, evidence, now_utc(), job_id),
                    )
                set_integration_sync(
                    connection,
                    "rxresume",
                    job_id,
                    "already_exists",
                    external_id=application_id,
                    detail=f"Imported from Reactive Resume · {remote_status}",
                )
                status_counts[remote_status] = status_counts.get(remote_status, 0) + 1

            imported = counts["created"] + counts["matched"] + counts["already_imported"]
            if imported:
                log_activity(
                    connection,
                    "Reactive Resume jobs imported locally",
                    source="Reactive Resume",
                    outcome="completed",
                    result_count=imported,
                    detail=f"Created {counts['created']}; matched {counts['matched']}; already imported {counts['already_imported']}; missing URL {counts['skipped_missing_url']}",
                )
        counts.update({f"stage_{status}": count for status, count in status_counts.items()})
        return counts
    finally:
        connection.close()


def attach_posting_url(application_id: str, posting_url: str, data_dir: str | Path | None = None) -> int:
    """Attach a real employer posting URL to a local imported RxResume history record."""
    from application_autopilot.db import canonicalize_url

    app_id = str(application_id or "").strip()
    if not app_id:
        raise ValueError("This Reactive Resume record has no stable ID, so a posting link cannot be attached safely.")
    canonical_url = canonicalize_url(posting_url)
    connection = connect(data_dir)
    try:
        with connection:
            source = connection.execute(
                "SELECT job_id, payload_json FROM job_sources WHERE source = 'rxresume_import' AND source_key = ?",
                (app_id,),
            ).fetchone()
            if source is None:
                raise ValueError("Import this Reactive Resume record into the local pipeline before attaching its posting URL.")
            job_id = int(source["job_id"])
            duplicate = connection.execute(
                "SELECT id FROM jobs WHERE canonical_url = ? AND id <> ?",
                (canonical_url, job_id),
            ).fetchone()
            if duplicate:
                raise ValueError(f"That posting URL already belongs to local job #{int(duplicate['id'])}. The tracker history record was left unchanged.")
            existing_job = connection.execute("SELECT url FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if existing_job is None:
                raise ValueError("The imported local pipeline record no longer exists.")
            if existing_job["url"] and str(existing_job["url"]) != canonical_url:
                raise ValueError("This local tracker record already has a different posting URL. Review it in the pipeline first.")
            connection.execute(
                "UPDATE jobs SET canonical_url = ?, url = ?, status_updated_at = ? WHERE id = ?",
                (canonical_url, canonical_url, now_utc(), job_id),
            )
            try:
                payload = json.loads(source["payload_json"] or "{}")
            except json.JSONDecodeError:
                payload = {}
            payload["posting_url_missing"] = False
            payload["posting_url_added_locally_at"] = now_utc()
            payload["posting_url_added_locally"] = canonical_url
            connection.execute(
                "UPDATE job_sources SET payload_json = ?, last_seen_at = ? WHERE source = 'rxresume_import' AND source_key = ?",
                (json.dumps(payload, ensure_ascii=False, sort_keys=True), now_utc(), app_id),
            )
            log_activity(
                connection,
                "Original job posting URL attached to imported RxResume history",
                source="dashboard",
                outcome="completed",
                result_count=1,
                detail=f"RxResume record {app_id}; local job #{job_id}",
            )
        return job_id
    finally:
        connection.close()


def imported_application_ids(data_dir: str | Path | None = None) -> set[str]:
    connection = connect(data_dir)
    try:
        rows = connection.execute(
            "SELECT source_key FROM job_sources WHERE source = 'rxresume_import'"
        ).fetchall()
        return {str(row[0]) for row in rows}
    finally:
        connection.close()


def recent_rxresume_imports(days: int = 7, data_dir: str | Path | None = None) -> dict[int, str]:
    """Jobs first brought in from Reactive Resume in the last `days` days: {job_id: first import time (UTC, ISO)}."""
    from datetime import timedelta

    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds").replace("+00:00", "Z")
    connection = connect(data_dir)
    try:
        rows = connection.execute(
            """SELECT job_id, MIN(first_seen_at) FROM job_sources
               WHERE source = 'rxresume_import' GROUP BY job_id HAVING MIN(first_seen_at) >= ?""",
            (cutoff,),
        ).fetchall()
        return {int(row[0]): str(row[1]) for row in rows}
    finally:
        connection.close()


def import_label(imported_at: str) -> str:
    """'Imported from Reactive Resume · 4 Dec, 14:20' in local time."""
    try:
        moment = datetime.fromisoformat(str(imported_at).replace("Z", "+00:00")).astimezone()
    except ValueError:
        return "Imported from Reactive Resume"
    return f"Imported from Reactive Resume · {moment.day} {moment.strftime('%b, %H:%M')}"


def imported_posting_urls(data_dir: str | Path | None = None) -> dict[str, str]:
    connection = connect(data_dir)
    try:
        rows = connection.execute(
            """SELECT source.source_key, job.url
               FROM job_sources AS source JOIN jobs AS job ON job.id = source.job_id
               WHERE source.source = 'rxresume_import'"""
        ).fetchall()
        return {str(row[0]): str(row[1]) for row in rows}
    finally:
        connection.close()
