"""Application desk: prepare and track the application for one chosen job."""

from __future__ import annotations

import html as html_lib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import streamlit as st

from application_autopilot import web_pages
from application_autopilot.agent_access import claude_code_path, open_claude_brief_terminal
from application_autopilot.application_answers import load_answer_catalog, matching_answer, save_pending_question
from application_autopilot.application_preparation import (
    build_application_brief,
    latest_unanswered_questions_file,
    load_unanswered_questions,
    save_prepared_pdf,
)
from application_autopilot.application_profile import PROFILE_FIELDS, load_application_profile, profile_path
from application_autopilot.browser_apply import browser_support_status
from application_autopilot.db import database_path
from application_autopilot.language_detection import detect_job_language
from application_autopilot.matching import load_candidate_evidence
from application_autopilot.web_common import (
    PROJECT_ROOT,
    STATUS_LABELS,
    _candidate_profile_path,
    _load_local_settings,
    _navigate,
    _save_setting_changes,
)
from application_autopilot.web_jobs import _early_reapply_prompt
from application_autopilot.web_search import _search_keywords


def _application_desk_tab(jobs: list[dict]) -> None:
    st.caption("Choose one shortlisted role. Hirondesk opens the employer site in a visible browser, fills only your confirmed contact details, "
               "uploads the PDFs you choose and waits for your final review. You press Submit yourself.")
    jobs = [job for job in jobs if job.get("status") not in {"rejected", "not_interested", "closed"}]
    data_dir = database_path().parent
    profile = load_application_profile(data_dir)
    profile_ready = bool(profile.get("email") and (profile.get("full_name") or (profile.get("first_name") and profile.get("last_name"))))
    if not jobs:
        st.info("There are no active positions ready for application preparation. Rejected and closed roles remain visible in Job overview and on the Application desk board (Outcomes).")
        # Contact details don't depend on a job: keep them editable before the first role is saved.
        with st.expander("Contact details for application forms · review, edit or add", expanded=not profile_ready):
            web_pages.contact_details_editor(data_dir)
        return
    contact_count = sum(bool(profile.get(key)) for key, _ in PROFILE_FIELDS)
    setup, documents, browser, tracker = st.columns(4)
    with setup:
        with st.container(border=True):
            st.markdown("#### 1 · Contact profile")
            st.metric("Fields saved", f"{contact_count}/{len(PROFILE_FIELDS)}")
            st.success("Ready" if profile_ready else "Needs your details")
            st.caption("Private to this computer. Values are never sent to the cloud.")
    with documents:
        with st.container(border=True):
            st.markdown("#### 2 · Documents")
            st.markdown("**Reactive Resume**")
            st.caption("Choose the resume and optional motivation letter by ID from its inventory.")
            web_pages.command_block(SimpleNamespace(project_root=PROJECT_ROOT), "application-autopilot rx resumes\napplication-autopilot rx letters", key="desk_rx_inventory", interactive=False, title="Reactive Resume documents", compact=True)
    browser_status = browser_support_status()
    with browser:
        with st.container(border=True):
            st.markdown("#### 3 · Employer form")
            if browser_status["available"]:
                st.success(str(browser_status["label"]))
            else:
                st.warning(str(browser_status["label"]))
            st.caption(str(browser_status["detail"]))
            st.caption("A visible browser opens. Sign-in, unusual questions and legal answers stay under your control; a clear Apply button is shown for your confirmation.")
    with tracker:
        with st.container(border=True):
            st.markdown("#### 4 · Application record")
            st.markdown("**Reactive Resume + local audit**")
            st.caption("Only a clear employer confirmation moves the tracker to Applied. Uncertain results are held for review.")

    with st.expander("Contact details for application forms · review, edit or add", expanded=not profile_ready):
        web_pages.contact_details_editor(data_dir)

    with st.expander("Set up the one-time pieces", expanded=not profile_ready or not browser_status["available"]):
        st.markdown(
            "1. Add your name, email and any contact links you want reused under **Contact details for application forms** above (or run `hirondesk apply profile setup` in Terminal).\n"
            "2. From the Hirondesk folder, run `./install.sh` once to install browser support. If the browser status above says macOS 13 has no supported browser, install Google Chrome or update macOS, then restart Hirondesk.\n"
            "3. Run `application-autopilot rx resumes` and `application-autopilot rx letters`. Copy the ID of the exact documents you want to send.\n"
            "4. Select one job card below. Use the command shown for that job. The command asks for confirmation before it syncs that posting, prepares documents or opens the employer page."
        )
        st.caption(f"Private contact profile: {profile_path(data_dir)}. A separate local browser profile stores sign-in cookies; use it only on a trusted computer.")

    eligible = [job for job in jobs if job.get("status") in {"shortlisted", "preparing", "ready_for_review", "submitted_verified"} and str(job.get("url") or "").strip()]
    linkless_eligible = [job for job in jobs if job.get("status") in {"shortlisted", "preparing", "ready_for_review", "submitted_verified"} and not str(job.get("url") or "").strip()]
    desk_ctx_batch = SimpleNamespace(project_root=PROJECT_ROOT, navigate=_navigate, search_keywords=_search_keywords, status_labels=STATUS_LABELS)
    desk_mode = st.radio(
        "How do you want to prepare?",
        ["Claude Code batch · draft several roles", "One role in detail"],
        horizontal=True,
        key="desk_mode",
    )
    if desk_mode.startswith("Claude Code batch"):
        web_pages.desk_batch(desk_ctx_batch, jobs)
        return
    st.markdown("### Choose one role to prepare")
    st.caption("The six-month reapply rule is checked before the employer page opens. A role with an uncertain prior submission stays locked until you resolve it.")
    if linkless_eligible:
        st.info(f"{len(linkless_eligible)} historical role(s) have no original posting URL. They are excluded here until a real employer link is attached in Applications & insights.")
    if not eligible:
        st.info("Shortlist a role in Rank & shortlist or move it to Preparing on the Board tab. It will appear here.")
        st.button("Open your permanent answer library", on_click=_navigate, args=("Answer library",), key="application_desk_open_answer_library_empty")
        return

    selected_ids = [int(job["id"]) for job in eligible if st.session_state.get(f"application_desk_job_{int(job['id'])}", False)]
    picked = []
    for job in eligible:
        job_id = int(job["id"])
        already_selected = st.session_state.get(f"application_desk_job_{job_id}", False)
        other_selected = bool(selected_ids and job_id not in selected_ids)
        with st.container(border=True):
            check, detail, action = st.columns([0.12, 0.72, 0.16])
            selected = check.checkbox(
                "Select",
                key=f"application_desk_job_{job_id}",
                label_visibility="collapsed",
                disabled=other_selected and not already_selected,
            )
            if selected:
                picked.append(job)
            detail.markdown(f"**{html_lib.escape(str(job.get('title') or 'Untitled role'))}**")
            detail.write(f"{html_lib.escape(str(job.get('company') or 'Company not listed'))} · {html_lib.escape(str(job.get('location') or 'Location not listed'))}")
            detail.caption(f"{STATUS_LABELS.get(str(job.get('status') or ''), str(job.get('status') or ''))} · Job #{job_id}")
            detail.markdown(web_pages.readiness_pill(web_pages.readiness_for(job)), unsafe_allow_html=True)
            if job.get("url"):
                action.link_button("Open posting", str(job["url"]), width="stretch")

    if len(picked) > 1:
        st.error("Choose one role for an application session.")
        return
    if not picked:
        st.caption("Select one card to see the exact command for that role.")
        return

    job = picked[0]
    job_id = int(job["id"])
    desk_ctx = SimpleNamespace(project_root=PROJECT_ROOT, search_keywords=_search_keywords)
    _early_reapply_prompt(job, "desk")
    web_pages.desk_integrity_and_rank(desk_ctx, job)
    st.markdown("### Prepare with AI")
    st.caption("Generate a private job-specific brief first. The brief includes the posting and only your approved Answer library entries for this language. Any uncovered application question must be recorded for review before the application can proceed.")
    local_settings = _load_local_settings()
    workflow_options = ["Any AI service · download and upload the brief", "Claude Code · isolated job workspace"]
    saved_workflow = str(local_settings.get("ai_workflow") or local_settings.get("claude_workflow") or workflow_options[0])
    if saved_workflow.startswith("Claude Desktop"):
        saved_workflow = workflow_options[0]
    workflow_index = workflow_options.index(saved_workflow) if saved_workflow in workflow_options else 0
    selected_workflow = st.radio(
        "How do you want to use an AI assistant?", workflow_options, index=workflow_index, horizontal=True, key="ai_workflow_choice",
        on_change=lambda: _save_setting_changes(ai_workflow=st.session_state["ai_workflow_choice"]),
    )
    language_detection = detect_job_language(job)
    detected_language = str(language_detection["language"])
    confidence_note = "strong wording signals" if language_detection["confidence"] == "high" else "limited wording signals"
    st.caption(f"Detected posting language: **{detected_language}** ({confidence_note}). Documents and answer translation default to this language.")
    language_choice = st.radio(
        "Application language",
        ["Automatic", "English", "German"],
        index=0,
        horizontal=True,
        key=f"application_language_choice_{job_id}",
        help="Automatic follows the posting language. Choose English or German to override it for this role.",
    )
    document_language = detected_language if language_choice == "Automatic" else language_choice
    angle_choice = web_pages.desk_angle_selector(SimpleNamespace(project_root=PROJECT_ROOT, navigate=_navigate), job, document_language)
    evidence = load_candidate_evidence(PROJECT_ROOT)
    profile_file = _candidate_profile_path()
    try:
        candidate_source = json.loads(profile_file.read_text(encoding="utf-8"))
        master_reference = candidate_source.get("sources", {}).get("master_resume", {}).get("path")
        resume_reference = Path(str(master_reference)).expanduser() if master_reference else None
        data_root = database_path().parent.resolve()
        candidates = ([resume_reference] if resume_reference and resume_reference.is_absolute()
                      else [data_root / resume_reference, PROJECT_ROOT / resume_reference] if resume_reference else [])
        master_resume_path = next(
            path.resolve() for path in candidates
            if path.is_file() and any(
                path.resolve() == base or base in path.resolve().parents
                for base in (data_root, PROJECT_ROOT.resolve())
            )
        ) if candidates else None
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        master_resume_path = None
    german_profile_path = database_path().parent / "candidate_profile_de.json"
    catalog = load_answer_catalog(database_path().parent)
    question_file = latest_unanswered_questions_file(data_dir, job_id)
    if question_file:
        st.markdown("### Uncovered application questions")
        try:
            claude_questions = load_unanswered_questions(question_file)
        except (OSError, ValueError) as exc:
            st.error(f"The question file needs attention: {exc}")
            claude_questions = []
        if claude_questions:
            review_catalog = load_answer_catalog(data_dir)
            question_rows = [
                {
                    "Question": item["question"],
                    "Language": item["language"],
                    "Category": item["category"],
                    "Answer status": "Approved exact answer" if matching_answer(item["question"], review_catalog, language=item["language"]) else "Needs your answer and approval",
                }
                for item in claude_questions
            ]
            st.dataframe(question_rows, hide_index=True, width="stretch")
            pending_ai = [
                item for item in claude_questions
                if matching_answer(item["question"], review_catalog, language=item["language"]) is None
            ]
            if pending_ai:
                if st.button("Add uncovered questions to Answer library review", type="primary", key=f"claude_questions_import_{job_id}"):
                    try:
                        for item in pending_ai:
                            save_pending_question(
                                item["question"],
                                category=item["category"],
                                source="claude_brief",
                                language=item["language"],
                                data_dir=data_dir,
                            )
                    except ValueError as exc:
                        st.error(f"Could not add the questions: {exc}")
                    else:
                        st.success("Added to Answer library → Review queue. Add and approve an exact answer in the detected language before starting this application.")
                        st.rerun()
            else:
                st.success("Every question in this brief has an exact approved answer in its detected language.")
        else:
            st.caption("No uncovered questions were found in the latest brief.")
    posting_suspicious = web_pages.integrity_for(job)["verdict"] == "suspicious"
    allow_suspicious_posting = False
    if posting_suspicious:
        allow_suspicious_posting = st.checkbox(
            "I read the original posting, the flagged text is harmless, and I want to create an AI brief anyway",
            value=False,
            key=f"allow_suspicious_brief_{job_id}",
        )
    web_pages.tone_settings_box()
    if st.button(
        "Create AI brief for this job",
        type="primary",
        key=f"create_claude_brief_{job_id}",
        disabled=posting_suspicious and not allow_suspicious_posting,
    ):
        try:
            brief_path = build_application_brief(
                job,
                evidence,
                catalog["answers"],
                language=document_language,
                data_dir=database_path().parent,
                master_resume_path=angle_choice["base_resume"] or master_resume_path or "",
                german_profile_path=german_profile_path,
                positioning_section=angle_choice["section"],
                angle_id=angle_choice["angle_id"],
                allow_suspicious_posting=allow_suspicious_posting,
            )
            st.session_state[f"ai_brief_path_{job_id}"] = str(brief_path)
            st.success(f"Private job-specific brief created on this computer: {brief_path}")
        except (OSError, ValueError) as exc:
            st.error(f"Could not create the AI brief: {exc}")
    brief_name = st.session_state.get(f"ai_brief_path_{job_id}")
    if brief_name and Path(brief_name).is_file():
        brief_text = Path(brief_name).read_text(encoding="utf-8")
        workspace_dir = Path(brief_name).parent
        isolated_master_copy = workspace_dir / "master_resume.json"
        isolated_german_copy = workspace_dir / "candidate_profile_de.json"
        output_folder = workspace_dir / "drafts"
        st.download_button("Download AI brief", brief_text, file_name=Path(brief_name).name, mime="text/markdown", key=f"download_ai_brief_{job_id}")
        if selected_workflow.startswith("Claude Code"):
            st.markdown("**Connect with Claude Code**")
            st.markdown("1. Install Claude Code using the [official setup guide](https://code.claude.com/docs/en/quickstart). 2. Sign in from the **Connections** page. 3. Review the brief, grant access to this one workspace, then review every draft and claims audit before saving PDFs.")
            st.code(
                f'cd "{workspace_dir}"\nclaude "Read and follow the instructions in application_brief.md"',
                language="bash",
            )
            if claude_code_path():
                st.caption("The launch button opens the unmodified Claude Code CLI from this isolated job workspace. Its default permission prompts remain enabled, and Hirondesk strips API-key environment variables from the launched process.")
                allow_workspace = st.checkbox(
                    "I reviewed the brief and allow Claude Code to read and write files in this selected job workspace",
                    key=f"allow_claude_workspace_{job_id}_{workspace_dir.name}",
                )
                if st.button(
                    "Open this brief in Claude Code",
                    type="primary",
                    disabled=not allow_workspace,
                    key=f"launch_claude_workspace_{job_id}_{workspace_dir.name}",
                    width="stretch",
                ):
                    try:
                        open_claude_brief_terminal(workspace_dir, database_path().parent)
                        st.success("Claude Code opened in Terminal for this job workspace. Review its file-access prompts there.")
                    except RuntimeError as exc:
                        st.error(str(exc))
            else:
                st.info("Claude Code CLI is not available on the dashboard PATH. Open Connections for sign-in and installation guidance, or download the brief for Claude Desktop/Claude.ai.")
                if st.button("Open Connections", key=f"open_connections_from_brief_{job_id}"):
                    _navigate("Connections")
                    st.rerun()
        else:
            st.markdown("**Use the AI service or model you choose**")
            st.warning("Uploading this brief or the candidate files below shares their contents with that AI service. Check its privacy and retention terms first. A local model can keep processing on this computer if its server is truly local.")
            st.markdown("Download the brief and upload it, with only the candidate files you choose, to your preferred AI website or local AI tool. Ask it to follow the instructions in the brief, then review every claim and save the approved PDFs below.")
            candidate_files = [str(path) for path in (isolated_master_copy, isolated_german_copy) if path.is_file()]
            st.code("\n".join([*(f"Candidate file: {path}" for path in candidate_files), f"Draft folder: {output_folder}"]), language="text")

    st.markdown("### Save reviewed PDFs for this application")
    st.caption("After reviewing Claude’s drafts and claims audit, upload the final PDFs here. They are stored privately on this computer and attached to the matching Saved RxResume entry when you run the application command.")
    resume_upload = st.file_uploader("Tailored resume PDF", type=["pdf"], key=f"prepared_resume_upload_{job_id}")
    letter_upload = st.file_uploader("Tailored motivation letter PDF", type=["pdf"], key=f"prepared_letter_upload_{job_id}")
    if st.button("Save reviewed PDFs locally", key=f"save_prepared_pdfs_{job_id}"):
        if not resume_upload:
            st.error("Upload the reviewed resume PDF first.")
        else:
            try:
                resume_saved_path = save_prepared_pdf(database_path().parent, job_id, "resume", resume_upload.getvalue(), job=job, language=document_language)
                letter_saved_path = save_prepared_pdf(database_path().parent, job_id, "letter", letter_upload.getvalue(), job=job, language=document_language) if letter_upload else None
                st.session_state[f"prepared_resume_path_{job_id}"] = str(resume_saved_path)
                st.session_state[f"prepared_letter_path_{job_id}"] = str(letter_saved_path) if letter_saved_path else ""
                st.success("Reviewed PDF files saved privately. They will be linked to Reactive Resume when the selected application is prepared.")
            except (OSError, ValueError) as exc:
                st.error(str(exc))
    saved_resume_path = str(st.session_state.get(f"prepared_resume_path_{job_id}") or "")
    saved_letter_path = str(st.session_state.get(f"prepared_letter_path_{job_id}") or "")
    if not saved_resume_path:
        existing_documents = web_pages._drafts.prepared_documents(job_id, database_path().parent)
        saved_resume_path = str(existing_documents["resume"] or "")
        if not saved_letter_path:
            saved_letter_path = str(existing_documents["letter"] or "")
    if saved_resume_path:
        st.caption("Saved resume: " + saved_resume_path)
        if saved_letter_path:
            st.caption("Saved motivation letter: " + saved_letter_path)

    web_pages.desk_ats_check(
        desk_ctx,
        job,
        {"resume": resume_upload, "letter": letter_upload},
        {"resume": saved_resume_path, "letter": saved_letter_path},
    )

    st.markdown("### Your next step")
    if not profile_ready:
        st.warning("Add your name and email first. The setup asks for contact details once and keeps them on this computer.")
        web_pages.command_block(SimpleNamespace(project_root=PROJECT_ROOT), "hirondesk apply profile setup", key=f"desk_profile_setup_{job_id}", interactive=True, title="Contact profile setup")
    st.markdown(f"**{html_lib.escape(str(job.get('title') or 'Untitled role'))}** at **{html_lib.escape(str(job.get('company') or 'Company not listed'))}**")
    if not os.environ.get("RXRESUME_API_KEY") or not os.environ.get("RXRESUME_WRITE_API_KEY"):
        st.warning("Reactive Resume read and application-tracking keys must be available in the project .env before this flow can start.")
    st.caption("The job record stays in the local database. Only the Reactive Resume tracker entry for this one role is created or updated.")
    if saved_resume_path:
        local_doc_command = f'application-autopilot apply start {job_id} --resume-pdf "{saved_resume_path}"'
        if saved_letter_path:
            local_doc_command += f' --letter-pdf "{saved_letter_path}"'
        web_pages.command_block(SimpleNamespace(project_root=PROJECT_ROOT), local_doc_command, key=f"desk_apply_pdf_{job_id}", interactive=True, title=f"Apply · job {job_id}")
        st.caption("This uses your reviewed local PDFs, stores the same files in the local run record, and attaches them to a new or compatible Saved RxResume entry before opening the employer form.")
    else:
        angle_resume_id = str(angle_choice.get("resume_id") or "").strip() or "RESUME_ID"
        angle_letter_id = str(angle_choice.get("letter_id") or "").strip() or "LETTER_ID"
        web_pages.command_block(
            SimpleNamespace(project_root=PROJECT_ROOT),
            f"application-autopilot apply start {job_id} --resume-id {angle_resume_id} --letter-id {angle_letter_id}",
            key=f"desk_apply_ids_{job_id}",
            interactive=True,
            title=f"Apply · job {job_id}",
            runnable=angle_resume_id != "RESUME_ID" and angle_letter_id != "LETTER_ID",
        )
        if angle_resume_id != "RESUME_ID":
            st.caption(f"The resume ID comes from the {angle_choice['resolved']['profile']['label']} angle on the Positioning page.")
        st.caption("RESUME_ID and LETTER_ID are placeholders. Before pasting the command, replace them with the IDs shown by `application-autopilot rx resumes` and `application-autopilot rx letters` in Terminal. Or upload your tailored reviewed PDFs above; the local-PDF command will use their saved file paths for you.")
    st.info(f"After you paste the command into Terminal and press Return, check the company and role it prints. When Terminal asks `Continue with job {job_id}? Type APPLY {job_id}:`, type exactly `APPLY {job_id}` and press Return. This starts preparation and opens the employer site; it does not submit the application.")
    with st.expander(f"Terminal walkthrough for job {job_id}: prompts and what they mean", expanded=True):
        st.markdown(
            f"**1 · Confirm you have the right job.** Type `APPLY {job_id}` only after the company, role, language and posting link printed above it all look right. This is permission to prepare this one job, save/link its PDFs in RxResume, and open the employer site. It is **not** the employer’s Submit button. If the details are wrong, type `CANCEL` and press Return; Terminal will say no application was opened."
        )
        st.markdown(
            f"**2 · Follow any extra safety prompts.** If Terminal asks `LINK DOCS {job_id}`, confirm adding the selected PDFs to the existing Saved RxResume entry. If it finds one clear Apply action, check the employer website it prints before typing `OPEN APPLICATION {job_id}`. `FILL {job_id}` fills only empty, clearly labelled contact fields. `ATTACH {job_id}` adds the selected PDFs to the employer’s form; if you skip it, attach them yourself in the browser."
        )
        st.markdown(
            f"**3 · Work in the visible employer browser.** Sign in yourself if needed. When asked, press Return after the application form is open so Hirondesk can inspect it. Complete missing fields, legal choices and verification steps yourself. A new question pauses the run and is added to the Answer library; answer and approve it there before starting this job again."
        )
        st.markdown(
            f"**4 · Submit only after your final review.** At the final review prompt, check the employer, role, website, every answer and both files. If RxResume has saved answer drafts, enter them on the employer site first, then type `ANSWERS SENT {job_id}` when asked. The final `SUBMIT {job_id}` prompt is the one that authorizes clicking the employer’s Submit button."
        )
        st.markdown(
            "**How to read the ending:** `Employer confirmation detected` means the submission was confirmed and Hirondesk updated the same RxResume entry to Applied, then checked its attachments. `The submission result is uncertain` means check the employer site or email and do not submit again yet; RxResume stays Saved. `Reactive Resume needs attention` means the employer submission was confirmed but the tracker update needs repair; use the job-specific `hirondesk apply sync` command shown in Terminal. If Terminal says the run stopped or no employer page was opened, no employer application was submitted by this run."
        )
    st.button("Open your permanent answer library", on_click=_navigate, args=("Answer library",), key="application_desk_open_answer_library")
