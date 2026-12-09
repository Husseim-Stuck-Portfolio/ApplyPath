"""Job list helpers shared by the dashboard pages: loading jobs, their visual status, duplicates, rejections and re-applying."""

from __future__ import annotations

from datetime import date

import streamlit as st

from application_autopilot import web_pages
from application_autopilot.db import (
    allow_early_reapply,
    canonicalize_url,
    connect,
    early_reapply_ids,
    list_application_history,
    list_integration_syncs,
    list_job_deduplications,
    list_jobs,
    log_activity,
    set_integration_sync,
    update_status,
    upsert_job,
)
from application_autopilot.deduplication import add_months, role_group_key, same_role
from application_autopilot.rxresume_applications import RxResumeApplicationError, RxResumeApplicationsClient
from application_autopilot.sources import SourceError, arbeitnow_job_record, hiringcafe_job_record
from application_autopilot.web_common import _stable_widget_key, _timestamp_date


def _load_jobs() -> list[dict]:
    connection = connect()
    try:
        jobs = [dict(row) for row in list_jobs(connection, limit=500)]
        sync_rows = list_integration_syncs(connection)
        application_rows = [dict(row) for row in list_application_history(connection)]
        early_reapply = early_reapply_ids(connection)
        duplicate_rows = [dict(row) for row in list_job_deduplications(connection)]
        integrations: dict[int, dict[str, dict]] = {}
        duplicate_map = {int(row["duplicate_job_id"]): row for row in duplicate_rows}
        for row in sync_rows:
            integrations.setdefault(int(row["job_id"]), {})[row["integration"]] = {
                "state": row["state"],
                "external_id": row["external_id"],
                "updated_at": row["updated_at"],
                "detail": row["detail"],
            }
        for job in jobs:
            job["integrations"] = integrations.get(int(job["id"]), {})
            duplicate = duplicate_map.get(int(job["id"]))
            job["duplicate_of_job_id"] = int(duplicate["kept_job_id"]) if duplicate else None
            job["duplicate_target_title"] = str(duplicate["kept_title"]) if duplicate else ""
            job["application_history"] = [application for application in application_rows if same_role(job, application)]
            latest = max(job["application_history"], key=lambda item: (str(item.get("applied_on") or ""), int(item.get("id") or 0)), default=None)
            if latest:
                applied_on = date.fromisoformat(str(latest["applied_on"])[:10])
                reapply_after = add_months(applied_on, 6)
                job["latest_applied_on"] = applied_on.isoformat()
                job["reapply_after"] = reapply_after.isoformat()
                job["reapplication_open"] = date.today() >= reapply_after or int(job["id"]) in early_reapply
                job["early_reapply_confirmed"] = date.today() < reapply_after and int(job["id"]) in early_reapply
            else:
                job["latest_applied_on"] = ""
                job["reapply_after"] = ""
                job["reapplication_open"] = False

        _annotate_potential_duplicates(jobs)
        return jobs
    finally:
        connection.close()


def _listing_day(job: dict) -> date | None:
    for field in ("published_at", "first_seen_at"):
        value = str(job.get(field) or "")
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            continue
    return None


def _duplicate_keep_rank(job: dict) -> tuple:
    status_rank = {
        "submitted_verified": 7,
        "submission_unknown": 6,
        "preparing": 5,
        "ready_for_review": 5,
        "shortlisted": 4,
        "reviewing": 3,
        "discovered": 2,
        "closed": 1,
    }
    return (
        status_rank.get(str(job.get("status") or ""), 0),
        len(str(job.get("description_text") or "")),
        str(job.get("published_at") or ""),
        str(job.get("first_seen_at") or ""),
        -int(job.get("id") or 0),
    )


def _annotate_potential_duplicates(jobs: list[dict]) -> None:
    groups: dict[tuple[str, str], list[dict]] = {}
    for job in jobs:
        job["potential_duplicate_of"] = None
        if not job.get("duplicate_of_job_id"):
            groups.setdefault(role_group_key(job), []).append(job)

    for group in groups.values():
        if len(group) < 2:
            continue
        for job in group:
            matches = [other for other in group if int(other["id"]) != int(job["id"]) and same_role(job, other)]
            if not matches:
                continue
            latest_application = max(
                job.get("application_history", []),
                key=lambda item: (str(item.get("applied_on") or ""), int(item.get("id") or 0)),
                default=None,
            )
            if latest_application:
                reapply_after = add_months(date.fromisoformat(str(latest_application["applied_on"])[:10]), 6)
                current_day = _listing_day(job)
                keep_matches = []
                for other in matches:
                    other_day = _listing_day(other)
                    same_posting_window = (
                        current_day is not None and other_day is not None
                        and abs((current_day - other_day).days) <= 45
                    )
                    same_reapplication_cycle = (
                        current_day is not None and other_day is not None
                        and ((current_day < reapply_after and other_day < reapply_after)
                             or (current_day >= reapply_after and other_day >= reapply_after))
                    )
                    if same_posting_window and same_reapplication_cycle:
                        keep_matches.append(other)
                matches = keep_matches
            if matches:
                keeper = max([job, *matches], key=_duplicate_keep_rank)
                if int(keeper["id"]) != int(job["id"]):
                    job["potential_duplicate_of"] = {
                        "job_id": int(keeper["id"]),
                        "title": str(keeper.get("title") or "Untitled role"),
                        "company": str(keeper.get("company") or "Company not listed"),
                    }


def _rejection_source_record(candidate: dict) -> dict:
    source = str(candidate.get("source") or "manual")
    if source == "arbeitnow":
        return arbeitnow_job_record(candidate)
    if source == "hiringcafe":
        return hiringcafe_job_record(candidate)
    record = dict(_preview_job(candidate))
    record["source"] = source
    record["source_key"] = str(candidate.get("source_key") or candidate.get("url") or "").strip()
    record["company"] = str(record.get("company") or record.get("company_name") or "").strip()
    record["title"] = str(record.get("title") or "").strip()
    record["url"] = str(record.get("url") or "").strip()
    if not record["source_key"] and record["url"]:
        record["source_key"] = canonicalize_url(record["url"])
    if not record["source"] or not record["source_key"] or not record["company"] or not record["title"] or not record["url"]:
        raise ValueError("This posting needs a company, role, and original posting URL before it can be stored as rejected.")
    record["source_payload"] = dict(record.get("source_payload") or {})
    return record


def _mark_jobs_rejected(jobs: list[dict]) -> dict[str, object]:
    """Keep rejection local and sync the matching tracker entry when configured."""
    saved: list[tuple[int, dict]] = []
    connection = connect()
    try:
        with connection:
            for candidate in jobs:
                job_id = int(candidate.get("id") or 0)
                if not job_id:
                    record = _rejection_source_record(candidate)
                    job_id, _ = upsert_job(connection, record)
                    extra_sources = candidate.get("autopilot_sources")
                    for extra in extra_sources[1:] if isinstance(extra_sources, list) else []:
                        if not isinstance(extra, dict) or not extra.get("source") or not extra.get("source_key"):
                            continue
                        upsert_job(connection, {
                            **record,
                            "source": str(extra["source"]),
                            "source_key": str(extra["source_key"]),
                            "source_payload": extra.get("source_payload") if isinstance(extra.get("source_payload"), dict) else {},
                        })
                updated = update_status(connection, job_id, "rejected")
                if updated:
                    log_activity(
                        connection,
                        "Position marked rejected",
                        source="dashboard",
                        outcome="completed",
                        result_count=1,
                        detail=f"Job #{job_id} · excluded from future discovery and application preparation",
                    )
                    saved.append((job_id, candidate))
    finally:
        connection.close()

    stored_jobs = {int(job["id"]): job for job in _load_jobs()}
    results: list[dict] = []
    for job_id, original_candidate in saved:
        candidate = stored_jobs.get(job_id, original_candidate)
        remote_id = str(((candidate.get("integrations") or {}).get("rxresume") or {}).get("external_id") or "").strip()
        try:
            client = RxResumeApplicationsClient.from_environment()
            remote_id, remote_state = client.reject_job(candidate, application_id=remote_id)
            detail = "Rejected in Reactive Resume as Closed · Not selected" if remote_state != "already_rejected" else "Already rejected in Reactive Resume · Closed · Not selected"
            state = "synced"
            error = ""
        except (RxResumeApplicationError, SourceError, ValueError) as exc:
            state = "failed"
            detail = str(exc)
            error = detail
        connection = connect()
        try:
            with connection:
                set_integration_sync(
                    connection,
                    "rxresume",
                    job_id,
                    state,
                    external_id=remote_id,
                    detail=detail,
                )
                if error:
                    log_activity(
                        connection,
                        "Reactive Resume rejection sync",
                        source="Reactive Resume API",
                        outcome="failed",
                        result_count=0,
                        detail=f"Job #{job_id} · {error}",
                    )
                else:
                    log_activity(
                        connection,
                        "Position rejected in Reactive Resume",
                        source="Reactive Resume API",
                        outcome="completed",
                        result_count=1,
                        detail=f"Job #{job_id} · {detail}",
                    )
        finally:
            connection.close()
        results.append({"job_id": job_id, "state": state, "detail": detail})
    return {
        "local_rejected": len(saved),
        "rxresume_synced": sum(item["state"] == "synced" for item in results),
        "rxresume_failed": sum(item["state"] == "failed" for item in results),
        "results": results,
    }


def _preview_job(job: dict) -> dict:
    source = str(job.get("source") or "")
    if source == "arbeitnow":
        return {
            "title": job.get("title", ""),
            "company": job.get("company_name", ""),
            "location": job.get("location", ""),
            "workplace_type": "Remote" if job.get("remote") else "",
            "employment_type": job.get("job_types", ""),
            "url": job.get("url", ""),
            "description_text": job.get("description", ""),
            "matched_search_terms": job.get("matched_search_terms", []),
        }
    if source == "hiringcafe":
        return {
            "title": job.get("title", ""),
            "company": job.get("company", ""),
            "location": job.get("location", ""),
            "workplace_type": job.get("workplaceType", ""),
            "employment_type": ", ".join(job.get("employmentTypes", [])) if isinstance(job.get("employmentTypes"), list) else "",
            "url": job.get("applyUrl") or job.get("url") or "",
            "description_text": job.get("description_text") or job.get("description") or "",
            "matched_search_terms": job.get("matched_search_terms", []),
        }
    return job


def _early_reapply_prompt(job: dict, namespace: str) -> None:
    """Applied less than six months ago: say so, and let you apply again anyway after you confirm."""
    latest_applied = str(job.get("latest_applied_on") or "")
    if not latest_applied:
        return
    if job.get("early_reapply_confirmed"):
        st.info(f"You confirmed applying again although you applied on {latest_applied}. Go ahead; record the new application when you have sent it.")
        return
    if job.get("reapplication_open"):
        return
    st.warning(f"You applied to this role on {latest_applied}. The usual waiting time for the same employer, title and location ends on "
               f"{job.get('reapply_after')}. Do you really want to apply again?")
    confirm_early = st.checkbox(f"Yes, I really want to apply again now, although I applied on {latest_applied}",
                                key=_stable_widget_key(f"{namespace}_early_reapply_ok", str(job["id"])))
    if st.button("Allow applying again", key=_stable_widget_key(f"{namespace}_early_reapply", str(job["id"])),
                 disabled=not confirm_early, type="primary",
                 help="Unlocks this role for one more application: Mark as applied, the Application desk and the Terminal run accept it."):
        connection = connect()
        try:
            with connection:
                allow_early_reapply(connection, int(job["id"]))
        finally:
            connection.close()
        st.toast("You can apply to this role again.")
        st.rerun()


def _job_visual_status(job: dict) -> dict | None:
    """Choose one accessible card tint. A star comes first (light orange), then recent application age, then duplication."""
    base = _job_visual_status_base(job)
    try:
        starred = bool(job.get("id")) and int(job["id"]) in web_pages._role_marks.starred_ids()
    except Exception:  # a damaged private file must never break the cards
        starred = False
    if starred:
        return {"tone": "orange", "symbol": "⭐", "label": "Starred" + (f" · {base['label']}" if base else "")}
    return base


def _job_visual_status_base(job: dict) -> dict | None:
    application_match = job.get("application_match") if isinstance(job.get("application_match"), dict) else {}
    history = job.get("application_history") if isinstance(job.get("application_history"), list) else []
    applied_dates = [
        parsed
        for item in history if isinstance(item, dict)
        if (parsed := _timestamp_date(item.get("applied_on") or item.get("appliedAt"))) is not None
    ]
    for field in ("latest_applied_on",):
        parsed = _timestamp_date(job.get(field))
        if parsed:
            applied_dates.append(parsed)
    if application_match.get("kind") == "applied":
        parsed = _timestamp_date(application_match.get("application_date") or application_match.get("appliedAt"))
        if parsed:
            applied_dates.append(parsed)

    today = date.today()
    latest_applied = max(applied_dates, default=None)
    if latest_applied and latest_applied <= today:
        if today < add_months(latest_applied, 2):
            return {"tone": "green", "symbol": "🟩", "label": f"Applied within 2 months · {latest_applied.isoformat()}"}
        if today < add_months(latest_applied, 6):
            return {"tone": "red", "symbol": "🟥", "label": f"Applied 2 to <6 months ago · {latest_applied.isoformat()}"}

    duplicate = bool(job.get("duplicate_of_job_id") or job.get("potential_duplicate_of")) or application_match.get("kind") == "possible_duplicate"
    if duplicate:
        return {"tone": "yellow", "symbol": "🟨", "label": "Possible duplicate · review before selecting"}

    current_status = str(job.get("status") or "").casefold()
    tracker_status = str(application_match.get("status") or "").casefold()
    terminal_or_applied_stages = {"applied", "interview", "offer", "rejected", "not_interested", "closed", "withdrawn", "hired"}
    if current_status in terminal_or_applied_stages or tracker_status in terminal_or_applied_stages:
        return None

    active_pipeline_stages = {"discovered", "reviewing", "shortlisted", "preparing", "ready_for_review", "rxresume_saved", "saved"}
    tracked_without_application = application_match.get("kind") == "tracked"
    if tracked_without_application or current_status in active_pipeline_stages:
        return {"tone": "blue", "symbol": "🟦", "label": "In pipeline · not applied"}
    return None
