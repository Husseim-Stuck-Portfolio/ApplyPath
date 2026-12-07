"""Record a finished application everywhere: local history and the Reactive Resume tracker.

Used after a verified employer confirmation and by the dashboard's "Mark as applied"
button. The tailored CV and motivation letter are attached to the tracker entry when
its slots are empty (existing files are never replaced), and a dated note documents
the documents, angle, language, reference and your own notes.
"""

from __future__ import annotations

import os
from datetime import date, datetime, timezone
from pathlib import Path

from application_autopilot.db import connect, database_path, early_reapply_allowed, get_job, list_integration_syncs, log_activity, record_application, set_integration_sync


def application_note(job: dict, *, resume_pdf: Path | None, letter_pdf: Path | None, reference: str = "", notes: str = "",
                     applied_on: str = "", angle: str = "", language: str = "") -> str:
    lines = [
        f"Applied {applied_on or date.today().isoformat()} · recorded by ApplyPath",
        f"Role: {job.get('title') or ''} · {job.get('company') or ''}",
        f"Posting: {job.get('url') or 'not saved'}",
        f"CV: {resume_pdf.name if resume_pdf else 'none'}",
        f"Motivation letter: {letter_pdf.name if letter_pdf else 'none'}",
    ]
    if angle:
        lines.append(f"Angle: {angle}")
    if language:
        lines.append(f"Language: {language}")
    if reference:
        lines.append(f"Confirmation: {reference}")
    if notes.strip():
        lines.append(f"Notes: {notes.strip()}")
    posting = posting_text(job)
    if posting:
        details = " · ".join(str(job.get(key) or "").strip() for key in ("location", "workplace_type", "employment_type") if str(job.get(key) or "").strip())
        published = str(job.get("published_at") or "").strip()[:10]
        lines += ["", "— Job posting as scraped (kept for your records) —"]
        if details:
            lines.append(details)
        if published:
            lines.append(f"Published: {published}")
        if len(posting) > POSTING_NOTE_LIMIT:
            posting = posting[:POSTING_NOTE_LIMIT].rsplit("\n", 1)[0] + "\n… (shortened; the full text is in the local database)"
        lines.append(posting)
    return "\n".join(lines)


POSTING_NOTE_LIMIT = 14_000


def posting_text(job: dict) -> str:
    """The scraped job description as readable plain text (from the text column, or the HTML one)."""
    import html as _html
    import re as _re

    text = str(job.get("description_text") or "").strip()
    if not text:
        raw = str(job.get("description_html") or "")
        raw = _re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", raw)
        raw = _re.sub(r"(?i)<br\s*/?>|</(p|div|li|h[1-6]|tr)>", "\n", raw)
        raw = _re.sub(r"(?i)<li\b[^>]*>", "• ", raw)
        text = _html.unescape(_re.sub(r"<[^>]+>", " ", raw))
    lines = [" ".join(line.split()) for line in text.splitlines()]
    cleaned: list[str] = []
    for line in lines:
        if line or (cleaned and cleaned[-1]):
            cleaned.append(line)
    return "\n".join(cleaned).strip()


def sync_tracker_record(job: dict, *, resume_pdf: Path | None, letter_pdf: Path | None, note: str, data_dir: Path,
                        answers_sent: bool = False, move_to_applied: bool = True) -> dict:
    """Make sure the Reactive Resume entry exists, carries the PDFs and the note, and is Applied."""
    from application_autopilot.rxresume_applications import RxResumeApplicationError, RxResumeApplicationsClient

    result: dict = {"steps": [], "warnings": [], "application_id": ""}
    if not os.environ.get("RXRESUME_WRITE_API_KEY", "").strip():
        result["warnings"].append("No Reactive Resume tracker key (`Autopilot job tracking`) is set, so only the local record was updated.")
        return result
    client = RxResumeApplicationsClient.from_environment()
    connection = connect(data_dir)
    try:
        linked = next((row for row in list_integration_syncs(connection, "rxresume") if int(row["job_id"]) == int(job["id"])), None)
    finally:
        connection.close()
    application_id = str(linked["external_id"] or "") if linked else ""
    if not application_id:
        existing = client.find_application_for_job(job)
        application_id = str(existing.get("id") or "") if existing else ""
    if not application_id:
        application_id = client.create_saved_application(job, resume_pdf=resume_pdf, cover_letter_pdf=letter_pdf)
        result["steps"].append("created the tracker entry with the CV and letter attached")
    result["application_id"] = application_id
    try:
        filled = client.attach_missing_documents(application_id, resume_pdf, letter_pdf)
        if filled:
            result["steps"].append("attached " + " and ".join(filled))
        details = client.get_application(application_id)
        if resume_pdf and not details.get("resumeFileUrl"):
            result["warnings"].append("The CV could not be attached in Reactive Resume; attach it there by hand.")
        if letter_pdf and not details.get("coverLetterUrl"):
            result["warnings"].append("The motivation letter could not be attached in Reactive Resume; attach it there by hand.")
        if not resume_pdf:
            result["warnings"].append("No reviewed CV PDF was saved for this role, so none was attached.")
    except RxResumeApplicationError as exc:
        result["warnings"].append(f"Attachments: {exc}")
    if move_to_applied:
        try:
            state = client.mark_application_submitted(application_id, answers_sent=answers_sent)
            result["steps"].append("moved to Applied" if state != "already_applied" else "was already Applied")
        except RxResumeApplicationError as exc:
            result["warnings"].append(f"Stage: {exc}")
    try:
        if client.append_notes(application_id, note):
            result["steps"].append("added the application note")
        else:
            result["warnings"].append("Reactive Resume did not keep the note; it is stored in the local history instead.")
    except RxResumeApplicationError as exc:
        result["warnings"].append(f"Notes: {exc}")
    connection = connect(data_dir)
    try:
        with connection:
            set_integration_sync(connection, "rxresume", int(job["id"]), "synced" if not result["warnings"] else "needs_attention",
                                 external_id=application_id, detail="; ".join(result["warnings"])[:500])
    finally:
        connection.close()
    return result


def mark_applied(job_id: int, *, reference: str = "", notes: str = "", applied_on: str = "", data_dir=None,
                 answers_sent: bool = False, angle: str = "", language: str = "") -> dict:
    """The dashboard's "Mark as applied": local history, then the tracker with documents and notes."""
    from application_autopilot.draft_queue import ensure_named_documents, prepared_documents

    directory = database_path(data_dir).parent
    connection = connect(directory)
    try:
        row, _ = get_job(connection, int(job_id))
        if row is None:
            raise ValueError(f"Job {job_id} was not found.")
        job = dict(row)
        if job["status"] == "rejected":
            raise ValueError("This role was marked rejected; it cannot be recorded as a new application.")
        reference = reference.strip() or "Marked as applied in the dashboard"
        latest = connection.execute(
            "SELECT * FROM application_history WHERE job_id = ? ORDER BY applied_on DESC, id DESC LIMIT 1", (int(job_id),)
        ).fetchone()
        restored_from = ""
        with connection:
            if job["status"] == "submission_unknown" and latest and not str(latest["evidence_reference"] or "").strip():
                connection.execute("UPDATE application_history SET evidence_reference = ?, notes = ? WHERE id = ?",
                                   (reference[:500], (notes or "Confirmed by you.")[:1000], int(latest["id"])))
                connection.execute("UPDATE jobs SET status = 'submitted_verified', submission_evidence = ?, status_updated_at = ? WHERE id = ?",
                                   (reference[:500], _history_stamp(latest), int(job_id)))
            elif job["status"] not in APPLIED_STATUSES:
                recent = (latest is not None and _within_six_months(str(latest["applied_on"]), applied_on)
                          and not early_reapply_allowed(connection, int(job_id)))  # you confirmed a new application
                if recent:
                    # This role already has an application on record (it was moved back to an earlier stage afterwards):
                    # "Mark as applied" restores it instead of failing the six-month rule or silently doing nothing.
                    restored_from = str(latest["applied_on"])[:10]
                    evidence = str(latest["evidence_reference"] or "").strip()
                    if not evidence:  # the earlier attempt was unconfirmed: your "Mark as applied" confirms it
                        evidence = reference[:500]
                        connection.execute("UPDATE application_history SET evidence_reference = ? WHERE id = ?", (evidence, int(latest["id"])))
                    # status_updated_at/evidence mirror the recorded application, so db.connect()'s backfill sees the same row
                    connection.execute("UPDATE jobs SET status = 'submitted_verified', submission_evidence = ?, status_updated_at = ? WHERE id = ?",
                                       (evidence, _history_stamp(latest), int(job_id)))
                    log_activity(connection, "Application status restored", source="dashboard", outcome="completed", result_count=1,
                                 detail=f"Job #{int(job_id)} · application of {restored_from} already recorded")
                else:
                    record_application(connection, int(job_id), applied_on or None, evidence_reference=reference[:500], notes=(notes or "Marked as applied by you.")[:1000])
            status = connection.execute("SELECT status FROM jobs WHERE id = ?", (int(job_id),)).fetchone()["status"]
            if status not in APPLIED_STATUSES:
                raise ValueError("The application could not be recorded locally (the role is still in an earlier stage). Nothing was sent to Reactive Resume.")
            log_activity(connection, "Marked as applied", source="dashboard", outcome="completed", result_count=1, detail=f"Job #{int(job_id)}")
    finally:
        connection.close()
    ensure_named_documents(job, directory)
    documents = prepared_documents(int(job_id), directory)
    note = application_note(job, resume_pdf=documents["resume"], letter_pdf=documents["letter"], reference=reference, notes=notes,
                            applied_on=applied_on, angle=angle, language=language)
    result = sync_tracker_record(job, resume_pdf=documents["resume"], letter_pdf=documents["letter"], note=note, data_dir=directory, answers_sent=answers_sent)
    result["steps"].insert(0, f"restored it to Applied (your application of {restored_from} was already recorded)" if restored_from
                           else "recorded the application locally")
    return result


APPLIED_STATUSES = {"submitted_verified", "submission_unknown", "screening", "interview", "offer"}


def _history_stamp(row) -> str:
    """A status timestamp on the day of the recorded application (db.connect() backfills history from status_updated_at)."""
    created = str(row["created_at"] or "")
    clock = created[10:] if len(created) > 10 and created[10] == "T" else "T12:00:00Z"
    return str(row["applied_on"])[:10] + clock


def _within_six_months(recorded: str, applied_on: str = "") -> bool:
    """True when ``applied_on`` (default today) is less than six months after the recorded application."""
    from application_autopilot.deduplication import add_months

    try:
        earlier = date.fromisoformat(str(recorded)[:10])
        later = date.fromisoformat((applied_on or date.today().isoformat())[:10])
    except ValueError:
        return False
    return earlier <= later < add_months(earlier, 6) or later < earlier


def reset_uncertain(job_id: int, *, data_dir=None) -> None:
    """'It did not go through': undo an unconfirmed submission so the role is back in Apply now.

    Only for roles in 'Applied · check confirmation' whose latest history row has no
    confirmation. Removes that row (so spacing/round checks do not count it) and puts the
    role back to ready-for-review. Reactive Resume was left at Saved, so nothing changes there.
    """
    directory = database_path(data_dir).parent
    connection = connect(directory)
    try:
        row, _ = get_job(connection, int(job_id))
        if row is None:
            raise ValueError(f"Job {job_id} was not found.")
        if row["status"] != "submission_unknown":
            raise ValueError("Only an unconfirmed submission can be put back in Apply now.")
        latest = connection.execute(
            "SELECT * FROM application_history WHERE job_id = ? ORDER BY applied_on DESC, id DESC LIMIT 1", (int(job_id),)
        ).fetchone()
        with connection:
            if latest is not None and not str(latest["evidence_reference"] or "").strip():
                connection.execute("DELETE FROM application_history WHERE id = ?", (int(latest["id"]),))
            connection.execute("UPDATE jobs SET status = 'ready_for_review', submission_evidence = '', status_updated_at = ? WHERE id = ?",
                               (datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"), int(job_id)))
            log_activity(connection, "Unconfirmed submission reset", source="dashboard", outcome="completed", result_count=1,
                         detail=f"Job #{int(job_id)} · you said it did not go through")
    finally:
        connection.close()
    try:
        from application_autopilot.apply_session import set_progress

        set_progress(int(job_id), "queued", "Back in Apply now: you said the last attempt did not go through.", directory)
    except Exception:
        pass


def add_posting_note(job_id: int, *, data_dir=None) -> str:
    """Backfill: add the scraped posting to the Reactive Resume notes of a role that is already synced."""
    from application_autopilot.rxresume_applications import RxResumeApplicationsClient

    directory = database_path(data_dir).parent
    connection = connect(directory)
    try:
        row, _ = get_job(connection, int(job_id))
        linked = next((item for item in list_integration_syncs(connection, "rxresume") if int(item["job_id"]) == int(job_id)), None)
    finally:
        connection.close()
    if row is None:
        raise ValueError(f"Job {job_id} was not found.")
    job = dict(row)
    application_id = str(linked["external_id"] or "") if linked else ""
    if not application_id:
        raise ValueError("This role has no Reactive Resume entry yet. Use Mark as applied first.")
    posting = posting_text(job)
    if not posting:
        raise ValueError("No job description was scraped for this role.")
    if not os.environ.get("RXRESUME_WRITE_API_KEY", "").strip():
        raise ValueError("No Reactive Resume tracker key (`Autopilot job tracking`) is set.")
    note = application_note({**job}, resume_pdf=None, letter_pdf=None)
    note = note[note.index("— Job posting as scraped"):]
    kept = RxResumeApplicationsClient.from_environment().append_notes(application_id, note)
    return "added" if kept else "not_kept"
