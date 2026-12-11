from __future__ import annotations

import hashlib
import json
import os
from application_autopilot.filesystem_security import restrict_file_descriptor
import re
import sqlite3
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path

from application_autopilot.archive import archive_export
from application_autopilot.application_profile import (
    ApplicationProfileError,
    load_application_profile,
    profile_path,
)
from application_autopilot.application_answers import (
    load_answer_catalog,
    matching_answer,
    save_pending_question,
)
from application_autopilot.application_preparation import latest_unanswered_questions_file, load_unanswered_questions
from application_autopilot.language_detection import detect_job_language
from application_autopilot.browser_apply import ApplicationBrowserSession, BrowserApplyError, FIELD_LABELS
from application_autopilot.db import (
    allow_early_reapply,
    connect,
    database_path,
    early_reapply_allowed,
    get_job,
    list_application_history,
    log_activity,
    mark_documents_approved,
    record_application,
    set_integration_sync,
    update_status,
)
from application_autopilot.deduplication import add_months, same_role
from application_autopilot.interaction import ApplicationSkipped, ask_choice
from application_autopilot.rxresume import list_applications_with_fallback, RxResumeClient
from application_autopilot.rxresume_applications import (
    MAX_APPLICATION_PDF_BYTES,
    RxResumeApplicationError,
    RxResumeApplicationsClient,
)


def _secure_dir(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        path.chmod(0o700)
    except OSError:
        pass


def _write_private_json(path: Path, payload: dict) -> None:
    _secure_dir(path.parent)
    descriptor, temp_name = tempfile.mkstemp(prefix=".application-run-", dir=path.parent)
    try:
        restrict_file_descriptor(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
        path.chmod(0o600)
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass


def _private_document_record(path: Path, role: str, document_id: str) -> dict:
    content = path.read_bytes()
    if not content.startswith(b"%PDF-"):
        raise ValueError(f"The selected {role} export is not a valid PDF.")
    if len(content) > MAX_APPLICATION_PDF_BYTES:
        raise ValueError(f"The {role} PDF is larger than Reactive Resume's 10 MB application attachment limit.")
    return {
        "role": role,
        "rxresume_document_id": document_id,
        "file_name": path.name,
        "local_path": str(path),
        "bytes": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
    }


def _job_and_history(job_id: int, data_dir: Path) -> tuple[dict, list[dict]]:
    connection = connect(data_dir)
    try:
        job, source_rows = get_job(connection, job_id)
        if job is None:
            raise ValueError(f"Job {job_id} is not in the local inventory. Run `jobs list` to choose a saved role.")
        job_data = dict(job)
        job_data["sources"] = [dict(row) for row in source_rows]
        history = [dict(row) for row in list_application_history(connection)]
    finally:
        connection.close()
    return job_data, history


def _recent_application_day(job: dict, history: list[dict]) -> date | None:
    """The latest application to this same position when it is less than six months old, else None."""
    days = [date.fromisoformat(str(item.get("applied_on") or "")[:10])
            for item in history if same_role(job, item) and str(item.get("applied_on") or "").strip()]
    recent = [day for day in days if date.today() < add_months(day, 6)]
    return max(recent) if recent else None


def _confirm_early_reapply(job: dict, history: list[dict], directory: Path) -> bool:
    """Within six months of the last application: ask whether you really want to apply again. True when allowed."""
    job_id = int(job["id"])
    earlier = _recent_application_day(job, history)
    if earlier is None:
        return False
    connection = connect(directory)
    try:
        if early_reapply_allowed(connection, job_id):
            return True
    finally:
        connection.close()
    print(f"\nYou applied to this position on {earlier.isoformat()}, less than six months ago "
          f"(the usual waiting time ends on {add_months(earlier, 6).isoformat()}).")
    try:
        confirmed = _confirm_phrase(f"Do you really want to apply again? Type REAPPLY {job_id} to continue, or anything else to stop: ", f"REAPPLY {job_id}")
    except EOFError:
        confirmed = False
    if not confirmed:
        raise ValueError(f"Not started: you applied to this position on {earlier.isoformat()}. To apply again anyway, confirm it in the dashboard "
                         f"(job card → Application history) or type REAPPLY {job_id} when asked.")
    connection = connect(directory)
    try:
        with connection:
            allow_early_reapply(connection, job_id)
    finally:
        connection.close()
    return True


def _application_round(job: dict, history: list[dict], *, allow_early: bool = False) -> int:
    matching = [item for item in history if same_role(job, item)]
    if any(item.get("_application_active") for item in matching):
        raise ValueError("Reactive Resume still shows this role in an active screening, interview, or offer stage. Close or resolve that application before starting another round.")
    if any(item.get("_application_date_unknown") for item in matching):
        raise ValueError("Reactive Resume shows a prior application for this role without a date. Review its Applications entry before applying again.")
    prior_days = sorted({
        date.fromisoformat(str(item.get("applied_on") or "")[:10])
        for item in matching
        if str(item.get("applied_on") or "").strip()
    })
    today = date.today()
    if today in prior_days:
        raise ValueError("This position already has an application attempt recorded today.")
    for earlier in prior_days:
        eligible_day = add_months(earlier, 6)
        if today < eligible_day and not allow_early:
            raise ValueError(
                f"This position was last applied to on {earlier.isoformat()}. The next attempt is available from {eligible_day.isoformat()}."
            )
    return len(prior_days) + 1


def _rxresume_application_history(applications: list[dict]) -> list[dict]:
    history = []
    for application in applications:
        status = str(application.get("status") or "").strip().casefold().replace(" ", "_")
        if status in {"", "saved", "draft", "new", "wishlist", "interested"}:
            continue
        applied_at = str(application.get("appliedAt") or "").strip()
        history.append({
            "company": str(application.get("company") or ""),
            "title": str(application.get("role") or ""),
            "location": str(application.get("location") or ""),
            "applied_on": applied_at[:10],
            "_application_date_unknown": not bool(applied_at),
            "_application_active": status in {"screening", "interview", "interviewing", "offer", "offered"},
        })
    return history


def _profile_for_application(data_dir: Path) -> dict[str, str]:
    profile = load_application_profile(data_dir)
    if not profile.get("email") or not (profile.get("full_name") or (profile.get("first_name") and profile.get("last_name"))):
        raise ApplicationProfileError(
            f"Set your email and full name (or first and last name) in the private local profile first: `application-autopilot apply profile setup`. Stored at {profile_path(data_dir)}."
        )
    return profile


def _choose_document(items: list[dict], document_id: str, document_type: str) -> dict:
    for item in items:
        if str(item.get("id") or "") == document_id:
            return item
    raise ValueError(f"Reactive Resume {document_type} ID was not found. Refresh it with `application-autopilot rx {'resumes' if document_type == 'resume' else 'letters'}`.")


def _export_pdf(client: RxResumeClient, document_id: str, document_type: str, data_dir: Path) -> Path:
    exported = client.export_resume(document_id, "pdf") if document_type == "resume" else client.export_cover_letter(document_id, "pdf")
    path, _ = archive_export(exported, document_type, document_id, "pdf", data_dir)
    return path


def _canonical_url_for_app(application: dict) -> str:
    from application_autopilot.db import canonicalize_url

    try:
        return canonicalize_url(str(application.get("sourceUrl") or ""))
    except ValueError:
        return ""


def _previous_run_has_same_documents(
    data_dir: Path,
    job_id: int,
    application_id: str,
    resume_record: dict,
    cover_letter_record: dict | None,
    details: dict,
) -> bool:
    existing_roles = set()
    if details.get("resumeFileUrl"):
        existing_roles.add("resume")
    if details.get("coverLetterUrl"):
        existing_roles.add("cover letter")
    if not existing_roles:
        return True
    for manifest_path in (data_dir / "application_runs" / f"job-{job_id}").glob("*/application.json"):
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if str(manifest.get("rxresume_application_id") or "") != application_id:
            continue
        previous = {
            str(item.get("role") or "").casefold(): str(item.get("sha256") or "")
            for item in manifest.get("documents", [])
            if isinstance(item, dict)
        }
        selected = {"resume": str(resume_record.get("sha256") or "")}
        if cover_letter_record:
            selected["cover letter"] = str(cover_letter_record.get("sha256") or "")
        if all(previous.get(role, "") == selected.get(role, "") and selected.get(role) for role in existing_roles):
            return True
    return False


def _prepare_rxresume_entry(
    app_client: RxResumeApplicationsClient,
    job: dict,
    *,
    resume_id: str | None,
    cover_letter_id: str | None,
    resume_pdf: Path,
    cover_letter_pdf: Path | None,
    round_number: int,
    data_dir: Path,
    resume_record: dict,
    cover_letter_record: dict | None,
) -> tuple[str, bool]:
    applications = app_client.list_applications()
    target_new_id = app_client._stable_id(job, round_number)
    matching_url = [item for item in applications if _canonical_url_for_app(item) == str(job["canonical_url"])]
    current = next((item for item in matching_url if str(item.get("id") or "") == target_new_id), None)
    if current is None and round_number == 1:
        current = next((item for item in matching_url if str(item.get("status") or "") == "saved"), None)
        if current is None and matching_url:
            raise RxResumeApplicationError("The existing Reactive Resume entry is not Saved; review that application before starting another browser run.")
    if current is None:
        application_id = app_client.create_saved_application(
            job,
            resume_id=resume_id,
            cover_letter_id=cover_letter_id,
            resume_pdf=resume_pdf,
            cover_letter_pdf=cover_letter_pdf,
            round_number=round_number,
        )
        return application_id, True

    application_id = str(current.get("id") or "")
    if not application_id:
        raise RxResumeApplicationError("Reactive Resume returned a Saved entry without an ID.")
    details = app_client.get_application(application_id)
    if details.get("status") != "saved":
        raise RxResumeApplicationError("The matching Reactive Resume entry has moved beyond Saved. Autopilot will not change it from this step.")
    if details.get("resumeId") not in {None, resume_id}:
        raise RxResumeApplicationError("The existing entry links a different resume. Choose that resume or review the entry in Reactive Resume first.")
    if details.get("coverLetterId") not in {None, cover_letter_id}:
        raise RxResumeApplicationError("The existing entry links a different cover letter. Choose that letter or review the entry in Reactive Resume first.")

    existing_attachments = bool(details.get("resumeFileUrl") or details.get("coverLetterUrl"))
    if existing_attachments and not _previous_run_has_same_documents(
        data_dir, int(job["id"]), application_id, resume_record, cover_letter_record, details
    ):
        raise RxResumeApplicationError(
            "This Saved entry already has an attached PDF that does not match the selected local files. Autopilot will not replace any attachment. Review the entry in Reactive Resume or choose a new application record."
        )

    needs_document_link = (
        details.get("resumeId") != resume_id
        or details.get("coverLetterId") != cover_letter_id
        or not details.get("resumeFileUrl")
        or (cover_letter_pdf is not None and not details.get("coverLetterUrl"))
    )
    if needs_document_link:
        print("\nReactive Resume already has this posting saved. This action will add the selected document links and PDF copies to that Saved entry; existing documents will never be replaced.")
        if not _confirm_phrase(f"To add documents to Reactive Resume entry {application_id}, type LINK DOCS {job['id']}: ", f"LINK DOCS {job['id']}"):
            raise ValueError("Document linking was cancelled. No employer application has been opened.")
        app_client.add_documents_to_saved_application(
            application_id,
            resume_id=resume_id,
            cover_letter_id=cover_letter_id,
            resume_pdf=resume_pdf,
            cover_letter_pdf=cover_letter_pdf,
        )
    return application_id, False


def _verify_rxresume_documents(
    app_client: RxResumeApplicationsClient,
    application_id: str,
    *,
    resume_id: str | None,
    cover_letter_id: str | None,
    cover_letter_pdf: Path | None,
    expected_status: str | None = None,
) -> dict:
    """Read the tracker entry and confirm the selected PDFs are attached before the run proceeds."""
    details = app_client.get_application(application_id)
    if expected_status and str(details.get("status") or "") != expected_status:
        raise RxResumeApplicationError(
            f"Reactive Resume did not confirm the expected {expected_status.title()} stage. Check the Applications list before retrying."
        )
    missing: list[str] = []
    if not details.get("resumeFileUrl"):
        missing.append("resume PDF")
    if resume_id and details.get("resumeId") != resume_id:
        missing.append("selected resume document link")
    if cover_letter_pdf and not details.get("coverLetterUrl"):
        missing.append("motivation-letter PDF")
    if cover_letter_id and details.get("coverLetterId") != cover_letter_id:
        missing.append("selected motivation-letter document link")
    if missing:
        raise RxResumeApplicationError(
            "Reactive Resume did not confirm these selected files on the application entry: "
            + ", ".join(missing)
            + ". No employer page was opened. Review that Saved entry before retrying."
        )
    return {
        "state": "verified",
        "resume_pdf_attached": True,
        "motivation_letter_pdf_attached": bool(details.get("coverLetterUrl")),
        "status": str(details.get("status") or ""),
    }


def _save_application_record(data_dir: Path, job: dict, reference: str, notes: str) -> None:
    connection = connect(data_dir)
    try:
        with connection:
            record_application(
                connection,
                int(job["id"]),
                evidence_reference=reference,
                notes=notes,
            )
    finally:
        connection.close()


def _save_sync_state(data_dir: Path, integration: str, job_id: int, state: str, app_id: str = "", detail: str = "") -> None:
    connection = connect(data_dir)
    try:
        with connection:
            set_integration_sync(connection, integration, job_id, state, external_id=app_id, detail=detail)
    finally:
        connection.close()


def _saved_answers_count(app_client: RxResumeApplicationsClient, application_id: str) -> int:
    workspace = app_client.get_workspace(application_id)
    answers = workspace.get("answers")
    if not isinstance(answers, list):
        return 0
    return sum(1 for answer in answers if isinstance(answer, dict) and str(answer.get("answer") or "").strip())


def _is_cancelled(value: str) -> bool:
    return value.strip().casefold() in {"cancel", "quit", "q"}


def _shortlist_reviewed_role(job_id: int, data_dir: Path) -> str | None:
    """A role whose CV and letter were already approved but that is not in Shortlist or Prepare (approved before approving
    shortlisted it, or set to "Saved in RxResume" by a Reactive Resume sync): shortlist it and mark it ready. None if the
    reviewed CV or letter is missing."""
    from application_autopilot.draft_queue import prepared_documents

    documents = prepared_documents(job_id, data_dir)
    if not (documents["resume"] and documents["letter"]):
        return None
    connection = connect(data_dir)
    try:
        with connection:
            return mark_documents_approved(connection, int(job_id))
    finally:
        connection.close()


def _ensure_role_not_rejected(job_id: int, data_dir: Path) -> None:
    connection = connect(data_dir)
    try:
        row = connection.execute("SELECT status FROM jobs WHERE id = ?", (int(job_id),)).fetchone()
    finally:
        connection.close()
    if row is None:
        raise ValueError(f"Job {job_id} was not found.")
    if str(row["status"] or "") == "rejected":
        raise ValueError("This role was marked rejected and is excluded from application preparation and submission.")


def _require_claude_questions_reviewed(job_id: int, data_dir: Path) -> None:
    """Import uncovered questions from the AI brief and stop until exact answers are approved."""
    question_file = latest_unanswered_questions_file(data_dir, job_id)
    if question_file is None:
        return
    questions = load_unanswered_questions(question_file)
    for item in questions:
        save_pending_question(
            item["question"],
            category=item["category"],
            source="claude_brief",
            language=item["language"],
            data_dir=data_dir,
        )
    catalog = load_answer_catalog(data_dir)
    awaiting_review = [
        item for item in questions
        if matching_answer(item["question"], catalog, language=item["language"]) is None
    ]
    if awaiting_review:
        samples = "\n".join(f"• {item['question']} ({item['language']})" for item in awaiting_review[:5])
        remaining = len(awaiting_review) - min(len(awaiting_review), 5)
        suffix = f"\n…and {remaining} more." if remaining else ""
        raise ValueError(
            f"Application paused: the AI brief found {len(awaiting_review)} question(s) without an exact approved answer. "
            f"They were added to Answer library → Review queue. Add a definite answer, approve its exact wording "
            f"in {', '.join(dict.fromkeys(item['language'] for item in awaiting_review))}, then start this role again.\n{samples}{suffix}"
        )


LAST_RESULT: dict = {}  # outcome of the most recent start_application call, read by the dashboard session


def _confirm_phrase(prompt: str, phrase: str, *, first: str | None = None) -> bool:
    """Exact typed confirmation. A near miss such as `Apply 231` is not accepted, but
    the user is told what to type and asked once more instead of the run silently ending.
    ``first`` is an answer already read for this prompt."""
    answer = (input(prompt) if first is None else first).strip()
    if answer == phrase:
        return True
    if " ".join(answer.split()).casefold() == phrase.casefold():
        print(f"Not accepted: the confirmation is case-sensitive. Type exactly `{phrase}` (capital letters), or anything else to cancel.")
        return input(prompt).strip() == phrase
    return False


def start_application(
    job_id: int,
    resume_id: str | None = None,
    letter_id: str | None = None,
    data_dir: str | Path | None = None,
    *,
    resume_pdf_path: str | Path | None = None,
    letter_pdf_path: str | Path | None = None,
) -> int:
    directory = database_path(data_dir).parent
    if bool(resume_id) == bool(resume_pdf_path):
        raise ValueError("Choose exactly one resume source: an RxResume resume ID or a reviewed local --resume-pdf.")
    if resume_pdf_path and letter_id:
        raise ValueError("Use --letter-pdf with a local --resume-pdf, or --letter-id with an RxResume resume ID.")
    if resume_id and letter_pdf_path:
        raise ValueError("Use --letter-id with an RxResume resume ID, or --letter-pdf with a local --resume-pdf.")
    _ensure_role_not_rejected(job_id, directory)
    job, history = _job_and_history(job_id, directory)
    if not str(job.get("url") or "").strip():
        raise ValueError("This Reactive Resume history record has no original posting URL. Add a real employer link before starting an application.")
    if job.get("status") in {"closed", "submission_unknown"}:
        raise ValueError("This role is closed or has an uncertain prior submission. Resolve its application history before starting another run.")
    if job.get("status") not in {"shortlisted", "preparing", "ready_for_review", "submitted_verified"}:
        job["status"] = _shortlist_reviewed_role(int(job_id), directory) or job.get("status")
    if job.get("status") not in {"shortlisted", "preparing", "ready_for_review", "submitted_verified"}:
        raise ValueError("Move this role to Shortlist or Prepare in the dashboard before starting an application.")
    _require_claude_questions_reviewed(job_id, directory)
    language_detection = detect_job_language(job)
    application_language = str(language_detection["language"])
    profile = _profile_for_application(directory)
    from application_autopilot.browser_apply import playwright_available

    if not playwright_available():
        raise BrowserApplyError(
            "Browser support is not installed. Run `pip install -e '.[browser]'` and `playwright install chromium` before starting; no job, document or tracker writes were made."
        )

    remote_applications, _ = list_applications_with_fallback()
    remote_history = _rxresume_application_history(remote_applications)
    combined_history = [*history, *remote_history]
    allow_early = False
    if not any(item.get("_application_active") or item.get("_application_date_unknown") for item in combined_history if same_role(job, item)):
        allow_early = _confirm_early_reapply(job, combined_history, directory)
    round_number = _application_round(job, combined_history, allow_early=allow_early)

    print("\nSelected employer application")
    print(f"Role: {job['title']}")
    print(f"Company: {job['company']}")
    print(f"Location: {job.get('location') or 'not listed'}")
    print(f"Posting: {job['url']}")
    from application_autopilot.apply_queue import link_for

    direct_link = link_for(job_id, directory)
    if direct_link:
        job = {**job, "application_url": direct_link}
        print(f"Direct application link (opened instead of the posting): {direct_link}")
    print(f"Detected application language: {application_language} ({language_detection['confidence']} confidence). Exact answer reuse will use this language only.")
    print("This one-job action keeps the job record local, creates or links a Saved Reactive Resume entry with the selected PDFs, and opens the employer site in a visible browser.")
    print("Your reusable contact profile and browser sign-in stay on this computer. The browser helper only fills empty, clearly labelled contact fields and never checks legal/consent boxes.")
    if not _confirm_phrase(f"Continue with job {job_id}? Type APPLY {job_id}: ", f"APPLY {job_id}"):
        print("No application was opened.")
        LAST_RESULT.update(state="cancelled", message=f"APPLY {job_id} was not confirmed.")
        return 0

    read_client = RxResumeClient.from_environment()
    write_client = RxResumeApplicationsClient.from_environment()
    resume = None
    cover_letter = None
    if resume_pdf_path:
        resume_pdf = Path(resume_pdf_path).expanduser().resolve()
        if not resume_pdf.is_file():
            raise ValueError("The reviewed resume PDF could not be found at the selected local path.")
        resume_record = _private_document_record(resume_pdf, "resume", "locally-prepared")
        if letter_pdf_path:
            letter_pdf = Path(letter_pdf_path).expanduser().resolve()
            if not letter_pdf.is_file():
                raise ValueError("The reviewed motivation-letter PDF could not be found at the selected local path.")
            letter_record = _private_document_record(letter_pdf, "cover letter", "locally-prepared")
        else:
            letter_pdf = None
            letter_record = None
    else:
        resumes = read_client.list_resumes()
        resume = _choose_document(resumes, str(resume_id), "resume")
        cover_letter = _choose_document(read_client.list_cover_letters(), letter_id, "cover-letter") if letter_id else None
        resume_pdf = _export_pdf(read_client, str(resume_id), "resume", directory)
        letter_pdf = _export_pdf(read_client, str(letter_id), "cover-letter", directory) if letter_id else None
        resume_record = _private_document_record(resume_pdf, "resume", str(resume_id))
        letter_record = _private_document_record(letter_pdf, "cover letter", str(letter_id)) if letter_pdf and letter_id else None

    application_id, created = _prepare_rxresume_entry(
        write_client,
        job,
        resume_id=resume_id,
        cover_letter_id=letter_id,
        resume_pdf=resume_pdf,
        cover_letter_pdf=letter_pdf,
        round_number=round_number,
        data_dir=directory,
        resume_record=resume_record,
        cover_letter_record=letter_record,
    )
    tracker_documents = _verify_rxresume_documents(
        write_client,
        application_id,
        resume_id=resume_id,
        cover_letter_id=letter_id,
        cover_letter_pdf=letter_pdf,
        expected_status="saved",
    )
    _save_sync_state(directory, "rxresume", job_id, "synced" if created else "already_exists", application_id)
    connection = connect(directory)
    try:
        with connection:
            update_status(connection, job_id, "preparing")
    finally:
        connection.close()

    run_dir = directory / "application_runs" / f"job-{job_id}" / f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')}-round-{round_number}"
    _secure_dir(run_dir)
    run_manifest_path = run_dir / "application.json"
    run_manifest = {
        "job_id": job_id,
        "company": job["company"],
        "role": job["title"],
        "posting_url": job["canonical_url"],
        "application_language": application_language,
        "application_round": round_number,
        "rxresume_application_id": application_id,
        "rxresume_entry_created": created,
        "rxresume_documents": tracker_documents,
        "documents": [record for record in (resume_record, letter_record) if record],
        "profile_data_location": str(profile_path(directory)),
        "browser_profile_location": str(directory / "browser-profile"),
        "prepared_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "submission": {"state": "prepared"},
    }
    _write_private_json(run_manifest_path, run_manifest)

    print("\nDocuments are ready")
    print(f"Resume: {resume.get('name') if resume else 'Reviewed local resume'} · {resume_pdf.name}")
    if cover_letter and letter_pdf:
        print(f"Letter: {cover_letter.get('name') or 'Selected letter'} · {letter_pdf.name}")
    elif letter_pdf:
        print(f"Letter: Reviewed local motivation letter · {letter_pdf.name}")
    else:
        print("Letter: none selected")
    print(f"Reactive Resume entry: {application_id} · Saved")
    print("\nA visible browser is opening the original posting. Sign in if needed. Autopilot will offer to open one clearly identified Apply action; if the page has no single clear action, navigate to the application form yourself.")

    result_state = "cancelled"
    evidence_reference = ""
    answers_sent_confirmed = False
    skipped_reason = ""
    try:
        result_state, answers_sent_confirmed, evidence_reference = _browser_steps(
            job, job_id, directory, profile, resume_pdf, letter_pdf, application_language, write_client,
            application_id, run_manifest, run_manifest_path,
        )
    except ApplicationSkipped as exc:
        skipped_reason = str(exc)
        result_state = "skipped"
    except BrowserApplyError as exc:
        run_manifest["submission"] = {"state": "browser_error", "error": str(exc)[:500]}
        _write_private_json(run_manifest_path, run_manifest)
        LAST_RESULT.update(state="error", message=str(exc))
        print(f"The browser step stopped: {exc} Nothing was submitted; the role stays ready.")
        return 1
    if result_state == "skipped":
        run_manifest["submission"] = {"state": "skipped_by_user", "reason": skipped_reason}
        _write_private_json(run_manifest_path, run_manifest)
        LAST_RESULT.update(state="skipped", message=skipped_reason or "Skipped by you.")
        print(f"Skipped: {skipped_reason or 'by you'}. Nothing was submitted; the role stays ready so you can come back to it.")
        return 0
    LAST_RESULT.update(state=result_state)
    return _finish_application(job, job_id, directory, result_state, answers_sent_confirmed, evidence_reference,
                               write_client, application_id, resume_id, letter_id, resume_pdf, letter_pdf, run_manifest, run_manifest_path)


def _browser_steps(job, job_id, directory, profile, resume_pdf, letter_pdf, application_language, write_client, application_id, run_manifest, run_manifest_path):
    """The visible-browser part of one application. Returns (result_state, answers_sent, evidence)."""
    result_state = "cancelled"
    answers_sent_confirmed = False
    evidence_reference = ""
    with ApplicationBrowserSession(job, directory) as browser:
        handled = browser.handle_obstacles(directory, profile)
        if handled:
            print("Handled on the posting page: " + "; ".join(handled))
        apply_actions = [] if browser._form_control_count() >= 3 else browser.apply_action_candidates()
        if not apply_actions and browser._form_control_count() >= 3:
            print("\nThe application form is already open.")
        elif len(apply_actions) == 1:
            action = apply_actions[0]
            print(f"\nOne Apply action found: {action['name'] or 'Apply'} · {action['host']}")
            if _confirm_phrase(f"To open that application page, type OPEN APPLICATION {job_id}: ", f"OPEN APPLICATION {job_id}"):
                browser.click_apply_action(action["role"], action["name"])
                handled = browser.handle_obstacles(directory, profile)
                if handled:
                    print("Handled after opening the application: " + "; ".join(handled))
            else:
                print("Apply was not opened by Autopilot. Navigate manually in the visible browser.")
        elif apply_actions:
            print(f"\nFound {len(apply_actions)} possible Apply actions. Autopilot will not guess; choose the correct one manually in the browser.")
            for action in apply_actions[:8]:
                print(f"- {action['name'] or 'Apply'} · {action['host']}")
        else:
            print("\nNo single clear Apply action was found on the posting. Navigate to the application form manually in the visible browser.")
        from application_autopilot import form_prefill
        from application_autopilot.application_answers import save_observed_answers
        from application_autopilot.application_profile import load_custom_contact_fields

        answer_catalog = load_answer_catalog(directory)
        custom_fields = load_custom_contact_fields(directory)
        queued_questions: set[str] = set()
        opened_from: set[str] = set()
        totals: dict[str, list[str]] = {"filled": [], "answers": [], "attached": []}
        captcha_seen = False
        def autofill_now(*, obstacles: bool = True) -> dict:
            """Fill the page that is open now; also run by the dashboard's "Autofill this page now" button."""
            nonlocal captcha_seen
            browser.follow_newest_tab()
            if obstacles:
                handled = browser.handle_obstacles(directory, profile)
                if handled:
                    print("Handled: " + "; ".join(handled))
            report = form_prefill.prefill(browser, profile, catalog=answer_catalog, language=application_language,
                                          custom_fields=custom_fields, resume_pdf=resume_pdf, letter_pdf=letter_pdf)
            captcha_seen = captcha_seen or bool(report.get("captcha"))
            for key in totals:
                totals[key] += [item for item in report[key] if item not in totals[key]]
            print(f"\nForm on {browser.current_site()} · {report['fields']} field(s)")
            for line in form_prefill.summary_lines(report):
                print(line)
            for question in report["unknown"]:
                if question not in queued_questions:
                    try:
                        save_pending_question(question, language=application_language, data_dir=directory, **report.get("choices", {}).get(question, {}))
                    except ValueError:
                        pass
                    queued_questions.add(question)
            run_manifest["prefill"] = {**totals, "new_questions": sorted(queued_questions)}
            _write_private_json(run_manifest_path, run_manifest)
            return report

        from application_autopilot import form_ai_check, interaction

        ai_state: dict = {"facts": None, "pages": set(), "ready": None}

        def ai_check_now() -> dict:
            """AI check & complete: the selected provider checks prefilled answers and fills supported gaps."""
            if ai_state["facts"] is None:
                ai_state["facts"] = form_ai_check.facts_for(directory)
            report = form_ai_check.run_check(browser, job=job, language=application_language, directory=directory, facts=ai_state["facts"])
            ai_state["pages"].add(browser.page.url if browser.page else "")
            for line in report["lines"]:
                print(line)
            run_manifest.setdefault("ai_check", []).append({key: report[key] for key in ("checked", "filled", "flagged", "for_you", "saved_drafts")})
            _write_private_json(run_manifest_path, run_manifest)
            totals["answers"] += [item["question"] for item in report["filled"] if item["question"] not in totals["answers"]]
            return report

        def offer_ai_check(report: dict) -> None:
            mode = form_ai_check.load_settings(directory)["after_autofill"]
            page_key = browser.page.url if browser.page else ""
            if mode == "never" or not report.get("unknown") or page_key in ai_state["pages"]:
                return
            if ai_state["ready"] is None:
                from application_autopilot.ai_provider import provider_status

                ai_state["ready"] = provider_status()[0]
            if not ai_state["ready"]:
                return
            if mode == "ask":
                choice, _ = ask_choice(
                    f"Autofill is done. {len(report['unknown'])} question(s) on this page are still empty. Let AI check the form and fill the gaps?",
                    [("ai", "🤖 AI check & fill the gaps"), ("self", "I'll fill them myself")],
                    context="The selected AI provider sees the form questions, your master CV facts (no contact details), your approved answers and the posting. "
                            "It never overwrites what is filled, never answers salary/dates/authorisation, and everything it types stays an unapproved draft in the Answer library.",
                )
                if choice != "ai":
                    ai_state["pages"].add(page_key)
                    return
            try:
                ai_check_now()
            except form_ai_check.FormAICheckError as exc:
                print(f"AI check skipped: {exc}")
                ai_state["pages"].add(page_key)

        def next_now() -> dict:
            """Form helper's Next: press the page's one Next/Continue/Weiter button, then fill the new page."""
            browser.follow_newest_tab()
            step = browser.click_next()
            lines = [f"Pressed “{step['clicked']}”."]
            if not step["moved"]:
                missing_now = browser.missing_required_fields()
                lines.append("The page did not change: the site may be showing an error"
                             + (" · still empty: " + "; ".join(missing_now[:6]) if missing_now else "") + ".")
                return {"lines": lines}
            report = autofill_now()
            lines += form_prefill.summary_lines(report) or [f"Nothing new to fill ({report.get('fields', 0)} field(s) checked)."]
            return {"lines": lines}

        interaction.HANDLERS["autofill"] = lambda: autofill_now(obstacles=False)
        interaction.HANDLERS["ai_check"] = ai_check_now
        interaction.HANDLERS["next"] = next_now
        pending_submit = False  # the form helper's Submit was pressed while Autopilot waited on the form
        last_report: dict | None = None
        blocked_note = ""
        while True:
            helper_submit, pending_submit = pending_submit, False
            try:
                if helper_submit and last_report is not None:
                    browser.follow_newest_tab()  # no new autofill between your review and the submit
                    report = last_report
                else:
                    report = autofill_now()
                    last_report = report
                    offer_ai_check(report)
                missing = browser.missing_required_fields()
                button_count = browser.submit_button_count()
            except BrowserApplyError as exc:
                print(f"Problem: {exc}")
                choice, _ = ask_choice(f"Problem on {browser.current_site()}: {exc}", [("retry", "I fixed it in the browser · check again"), ("cancel", "Stop this application")])
                if choice == "cancel":
                    break
                continue
            if report["fields"] < 3 and not report["attached"]:
                # e.g. talent.com → the employer's own job page, which has its own Apply button
                try:
                    actions = browser.apply_action_candidates()
                except BrowserApplyError:
                    actions = []
                page_key = browser.page.url if browser.page else ""
                if len(actions) == 1 and page_key not in opened_from:
                    opened_from.add(page_key)
                    action = actions[0]
                    print(f"This page is the job description, not the form. One Apply action found: {action['name'] or 'Apply'} · {action['host']}")
                    if _confirm_phrase(f"To open that application form, type OPEN APPLICATION {job_id}: ", f"OPEN APPLICATION {job_id}"):
                        try:
                            browser.click_apply_action(action["role"], action["name"])
                            browser.page.wait_for_timeout(1_500)
                        except (BrowserApplyError, Exception) as exc:  # noqa: BLE001
                            print(f"Could not open it: {exc}")
                        continue
                response = input("No application form is visible in this tab yet. Open the application form in the browser (sign in if asked), then press Enter so Autopilot fills it (or type CANCEL): ")
                if _is_cancelled(response):
                    break
                continue
            if missing:
                print("Required fields still empty: " + "; ".join(missing[:12]))
            print(f"One clear enabled submit button detected: {'yes' if button_count == 1 else 'no'}")
            if missing or button_count != 1:
                if helper_submit:
                    blocked_note = ("Not submitted: " + ("required fields are still empty (" + "; ".join(missing[:6]) + ")" if missing
                                    else "no single clear Submit button on this page (use ⏭ Next page to reach the last step)") + ". ")
                    print(blocked_note.strip())
                todo = ["complete the empty fields"] + (["answer the new questions"] if report["unknown"] else []) + (["fill the CAPTCHA"] if captcha_seen else []) + (["go to the final page with the Submit button"] if button_count != 1 else [])
                response = interaction.wait_on_form(f"{blocked_note}In the browser, {', '.join(todo)}. Then press Enter: Autopilot checks again and fills anything new it recognises (or type CANCEL): ")
                blocked_note = ""
                if response == interaction.SUBMIT_NOW:
                    pending_submit = True
                    continue
                if _is_cancelled(response):
                    break
                continue

            answer_count = _saved_answers_count(write_client, application_id)
            print("\nFinal review before employer submission")
            print(f"Employer: {job['company']} · {job['title']}")
            print(f"Form website: {browser.current_site()}")
            print("Documents: " + resume_pdf.name + (f" · {letter_pdf.name}" if letter_pdf else " · no cover letter"))
            print("Attached by Autopilot: " + ("; ".join(totals["attached"]) if totals["attached"] else "none (attach the PDFs yourself if the form needs them)"))
            print("Filled by Autopilot: " + (", ".join(totals["filled"] + totals["answers"]) if totals["filled"] or totals["answers"] else "none"))
            if queued_questions:
                print("New questions on this form (now in your Answer library): " + "; ".join(sorted(queued_questions)))
            if answer_count:
                print(f"Reactive Resume has {answer_count} non-empty saved answer draft(s). The helper did not fill these. Enter them yourself before continuing.")
                if not _confirm_phrase(f"After checking that every saved answer was entered exactly as drafted, type ANSWERS SENT {job_id} (or type CANCEL): ", f"ANSWERS SENT {job_id}"):
                    break
                answers_sent_confirmed = True
            captcha_hint = " Fill the CAPTCHA first." if captcha_seen else ""
            if helper_submit:
                print(f"You pressed Submit in the form helper after reviewing the form · job {job_id}.")
            else:
                prompt = f"Review every field and attachment in the browser and correct anything.{captcha_hint} To click its Submit button now, type SUBMIT {job_id}: "
                typed = interaction.wait_on_form(prompt)
                if typed != interaction.SUBMIT_NOW and not _confirm_phrase(prompt, f"SUBMIT {job_id}", first=typed):
                    break
            try:
                _ensure_role_not_rejected(job_id, directory)
            except ValueError as exc:
                print(f"{exc} The employer form was not submitted by Autopilot.")
                break
            learned = form_prefill.typed_answers(browser)
            ai_outcome = form_ai_check.learn_from_final(browser, directory)
            if ai_outcome["kept"] or ai_outcome["corrected"]:
                print(f"AI answers: {len(ai_outcome['kept'])} kept as typed, {len(ai_outcome['corrected'])} changed by you (Autopilot learns from these).")
            learned = {question: value for question, value in learned.items() if question not in ai_outcome["kept"]}
            learned.update(ai_outcome["corrected"])
            if learned:
                listing = "; ".join(f"{question} → {answer[:60]}" for question, answer in learned.items())
                choice, _ = ask_choice(
                    f"You answered {len(learned)} new question(s) yourself: {listing}. Should Autopilot fill these automatically on future forms?",
                    [("approve", "Yes, reuse these answers"), ("review", "Save them for review in Answer library")],
                    context="Only exact same questions are filled later. Job-specific answers (e.g. why this company) are better kept for review.",
                )
                saved = save_observed_answers(learned, site=browser.current_site(), language=application_language,
                                              approve=choice == "approve", data_dir=directory,
                                              choice_meta=form_prefill.unknown_choice_meta(browser))
                print(f"Saved {len(saved)} answer(s) to the Answer library" + (" and approved them for reuse." if choice == "approve" else " for your review."))
            try:
                verified, evidence_reference = browser.click_submit_and_confirm()
            except BrowserApplyError as exc:
                print(str(exc))
                if exc.attempted:
                    result_state = "submission_unknown"
                    break
                response = interaction.wait_on_form(f"{exc} Correct the issue in the browser, then press Enter to review again (or type CANCEL): ")
                if response == interaction.SUBMIT_NOW:
                    pending_submit = True
                    continue
                if _is_cancelled(response):
                    break
                continue
            result_state = "submitted_verified" if verified else "submission_unknown"
            browser.close_tabs_on_exit = verified
            break
        for name in ("autofill", "ai_check", "next"):
            interaction.HANDLERS.pop(name, None)
    return result_state, answers_sent_confirmed, evidence_reference


def _finish_application(job, job_id, directory, result_state, answers_sent_confirmed, evidence_reference,
                        write_client, application_id, resume_id, letter_id, resume_pdf, letter_pdf, run_manifest, run_manifest_path) -> int:
    """Record the outcome of the browser steps locally and in Reactive Resume."""
    if result_state in {"cancelled", "paused_for_answer_catalogue"}:
        if result_state == "cancelled":
            run_manifest["submission"] = {"state": "cancelled_before_submit"}
        _write_private_json(run_manifest_path, run_manifest)
        print("Application preparation stopped. The job remains in Prepare and the employer was not submitted by Autopilot.")
        return 0

    if result_state == "submitted_verified":
        _save_application_record(directory, job, evidence_reference, "Employer confirmation text detected after a review-gated submission.")
        run_manifest["submission"] = {
            "state": "submitted_verified",
            "evidence_reference": evidence_reference,
            "answers_sent_confirmed": answers_sent_confirmed,
            "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        }
        _write_private_json(run_manifest_path, run_manifest)
        try:
            tracker_state = write_client.mark_application_submitted(application_id, answers_sent=answers_sent_confirmed)
            tracker_documents = _verify_rxresume_documents(
                write_client,
                application_id,
                resume_id=resume_id,
                cover_letter_id=letter_id,
                cover_letter_pdf=letter_pdf,
                expected_status="applied",
            )
            _save_sync_state(directory, "rxresume", job_id, "synced", application_id)
            run_manifest["rxresume_documents"] = tracker_documents
            run_manifest["tracker_verified_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
            _write_private_json(run_manifest_path, run_manifest)
            try:
                from application_autopilot.tracking import application_note

                note = application_note(job, resume_pdf=resume_pdf, letter_pdf=letter_pdf, reference=evidence_reference,
                                        language=str(run_manifest.get("application_language") or ""))
                if write_client.append_notes(application_id, note):
                    print("Application note added to the Reactive Resume entry.")
                else:
                    print("Reactive Resume did not keep the application note; the local history has it.")
            except RxResumeApplicationError as exc:
                print(f"The application note could not be added to Reactive Resume: {exc}")
            attached = "resume PDF" + (" and motivation-letter PDF" if tracker_documents.get("motivation_letter_pdf_attached") else "")
            print(f"Employer confirmation detected. Local history updated and Reactive Resume moved to Applied ({tracker_state}) with the {attached} attached.")
        except RxResumeApplicationError as exc:
            _save_sync_state(directory, "rxresume", job_id, "failed", application_id, str(exc))
            print("The employer submission is verified and recorded locally, but Reactive Resume needs attention: " + str(exc))
            print(f"After resolving the issue, run: application-autopilot apply sync {job_id}")
        return 0

    _save_application_record(directory, job, "", "Submit was clicked, but the employer page did not show a clear confirmation.")
    run_manifest["submission"] = {
        "state": "submission_unknown",
        "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
    }
    _write_private_json(run_manifest_path, run_manifest)
    print("The submission result is uncertain. Autopilot recorded a local review reminder and left Reactive Resume at Saved. Check the employer site or email; do not submit again until resolved.")
    return 0


def _application_ids_and_latest(connection: sqlite3.Connection, job_id: int) -> tuple[dict, dict | None]:
    job = connection.execute("SELECT * FROM jobs WHERE id = ?", (int(job_id),)).fetchone()
    if job is None:
        raise ValueError(f"Job {job_id} was not found.")
    integration = connection.execute(
        "SELECT external_id, state FROM integration_syncs WHERE integration = 'rxresume' AND job_id = ?",
        (int(job_id),),
    ).fetchone()
    latest = connection.execute(
        "SELECT * FROM application_history WHERE job_id = ? ORDER BY applied_on DESC, id DESC LIMIT 1",
        (int(job_id),),
    ).fetchone()
    return dict(integration) if integration else {}, dict(latest) if latest else None


def sync_confirmed_application(job_id: int, data_dir: str | Path | None = None, *, answers_sent: bool = False) -> int:
    directory = database_path(data_dir).parent
    _ensure_role_not_rejected(job_id, directory)
    connection = connect(directory)
    try:
        job = connection.execute("SELECT * FROM jobs WHERE id = ?", (int(job_id),)).fetchone()
        integration, latest = _application_ids_and_latest(connection, job_id)
    finally:
        connection.close()
    if job is None:
        raise ValueError(f"Job {job_id} was not found.")
    if not latest or not str(latest.get("evidence_reference") or "").strip():
        raise ValueError("Reactive Resume sync is allowed only after a confirmed employer submission. Resolve the employer result first.")
    application_id = str(integration.get("external_id") or "").strip()
    if not application_id:
        raise RxResumeApplicationError("No matching Reactive Resume entry is linked to this local job. Start the application from the dashboard first.")
    state = RxResumeApplicationsClient.from_environment().mark_application_submitted(application_id, answers_sent=answers_sent)
    _save_sync_state(directory, "rxresume", job_id, "synced", application_id)
    print(f"Reactive Resume entry {application_id} is Applied ({state}).")
    return 0


def confirm_application(job_id: int, reference: str, data_dir: str | Path | None = None, *, answers_sent: bool = False) -> int:
    proof = reference.strip()
    if not proof:
        raise ValueError("Provide a short reference to the employer confirmation, such as `confirmation page` or a receipt number.")
    if re.search(r"https?://\S+\?.+", proof, re.I):
        raise ValueError("Do not store confirmation URLs containing query parameters. Use the confirmation page or receipt reference without private query data.")
    directory = database_path(data_dir).parent
    connection = connect(directory)
    try:
        job_row = connection.execute("SELECT * FROM jobs WHERE id = ?", (int(job_id),)).fetchone()
        if job_row is None:
            raise ValueError(f"Job {job_id} was not found.")
        if str(job_row["status"] or "") == "rejected":
            raise ValueError("This role was marked rejected and cannot be recorded or synced as a new application.")
        latest = connection.execute(
            "SELECT * FROM application_history WHERE job_id = ? ORDER BY applied_on DESC, id DESC LIMIT 1",
            (int(job_id),),
        ).fetchone()
        with connection:
            if latest and not str(latest["evidence_reference"] or "").strip() and str(job_row["status"] or "") == "submission_unknown":
                connection.execute(
                    "UPDATE application_history SET evidence_reference = ?, notes = ? WHERE id = ?",
                    (proof[:500], "User confirmed employer submission after review.", int(latest["id"])),
                )
                connection.execute(
                    "UPDATE jobs SET status = 'submitted_verified', submission_evidence = ?, status_updated_at = ? WHERE id = ?",
                    (proof[:500], datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"), int(job_id)),
                )
                log_activity(connection, "Employer submission confirmed", source="application CLI", outcome="completed", result_count=1, detail=f"Job #{int(job_id)}")
            elif latest and str(latest["evidence_reference"] or "").strip():
                raise ValueError("This application already has a confirmation reference recorded.")
            else:
                record_application(connection, int(job_id), evidence_reference=proof, notes="User confirmed employer submission.")
    finally:
        connection.close()
    return sync_confirmed_application(job_id, directory, answers_sent=answers_sent)
