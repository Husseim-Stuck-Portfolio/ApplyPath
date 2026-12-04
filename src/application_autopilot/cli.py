from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from urllib.parse import quote, urlencode

from application_autopilot.archive import archive_export
from application_autopilot.application_profile import (
    PROFILE_FIELDS,
    ApplicationProfileError,
    load_application_profile,
    profile_path,
    save_application_profile,
)
from application_autopilot.application_runner import confirm_application, start_application, sync_confirmed_application
from application_autopilot.browser_apply import BrowserApplyError
from application_autopilot.config import load_local_environment
from application_autopilot.cloud_sync import CloudSyncError, sync_local_jobs
from application_autopilot.db import STATUSES, connect, database_path, get_job, list_jobs, update_status, upsert_job
from application_autopilot.rxresume import RxResumeClient, RxResumeError
from application_autopilot.rxresume_applications import RxResumeApplicationError
from application_autopilot.sources import (
    HIRINGCAFE_SEARCH_SCOPES,
    SourceError,
    greenhouse_jobs,
    hiringcafe_job_details,
    hiringcafe_job_record,
    hiringcafe_search_jobs,
    lever_jobs,
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="applypath",
        description="Collect roles, prepare applications in a visible browser, and record verified submissions.",
    )
    parser.add_argument("--data-dir", type=Path, help="Local data folder (default: .application-autopilot in the current directory).")
    commands = parser.add_subparsers(dest="group", required=True)

    cloud = commands.add_parser("cloud", help="Sync local job inventory to the protected Cloudflare API")
    cloud_commands = cloud.add_subparsers(dest="action", required=True)
    cloud_commands.add_parser("sync", help="Send local job snapshots to Supabase through Cloudflare")

    jobs = commands.add_parser("jobs", help="Import and manage job postings")
    job_commands = jobs.add_subparsers(dest="action", required=True)
    greenhouse = job_commands.add_parser("ingest-greenhouse", help="Import published jobs from a Greenhouse board")
    greenhouse.add_argument("board_token", help="Company board token from its Greenhouse job-board URL")
    greenhouse.add_argument("--company", help="Company display name if the board response omits it")
    lever = job_commands.add_parser("ingest-lever", help="Import published jobs from a Lever site")
    lever.add_argument("site_slug", help="Company site slug from its Lever jobs URL")
    lever.add_argument("--company", help="Company display name; defaults to the site slug")
    job_commands.add_parser("greenhouse-searches", help="List configured MyGreenhouse portal search links")
    job_commands.add_parser("hiringcafe-searches", help="List the configured HiringCafe keyword searches")
    job_commands.add_parser("platforms", help="List job platforms and the search categories they cover")
    job_commands.add_parser("search-keywords", help="List editable job-title and skill search terms")
    search_links = job_commands.add_parser("search-links", help="Build a platform-by-platform search checklist")
    search_links.add_argument("keyword", help="One job title or skill phrase")
    search_links.add_argument("--region", choices=tuple(HIRINGCAFE_SEARCH_SCOPES), default="worldwide_remote")
    search_links.add_argument("--location", default="", help="Optional location sent to the selected job source")
    search_links.add_argument("--category", help="Optional routing category from jobs platforms")
    hiringcafe_search = job_commands.add_parser(
        "hiringcafe-search", help="Run one explicit, read-only HiringCafe search"
    )
    hiringcafe_search.add_argument("query", help="Configured search name or custom keywords")
    hiringcafe_search.add_argument("--limit", type=int, default=20, help="Maximum results to show (1–25)")
    hiringcafe_search.add_argument("--region", choices=tuple(HIRINGCAFE_SEARCH_SCOPES), default="worldwide_remote")
    hiringcafe_search.add_argument("--location", default="", help="City, region, or country for the selected search scope")
    hiringcafe_import = job_commands.add_parser(
        "hiringcafe-import", help="Import one selected HiringCafe result by its job ID"
    )
    hiringcafe_import.add_argument("job_id", help="ID shown by hiringcafe-search")
    hiringcafe_import.add_argument("--query", default="", help="Search name or keywords for source provenance")
    add = job_commands.add_parser("add", help="Save a job from a URL")
    add.add_argument("--company", required=True)
    add.add_argument("--title", required=True)
    add.add_argument("--url", required=True)
    add.add_argument("--location", default="")
    add.add_argument("--description", default="", help="Optional plain-text job description")
    listing = job_commands.add_parser("list", help="List saved jobs")
    listing.add_argument("--status", choices=STATUSES)
    listing.add_argument("--limit", type=int, default=50)
    show = job_commands.add_parser("show", help="Show one job and its source history")
    show.add_argument("job_id", type=int)
    status = job_commands.add_parser("status", help="Move a job to a workflow status")
    status.add_argument("job_id", type=int)
    status.add_argument("status", choices=STATUSES)
    status.add_argument("--evidence", default="", help="Local path or confirmation reference required for submitted_verified")

    rx = commands.add_parser("rx", help="Read-only inventory of Reactive Resume documents")
    rx_commands = rx.add_subparsers(dest="action", required=True)
    rx_commands.add_parser("resumes", help="List resume metadata")
    rx_commands.add_parser("letters", help="List cover-letter metadata")
    export_resume = rx_commands.add_parser("archive-resume", help="Archive a chosen resume export locally")
    export_resume.add_argument("document_id", help="Resume ID from the read-only inventory")
    export_resume.add_argument("--format", choices=("pdf", "docx", "odt", "md", "json"), default="json")
    export_letter = rx_commands.add_parser("archive-letter", help="Archive a chosen cover-letter export locally")
    export_letter.add_argument("document_id", help="Cover-letter ID from the read-only inventory")
    export_letter.add_argument("--format", choices=("pdf", "docx", "odt", "md", "json"), default="json")
    rx_pull = rx_commands.add_parser("pull", help="Pick up what you marked in Reactive Resume (rejected, interview, offer, no response) and close ghosted applications")
    rx_pull.add_argument("--json", action="store_true")
    rx_schedule = rx_commands.add_parser("schedule", help="macOS: run `rx pull` every few hours in the background, also while the dashboard is closed")
    rx_schedule.add_argument("mode", choices=("install", "remove", "status"))
    rx_schedule.add_argument("--hours", type=int, default=3)

    apply = commands.add_parser("apply", help="Prepare one application at a time in a visible browser")
    apply_commands = apply.add_subparsers(dest="action", required=True)
    profile = apply_commands.add_parser("profile", help="Set up or review private contact fields used for safe form prefill")
    profile.add_argument("mode", choices=("setup", "show"), help="setup prompts for local contact fields; show displays which fields are set")
    start = apply_commands.add_parser("start", help="Prepare one selected job, attach chosen RxResume PDFs, and open its employer form")
    start.add_argument("job_id", type=int)
    start.add_argument("--resume-id", help="Resume ID from `rx resumes`; choose this or --resume-pdf")
    start.add_argument("--letter-id", help="Optional cover-letter ID from `rx letters`; use with --resume-id")
    start.add_argument("--resume-pdf", type=Path, help="Reviewed local tailored resume PDF; choose this or --resume-id")
    start.add_argument("--letter-pdf", type=Path, help="Optional reviewed local tailored motivation-letter PDF; use with --resume-pdf")
    sync = apply_commands.add_parser("sync", help="Move a locally confirmed submission to Applied in Reactive Resume")
    sync.add_argument("job_id", type=int)
    sync.add_argument("--answers-sent", action="store_true", help="Confirm saved Reactive Resume answer drafts were sent exactly as written")
    confirm = apply_commands.add_parser("confirm", help="Record an employer confirmation and sync the selected Reactive Resume entry")
    confirm.add_argument("job_id", type=int)
    confirm.add_argument("--reference", required=True, help="Short confirmation page or receipt reference; keep private URL tokens out")
    confirm.add_argument("--answers-sent", action="store_true", help="Confirm saved Reactive Resume answer drafts were sent exactly as written")
    apply_queue = apply_commands.add_parser("queue", help="Apply to several ready roles one after another, using each role's saved reviewed PDFs")
    apply_queue.add_argument("job_ids", type=int, nargs="+", help="Job IDs in the order to apply")
    mark = apply_commands.add_parser("mark-applied", help="Record a role as applied locally and in Reactive Resume (attaches the tailored PDFs and a note)")
    mark.add_argument("job_id", type=int)
    mark.add_argument("--reference", default="", help="Confirmation or reference (optional)")
    mark.add_argument("--notes", default="", help="Notes to keep with the application (optional)")
    mark.add_argument("--date", default="", help="Date applied, YYYY-MM-DD (default: today)")
    mark.add_argument("--answers-sent", action="store_true", help="You entered the answers saved in Reactive Resume for this role")
    autofill = apply_commands.add_parser("autofill", help="Fill the form open in the ApplyPath Chrome (front tab) for this role; never submits")
    autofill.add_argument("job_id", type=int)
    autofill.add_argument("--json", action="store_true", help="Print the result as JSON")
    ai_check = apply_commands.add_parser("ai-check", help="AI check & complete the form open in the ApplyPath Chrome using your selected provider (never submits)")
    ai_check.add_argument("job_id", type=int)
    ai_check.add_argument("--json", action="store_true")
    next_page = apply_commands.add_parser("next", help="Form helper: press the one Next/Continue/Weiter button on the open form, then fill the new page")
    next_page.add_argument("job_id", type=int)
    next_page.add_argument("--json", action="store_true")
    submit = apply_commands.add_parser("submit", help="Form helper: press the open form's one Submit button for this role (only after you reviewed the form) and record the result")
    submit.add_argument("job_id", type=int)
    submit.add_argument("--confirm", default="", help="Type SUBMIT JOB_ID to confirm you reviewed the form")
    submit.add_argument("--answers-sent", action="store_true", help="You entered the answers saved in Reactive Resume for this role")
    submit.add_argument("--json", action="store_true")
    learn = apply_commands.add_parser("learn", help="Save what you typed on the open page for questions ApplyPath did not know")
    learn.add_argument("job_id", type=int)
    learn.add_argument("--approve", action="store_true", help="Approve these answers for exact-match reuse right away")
    learn.add_argument("--json", action="store_true")
    link = apply_commands.add_parser("link", help="Set the direct application page (company site) for a role; empty to remove")
    link.add_argument("job_id", type=int)
    link.add_argument("url", nargs="?", default="")
    posting_note = apply_commands.add_parser("posting-note", help="Add the scraped job posting to the role's Reactive Resume notes (for roles marked applied earlier)")
    posting_note.add_argument("job_ids", type=int, nargs="+")
    reset = apply_commands.add_parser("not-submitted", help="An uncertain submission did not go through: put the role back in Apply now")
    reset.add_argument("job_id", type=int)

    drafts = commands.add_parser("drafts", help="Claude draft queue for tailored CVs and motivation letters")
    draft_commands = drafts.add_subparsers(dest="action", required=True)
    draft_commands.add_parser("run", help="Process queued drafts now, one job after another, in this terminal")
    draft_commands.add_parser("status", help="Show the draft queue")

    writing = commands.add_parser("writing", help="Make AI-written text read human (Humanizer) and check drafts")
    writing_commands = writing.add_subparsers(dest="action", required=True)
    w_check = writing_commands.add_parser("check", help="List AI-writing patterns in a text file (local, no Claude)")
    w_check.add_argument("file", type=Path)
    w_check.add_argument("--kind", choices=["letter", "resume", "answer", "message", "text"], default="letter")
    w_check.add_argument("--language", default="")
    w_check.add_argument("--json", action="store_true")
    w_human = writing_commands.add_parser("humanize", help="Rewrite a text file with the Humanizer skill via Claude (facts are checked)")
    w_human.add_argument("file", type=Path)
    w_human.add_argument("--kind", choices=["letter", "resume", "answer", "message", "text"], default="letter")
    w_human.add_argument("--language", default="")
    w_human.add_argument("--in-place", action="store_true", help="Overwrite the file (a .before-humanize copy is kept)")
    w_review = writing_commands.add_parser("review", help="Run the reviewer and humanizer again on a role's latest drafts")
    w_review.add_argument("job_id", type=int)

    doctor = commands.add_parser("doctor", help="Check Python env, browser support, .env, Reactive Resume, the Cloud Worker and Claude Code (secrets are never printed)")
    doctor.add_argument("--job", type=int, help="Also check whether this job can be applied to now")
    doctor.add_argument("--retry-sync", action="store_true", help="With --job: re-send that one job record to your private Supabase (idempotent upsert)")
    doctor.add_argument("--skip-network", action="store_true", help="Only run local checks")

    interview = commands.add_parser("interview", help="Interview question bank: import questions you were asked, list them")
    interview_commands = interview.add_subparsers(dest="action", required=True)
    interview_import = interview_commands.add_parser("import", help="Import a list of interview questions (numbered headings set the category); duplicates are merged")
    interview_import.add_argument("file", type=Path)
    interview_import.add_argument("--source", default="Asked in a past interview")
    interview_import.add_argument("--with-common", action="store_true", help="Also add ApplyPath's common questions (deduplicated)")
    interview_commands.add_parser("list", help="List the questions in your bank by category")

    claude = commands.add_parser("claude", help="Claude usage information")
    claude_commands = claude.add_subparsers(dest="action", required=True)
    claude_commands.add_parser("usage", help="Show today's Claude usage, the current session and its reset time")
    return parser


def _writing(args) -> int:
    import json as _json

    from application_autopilot import humanizer

    if args.action == "review":
        from application_autopilot.application_review import finish_drafts
        from application_autopilot.draft_queue import latest_drafts
        from application_autopilot.posting_integrity import clean_posting_text

        directory = database_path(args.data_dir).parent
        drafts = latest_drafts(args.job_id, directory)
        if not drafts:
            print(f"Job {args.job_id} has no drafts yet.")
            return 1
        connection = connect(args.data_dir)
        try:
            row, _ = get_job(connection, args.job_id)
        finally:
            connection.close()
        language = "German" if drafts.get("resume_md") and drafts["resume_md"].name.startswith("Lebenslauf_") else "English"
        quality = finish_drafts(drafts["workspace"], resume_md=drafts.get("resume_md"), letter_md=drafts.get("letter_md"), language=language,
                                posting=clean_posting_text(dict(row)) if row else "", directory=directory)
        for line in quality.get("steps", []) + quality.get("problems", []):
            print(f"- {line}")
        print(f"Report: {drafts['workspace'] / 'drafts' / 'review.md'}")
        return 0
    text = args.file.read_text(encoding="utf-8")
    if args.action == "check":
        result = humanizer.scan(text, kind=args.kind, language=args.language)
        print(_json.dumps(result, ensure_ascii=False, indent=2) if args.json else humanizer.report_markdown(result))
        return 0 if result["verdict"] != "rewrite" else 2
    try:
        result = humanizer.humanize(text, kind=args.kind, language=args.language)
    except humanizer.HumanizeError as exc:
        print(exc)
        return 1
    if args.in_place and result["changed"]:
        backup = args.file.with_suffix(args.file.suffix + ".before-humanize")
        if not backup.exists():
            backup.write_text(text, encoding="utf-8")
        args.file.write_text(result["text"], encoding="utf-8")
        print(f"Rewritten in place ({result['before']['strong']} → {result['after']['strong']} strong tells). Original kept at {backup}.")
    else:
        print(result["text"])
    return 0


def _apply_queue(job_ids: list[int], data_dir) -> int:
    """Run the normal one-job application flow for each role in order.

    Every role keeps its own APPLY / SUBMIT confirmations. Between roles you can
    continue, skip the next one, or stop.
    """
    from application_autopilot.draft_queue import ensure_named_documents

    directory = database_path(data_dir).parent
    total = len(job_ids)
    results: list[tuple[int, str]] = []
    for position, job_id in enumerate(job_ids, start=1):
        connection = connect(data_dir)
        try:
            job, _ = get_job(connection, job_id)
        finally:
            connection.close()
        if not job:
            print(f"\nJob {job_id} was not found; skipping it.")
            results.append((job_id, "not found"))
            continue
        documents = ensure_named_documents(dict(job), directory)
        print("\n" + "=" * 72)
        print(f"Application {position} of {total}: job {job_id} · {job['title']} @ {job['company']}")
        if not documents["resume"]:
            print("No reviewed resume PDF is saved for this role; skipping it. Approve its drafts in Application desk first.")
            results.append((job_id, "skipped: no reviewed PDFs"))
            continue
        print(f"Resume: {documents['resume'].name}" + (f" · Letter: {documents['letter'].name}" if documents["letter"] else " · no letter"))
        if position > 1:
            answer = input(f"Press Return to start job {job_id}, type SKIP to skip it, or STOP to end the queue: ").strip().upper()
            if answer == "STOP":
                results.append((job_id, "stopped"))
                break
            if answer == "SKIP":
                results.append((job_id, "skipped"))
                continue
        try:
            code = start_application(job_id, None, None, data_dir, resume_pdf_path=documents["resume"], letter_pdf_path=documents["letter"])
            results.append((job_id, "finished" if code == 0 else f"ended with code {code}"))
        except KeyboardInterrupt:
            results.append((job_id, "stopped"))
            break
        except Exception as exc:  # record the error and continue with the next role
            print(f"Job {job_id} ended with an error: {exc}")
            results.append((job_id, f"error: {exc}"))
            try:
                from application_autopilot.apply_session import set_progress

                set_progress(job_id, "error", str(exc)[:500], directory)
            except Exception:
                pass
    print("\nQueue summary:")
    for job_id, outcome in results:
        print(f"- job {job_id}: {outcome}")
    return 0


def _drafts(args: argparse.Namespace) -> int:
    from application_autopilot.draft_queue import load_queue, run_worker

    directory = database_path(args.data_dir).parent
    if args.action == "run":
        processed = run_worker(directory)
        print(f"Processed {processed} draft(s).")
        return 0
    state = load_queue(directory)
    if state.get("paused"):
        print(f"Paused: {state.get('pause_reason')}")
    for item in state["items"]:
        print(f"{item['status']:>16}  job {item['job_id']}: {item['title']} @ {item['company']}  {item.get('error', '')}")
    return 0


def _claude_usage(args: argparse.Namespace) -> int:
    from datetime import datetime

    from application_autopilot.claude_usage import usage_summary

    summary = usage_summary(directory=database_path(args.data_dir).parent)
    today, session = summary["today"], summary["session"]
    print(f"Today: {today['tokens']:,} tokens · {today['requests']} request(s) · {today['autopilot_calls']} by ApplyPath")
    if session.get("resets_at"):
        reset = datetime.fromtimestamp(session["resets_at"]).strftime("%H:%M")
        percent = session.get("used_percentage")
        source = "exact" if session["source"] == "claude_code" else "estimate"
        print(f"Current session ({source}): {'' if percent is None else f'{percent}% · '}resets {reset}")
    else:
        print("Current session: no requests in the last five hours")
    if summary.get("weekly"):
        print(f"Week: {summary['weekly']['used_percentage']}% · resets {datetime.fromtimestamp(summary['weekly']['resets_at']).strftime('%a %H:%M')}")
    return 0


def _application_profile(args: argparse.Namespace) -> int:
    data_dir = database_path(args.data_dir).parent
    path = profile_path(data_dir)
    fields = load_application_profile(data_dir)
    if args.mode == "show":
        print(f"Private profile file: {path}")
        for key, label in PROFILE_FIELDS:
            print(f"{'Set' if fields.get(key) else 'Missing':<8} {label}")
        print("Values are not displayed. This profile stays local and is never sent to job boards or Supabase.")
        return 0

    print("Enter only contact details you want prefilled into employer forms. Fields are saved locally with private file permissions.")
    print("Press Enter to keep an existing value. Type CLEAR to remove it. Do not add salary, work-authorization, or legal-declaration answers here.")
    updated = dict(fields)
    for key, label in PROFILE_FIELDS:
        state = "already set" if fields.get(key) else "not set"
        value = input(f"{label} ({state}): ").strip()
        if value.casefold() == "clear":
            updated.pop(key, None)
        elif value:
            updated[key] = value
    path = save_application_profile(updated, data_dir)
    print(f"Private application profile saved: {path}")
    print("Run `application-autopilot apply profile show` to review field coverage without revealing values.")
    return 0


def _print_jobs(rows: list[sqlite3.Row]) -> None:
    if not rows:
        print("No jobs found.")
        return
    print(f"{'ID':>4}  {'STATUS':<20} {'COMPANY':<24} {'TITLE':<42} LOCATION")
    for row in rows:
        company = row["company"].replace("\n", " ")[:24]
        title = row["title"].replace("\n", " ")[:42]
        location = row["location"].replace("\n", " ")
        print(f"{row['id']:>4}  {row['status']:<20} {company:<24} {title:<42} {location}")


def _print_resumes(items: list[dict]) -> None:
    if not items:
        print("No resumes found.")
        return
    print(f"{'DOCUMENT ID':<38} {'NAME':<48} {'PRIMARY':<8} {'UPDATED':<25} TAGS")
    for item in items:
        resume_id = str(item.get("id") or "")
        name = str(item.get("name") or "")[:48]
        primary = "yes" if item.get("isPrimary") else ""
        updated = str(item.get("updatedAt") or "")[:25]
        tags = ", ".join(str(tag) for tag in item.get("tags", []) if tag)
        print(f"{resume_id:<38} {name:<48} {primary:<8} {updated:<25} {tags}")


def _print_letters(items: list[dict]) -> None:
    if not items:
        print("No cover letters found.")
        return
    print(f"{'DOCUMENT ID':<38} {'NAME':<48} {'COMPANY':<30} {'UPDATED':<25}")
    for item in items:
        letter_id = str(item.get("id") or "")
        name = str(item.get("name") or "")[:48]
        company = str(item.get("recipientCompany") or "")[:30]
        updated = str(item.get("updatedAt") or "")[:25]
        print(f"{letter_id:<38} {name:<48} {company:<30} {updated}")


def _ingest(connection: sqlite3.Connection, records: list[dict], source_name: str) -> int:
    created = updated = 0
    with connection:
        for record in records:
            _, is_new = upsert_job(connection, record)
            created += int(is_new)
            updated += int(not is_new)
    print(f"{source_name}: {created} new, {updated} refreshed, {len(records)} imported.")
    return 0


def _hiringcafe_searches() -> list[dict]:
    from importlib.resources import files

    try:
        data = json.loads(files("application_autopilot").joinpath("hiringcafe_searches.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise ValueError("Configured HiringCafe searches could not be loaded.") from None
    searches = data.get("searches") if isinstance(data, dict) else None
    if not isinstance(searches, list):
        raise ValueError("Configured HiringCafe searches have an invalid format.")
    return [item for item in searches if isinstance(item, dict) and item.get("name") and item.get("query")]


def _greenhouse_searches() -> list[dict]:
    from importlib.resources import files

    try:
        data = json.loads(files("application_autopilot").joinpath("greenhouse_searches.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise ValueError("Configured MyGreenhouse searches could not be loaded.") from None
    searches = data.get("searches") if isinstance(data, dict) else None
    if not isinstance(searches, list):
        raise ValueError("Configured MyGreenhouse searches have an invalid format.")
    return [item for item in searches if isinstance(item, dict) and item.get("name") and item.get("url")]


def _job_search_config() -> dict:
    from importlib.resources import files

    try:
        data = json.loads(files("application_autopilot").joinpath("job_search_config.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise ValueError("Job search settings could not be loaded.") from None
    if not isinstance(data, dict) or not isinstance(data.get("platforms"), list):
        raise ValueError("Job search settings have an invalid format.")
    return data


def _platform_search_url(platform: dict, keyword: str, region: str, location: str = "") -> str:
    """Create a search URL only for portals with stable, user-facing search parameters."""
    mode = platform.get("url_mode")
    search_term = keyword.strip()
    remote_scope = region in {"region_remote", "worldwide_remote"}
    if remote_scope and mode in {"indeed", "xing"}:
        search_term = f"{search_term} remote"
    if mode == "indeed":
        params = {"q": search_term}
        if location.strip():
            params["l"] = location.strip()
        return f"{platform['url']}jobs?{urlencode(params)}"
    if mode == "linkedin":
        params = {"keywords": search_term}
        if location.strip():
            params["location"] = location.strip()
        if remote_scope:
            params["f_WT"] = "2"
        return f"{platform['url']}jobs/search/?{urlencode(params)}"
    if mode == "stepstone":
        slug = quote("-".join(search_term.lower().split()), safe="-")
        params = {"where": location.strip()} if location.strip() else {}
        return f"{platform['url']}jobs/{slug}" + ("?" + urlencode(params) if params else "")
    if mode == "xing":
        params = {"keywords": search_term}
        if location.strip():
            params["location"] = location.strip()
        return f"{platform['url']}jobs/search?{urlencode(params)}"
    if mode == "mygreenhouse":
        params: list[tuple[str, str]] = [("query", search_term), ("date_posted", "past_five_days")]
        if location.strip():
            params.append(("location", location.strip()))
        if remote_scope:
            params.append(("work_type[]", "remote"))
        return f"{platform['url']}jobs/search?{urlencode(params)}"
    return str(platform["url"])


def _print_platforms() -> None:
    data = _job_search_config()
    platforms_by_id = {platform.get("id"): platform for platform in data["platforms"]}
    for route in data.get("routing", []):
        names = [platforms_by_id[platform_id]["name"] for platform_id in route.get("platforms", []) if platform_id in platforms_by_id]
        print(f"{route['category']}: {', '.join(names)}")
    print("\nPlatforms:")
    for platform in data["platforms"]:
        print(f"- {platform['name']}: {platform['url']}")
        if platform.get("notes"):
            print(f"  {platform['notes']}")
    print("\nThese are manual search portals. Search results are not scraped or saved automatically.")


def _print_search_links(keyword: str, region: str, category: str | None = None, location: str = "") -> None:
    data = _job_search_config()
    scope = next((item for item in data.get("scopes", []) if item.get("id") == region), None)
    if scope is None:
        raise ValueError(f"Unknown region '{region}'.")
    selected_platform_ids: list[str] | None = None
    if category:
        route = next((item for item in data.get("routing", []) if item.get("category", "").casefold() == category.casefold()), None)
        if route is None:
            choices = "; ".join(item.get("category", "") for item in data.get("routing", []))
            raise ValueError(f"Unknown category '{category}'. Available categories: {choices}.")
        selected_platform_ids = route.get("platforms", [])
    print(f"Search term: {keyword.strip()}")
    print(f"Location/work arrangement: {scope['label']} — {scope['instructions']}")
    if location.strip():
        print(f"Location sent to sources: {location.strip()}")
    if selected_platform_ids is None:
        platforms = data["platforms"]
    else:
        platforms_by_id = {platform.get("id"): platform for platform in data["platforms"]}
        platforms = [platforms_by_id[platform_id] for platform_id in selected_platform_ids if platform_id in platforms_by_id]
    for platform in platforms:
        print(f"- {platform['name']}: {_platform_search_url(platform, keyword, region, location)}")
        if platform.get("notes"):
            print(f"  {platform['notes']}")
    print("Apply any additional location, remote, language, and date filters on the platform. Review eligibility in each listing.")


def _resolve_hiringcafe_query(query_or_name: str) -> str:
    for search in _hiringcafe_searches():
        if str(search["name"]).casefold() == query_or_name.strip().casefold():
            return str(search["query"])
    return query_or_name.strip()


def _display_hiringcafe_results(results: list[dict], query: str) -> None:
    def clean(value: object) -> str:
        printable = "".join(char if char.isprintable() else " " for char in str(value))
        return " ".join(printable.split())

    print(f"HiringCafe search: {clean(query)} ({len(results)} result(s))")
    if not results:
        return
    for item in results:
        job_id = clean(item.get("id") or "")
        title = clean(item.get("title") or "")
        company = clean(item.get("company") or "")
        location = clean(item.get("location") or "") or "Location not listed"
        posted = clean(item.get("datePosted") or "")
        workplace = clean(item.get("workplaceType") or "")
        print(f"- {title} — {company} | {location} | {workplace or 'workplace not listed'} | {posted or 'date not listed'} | ID: {job_id}")
    print("Import a chosen result with: application-autopilot jobs hiringcafe-import JOB_ID --query SEARCH_NAME")


def _run(args: argparse.Namespace) -> int:
    if args.group == "apply":
        if args.action == "profile":
            return _application_profile(args)
        if args.action == "start":
            return start_application(
                args.job_id,
                args.resume_id,
                args.letter_id,
                args.data_dir,
                resume_pdf_path=args.resume_pdf,
                letter_pdf_path=args.letter_pdf,
            )
        if args.action == "queue":
            return _apply_queue(args.job_ids, args.data_dir)
        if args.action in {"autofill", "learn", "ai-check", "next", "submit"}:
            import json as _json

            from application_autopilot.quick_fill import (QuickFillError, ai_check_open_tab, autofill_open_tab, learn_open_tab, next_open_tab,
                                                          submit_open_tab)

            try:
                if args.action == "submit" and args.confirm != f"SUBMIT {args.job_id}":
                    result = {"error": f"Not submitted. Review the form, then confirm with --confirm \"SUBMIT {args.job_id}\"."}
                elif args.action == "submit":
                    result = submit_open_tab(args.job_id, args.data_dir, answers_sent=args.answers_sent)
                elif args.action == "next":
                    result = next_open_tab(args.job_id, args.data_dir)
                elif args.action == "autofill":
                    result = autofill_open_tab(args.job_id, args.data_dir)
                elif args.action == "ai-check":
                    result = ai_check_open_tab(args.job_id, args.data_dir)
                else:
                    result = learn_open_tab(args.job_id, args.data_dir, approve=args.approve)
            except QuickFillError as exc:
                result = {"error": str(exc)}
            if args.json:
                print(_json.dumps(result, ensure_ascii=False, default=str))
            elif result.get("error"):
                print(result["error"])
            elif args.action in {"ai-check", "next", "submit"}:
                print(f"{result['site']} · {result.get('tab', '')}")
                print("\n".join(result["lines"]))
            elif args.action == "autofill":
                print(f"{result['site']} · {result['tab']}")
                print("\n".join(result["lines"]) or "Nothing new to fill.")
            else:
                print(f"Saved {len(result['saved'])} answer(s) from {result['site']}" + (" (approved for reuse)." if result["approved"] else " for review in Answer library."))
            return 1 if result.get("error") else 0
        if args.action == "link":
            from application_autopilot.apply_queue import save_link

            saved = save_link(args.job_id, args.url, database_path(args.data_dir).parent)
            print(f"Job {args.job_id} opens {saved}" if saved else f"Job {args.job_id} opens its posting again.")
            return 0
        if args.action == "posting-note":
            from application_autopilot.tracking import add_posting_note

            failures = 0
            for job_id in args.job_ids:
                try:
                    outcome = add_posting_note(job_id, data_dir=args.data_dir)
                    print(f"Job {job_id}: " + ("posting added to the Reactive Resume notes." if outcome == "added" else "Reactive Resume did not keep the note."))
                    failures += outcome != "added"
                except Exception as exc:  # noqa: BLE001
                    print(f"Job {job_id}: {exc}")
                    failures += 1
            return 1 if failures else 0
        if args.action == "not-submitted":
            from application_autopilot.tracking import reset_uncertain

            reset_uncertain(args.job_id, data_dir=args.data_dir)
            print(f"Job {args.job_id} is back in Apply now.")
            return 0
        if args.action == "mark-applied":
            from application_autopilot.tracking import mark_applied

            result = mark_applied(args.job_id, reference=args.reference, notes=args.notes, applied_on=args.date,
                                  data_dir=args.data_dir, answers_sent=args.answers_sent)
            for step in result["steps"]:
                print(f"✓ {step}")
            for warning in result["warnings"]:
                print(f"! {warning}")
            return 0
        if args.action == "sync":
            return sync_confirmed_application(args.job_id, args.data_dir, answers_sent=args.answers_sent)
        if args.action == "confirm":
            return confirm_application(args.job_id, args.reference, args.data_dir, answers_sent=args.answers_sent)
        raise ValueError("Unknown application command.")

    if args.group == "doctor":
        from application_autopilot.doctor import run_doctor

        if args.retry_sync and args.job is None:
            raise ValueError("--retry-sync needs --job JOB_ID.")
        return run_doctor(args.job, args.retry_sync, args.data_dir, args.skip_network)
    if args.group == "drafts":
        return _drafts(args)
    if args.group == "writing":
        return _writing(args)
    if args.group == "interview":
        from application_autopilot import interview_bank

        directory = database_path(args.data_dir).parent
        if args.action == "import":
            result = interview_bank.import_text(args.file.read_text(encoding="utf-8"), source=args.source, directory=directory)
            seeded = interview_bank.seed_common_questions(directory) if args.with_common else 0
            print(f"Added {result['added']} question(s), merged {result['merged']} duplicate(s)" + (f", added {seeded} common question(s)" if args.with_common else "")
                  + f". {len(interview_bank.load_bank(directory))} in your bank.")
            return 0
        items = interview_bank.load_bank(directory)
        for category in interview_bank.CATEGORIES:
            chosen = [item for item in items if item.get("category") == category]
            if chosen:
                print(f"\n{category} ({len(chosen)})")
                for item in chosen:
                    print(("  ✓ " if item.get("my_answer") else "  · ") + item["question"])
        return 0
    if args.group == "claude":
        return _claude_usage(args)

    if args.group == "rx" and args.action in {"pull", "schedule"}:
        import json as _json

        from application_autopilot import tracker_pull

        directory = database_path(args.data_dir).parent
        if args.action == "schedule":
            if args.mode == "install":
                status = tracker_pull.install_schedule(Path.cwd(), directory, every_hours=args.hours)
            elif args.mode == "remove":
                status = tracker_pull.remove_schedule()
            else:
                status = tracker_pull.schedule_status()
            print(f"Background sync: every {status['every_hours']} h ({status['path']})" if status["installed"] else "Background sync: not installed")
            return 0
        result = tracker_pull.pull(directory)
        if args.json:
            print(_json.dumps(result, ensure_ascii=False, default=str))
        else:
            print(f"{result['at']} · checked {result['checked']} · matched {result['matched']} · {len(result['changes'])} change(s)"
                  + (f" · error: {result['error']}" if result.get("error") else ""))
            for item in result["changes"]:
                print(f"- #{item['job_id']} {item['title']} @ {item['company']}: {item['change']}")
        return 0 if result.get("ok") else 1

    if args.group == "rx":
        client = RxResumeClient.from_environment()
        if args.action == "resumes":
            _print_resumes(client.list_resumes())
            return 0
        if args.action == "letters":
            _print_letters(client.list_cover_letters())
            return 0
        if args.action in {"archive-resume", "archive-letter"}:
            document_type = "resume" if args.action == "archive-resume" else "cover-letter"
            if document_type == "resume":
                exported = client.export_resume(args.document_id, args.format)
            else:
                exported = client.export_cover_letter(args.document_id, args.format)
            output_path, digest = archive_export(
                exported, document_type, args.document_id, args.format, database_path(args.data_dir).parent
            )
            print(f"Archived {document_type} {args.document_id} as {args.format}: {output_path}")
            print(f"SHA-256: {digest}")
            return 0
        raise ValueError("Unknown Reactive Resume command.")

    if args.group == "cloud":
        result = sync_local_jobs(args.data_dir)
        print(f"Cloud sync complete: {result['jobs_synced']} jobs and {result['sources_synced']} source records.")
        return 0

    if args.group == "jobs" and args.action == "hiringcafe-searches":
        for search in _hiringcafe_searches():
            print(f"{search['name']}: {search['query']} — {search['url']} (portal link; choose the location filter there)")
        print("For a scoped read-only search, use jobs hiringcafe-search KEYWORD --region local|country|region_remote|worldwide_remote and add --location when needed.")
        return 0
    if args.group == "jobs" and args.action == "platforms":
        _print_platforms()
        return 0
    if args.group == "jobs" and args.action == "search-keywords":
        data = _job_search_config()
        for keyword in data.get("keywords", []):
            print(keyword)
        print("Edit src/application_autopilot/job_search_config.json to add or remove terms.")
        return 0
    if args.group == "jobs" and args.action == "search-links":
        _print_search_links(args.keyword, args.region, args.category, args.location)
        return 0
    if args.group == "jobs" and args.action == "greenhouse-searches":
        for search in _greenhouse_searches():
            print(f"{search['name']}: {search['url']}")
        return 0
    if args.group == "jobs" and args.action == "hiringcafe-search":
        query = _resolve_hiringcafe_query(args.query)
        results = hiringcafe_search_jobs(query, args.limit, args.region, args.location)
        _display_hiringcafe_results(results, f"{query} | {args.region}")
        return 0

    connection = connect(args.data_dir)
    try:
        if args.action == "ingest-greenhouse":
            return _ingest(connection, greenhouse_jobs(args.board_token, args.company), "Greenhouse")
        if args.action == "ingest-lever":
            return _ingest(connection, lever_jobs(args.site_slug, args.company), "Lever")
        if args.action == "hiringcafe-import":
            query = _resolve_hiringcafe_query(args.query) if args.query else ""
            job = hiringcafe_job_details(args.job_id)
            return _ingest(connection, [hiringcafe_job_record(job, query)], "HiringCafe")
        if args.action == "add":
            text = args.description.strip()
            record = {
                "source": "manual",
                "source_key": args.url.strip(),
                "company": args.company,
                "title": args.title,
                "location": args.location,
                "url": args.url,
                "description_text": text,
                "source_payload": {"description_text": text},
            }
            with connection:
                job_id, is_new = upsert_job(connection, record)
            print(f"Job {job_id} {'saved' if is_new else 'refreshed'}.")
            return 0
        if args.action == "list":
            if args.limit < 1 or args.limit > 500:
                raise ValueError("--limit must be between 1 and 500.")
            _print_jobs(list_jobs(connection, args.status, args.limit))
            return 0
        if args.action == "show":
            job, sources = get_job(connection, args.job_id)
            if job is None:
                print(f"Job {args.job_id} not found.", file=sys.stderr)
                return 1
            print(f"{job['title']} — {job['company']} (#{job['id']})")
            print(f"Status: {job['status']}")
            print(f"Location: {job['location'] or 'not listed'}")
            print(f"Workplace: {job['workplace_type'] or 'not listed'}")
            print(f"Employment: {job['employment_type'] or 'not listed'}")
            print(f"Published: {job['published_at'] or 'not listed'}")
            print(f"URL: {job['url']}")
            print(f"Sources: {', '.join(source['source'] for source in sources) or 'manual'}")
            if job["submission_evidence"]:
                print(f"Submission evidence reference: {job['submission_evidence']}")
            print("\nDescription:\n" + (job["description_text"] or "No description saved."))
            return 0
        if args.action == "status":
            with connection:
                found = update_status(connection, args.job_id, args.status, args.evidence)
            if not found:
                print(f"Job {args.job_id} not found.", file=sys.stderr)
                return 1
            print(f"Job {args.job_id} moved to {args.status}.")
            return 0
        raise ValueError("Unknown job command.")
    finally:
        connection.close()


def _use_utf8_output() -> None:
    """Print in UTF-8 even when Windows gives a legacy code page (cp1252) to pipes.

    Without this, the first non-Latin-1 character in the output (such as "●") made every command
    fail on Windows with "'charmap' codec can't encode character".
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass  # replaced by a test or an object without reconfigure: leave it as is


def main() -> int:
    _use_utf8_output()
    try:
        load_local_environment()
        args = _parser().parse_args()
        return _run(args)
    except (
        OSError,
        sqlite3.Error,
        SourceError,
        RxResumeError,
        RxResumeApplicationError,
        ApplicationProfileError,
        BrowserApplyError,
        CloudSyncError,
        ValueError,
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
