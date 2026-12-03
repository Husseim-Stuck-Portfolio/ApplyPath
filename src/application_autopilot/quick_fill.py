"""One-click autofill for the page you have open in the Autopilot Chrome.

Use it when you navigated to the right form yourself (or the session is not
running): it connects to the open Autopilot Chrome, takes the tab in front, and
runs the same prefill as an application session for the chosen role (its CV,
letter, contact details and approved answers). Unknown questions go to the
Answer library. It never submits. ``learn_open_tab`` saves what you typed for
questions Autopilot did not know, so the next form fills itself.
"""

from __future__ import annotations

import re
from pathlib import Path


class QuickFillError(RuntimeError):
    pass


FRONT_TAB_SCRIPT = "() => ({visible: document.visibilityState === 'visible', focused: document.hasFocus()})"


def _job(job_id: int, directory: Path) -> dict:
    from application_autopilot.db import connect, get_job

    connection = connect(directory)
    try:
        row, _ = get_job(connection, int(job_id))
    finally:
        connection.close()
    if row is None:
        raise QuickFillError(f"Job {job_id} was not found.")
    return dict(row)


def _front_page(context):
    def usable(page) -> bool:  # real web pages, not chrome:// pages or this dashboard
        url = page.url
        return (not page.is_closed() and url.startswith(("http://", "https://", "file://"))
                and not re.search(r"//(localhost|127\.0\.0\.1):85\d\d", url))

    pages = [page for page in context.pages if usable(page)]
    scored = []
    for index, page in enumerate(pages):
        try:
            state = page.evaluate(FRONT_TAB_SCRIPT)
        except Exception:
            state = {}
        scored.append((bool(state.get("focused")), bool(state.get("visible")), index, page))
    if not scored:
        return None
    return max(scored, key=lambda item: item[:3])[3]


class _Attached:
    """Context manager: an ApplicationBrowserSession bound to the front tab of the Autopilot Chrome."""

    def __init__(self, job: dict, directory: Path):
        self.job, self.directory = job, directory

    def __enter__(self):
        from playwright.sync_api import sync_playwright

        from application_autopilot import autopilot_chrome
        from application_autopilot.browser_apply import ApplicationBrowserSession

        endpoint = autopilot_chrome.running_endpoint(self.directory)
        if not endpoint:
            raise QuickFillError("The Autopilot Chrome is not open. Open it from Apply now, go to the application form, then press Autofill.")
        self.runtime = sync_playwright().start()
        try:
            browser = self.runtime.chromium.connect_over_cdp(endpoint, timeout=15_000)
        except Exception as exc:
            self.runtime.stop()
            raise QuickFillError("Could not connect to the Autopilot Chrome. Quit it, open it again from Apply now and retry.") from exc
        context = browser.contexts[0] if browser.contexts else None
        page = _front_page(context) if context else None
        if page is None:
            self.runtime.stop()
            raise QuickFillError("No web page is open in the Autopilot Chrome. Open the application form there first.")
        session = ApplicationBrowserSession(self.job, self.directory)
        session._playwright = None  # owned here
        session._context = context
        session._attached = True
        session._own_pages = [page]
        session._known_pages.update(id(item) for item in context.pages)
        session.page = page
        self.session = session
        return session

    def __exit__(self, *exc) -> bool:
        try:
            self.runtime.stop()  # disconnects; Chrome and its tabs stay open
        except Exception:
            pass
        return False


def autofill_open_tab(job_id: int, data_dir=None) -> dict:
    from application_autopilot import form_prefill
    from application_autopilot.application_answers import load_answer_catalog, save_pending_question
    from application_autopilot.application_profile import load_application_profile, load_custom_contact_fields
    from application_autopilot.db import database_path
    from application_autopilot.draft_queue import ensure_named_documents
    from application_autopilot.language_detection import detect_job_language

    directory = database_path(data_dir).parent
    job = _job(job_id, directory)
    documents = ensure_named_documents(job, directory)
    profile = load_application_profile(directory)
    language = str(detect_job_language(job).get("language") or "")
    with _Attached(job, directory) as session:
        report = form_prefill.prefill(session, profile, catalog=load_answer_catalog(directory), language=language,
                                      custom_fields=load_custom_contact_fields(directory),
                                      resume_pdf=documents["resume"], letter_pdf=documents["letter"])
        site = session.current_site()
        title = session.page.title()[:120]
    for question in report["unknown"]:
        try:
            save_pending_question(question, language=language, data_dir=directory, **report.get("choices", {}).get(question, {}))
        except ValueError:
            pass
    clean = {key: value for key, value in report.items() if not key.startswith("_")}
    return {**clean, "site": site, "tab": title, "lines": form_prefill.summary_lines(report)}


def ai_check_open_tab(job_id: int, data_dir=None) -> dict:
    """AI check & complete on the tab in front: the selected AI provider checks prefilled answers and fills supported gaps."""
    from application_autopilot import form_ai_check
    from application_autopilot.db import database_path
    from application_autopilot.language_detection import detect_job_language
    from application_autopilot.posting_integrity import integrity_for_job

    directory = database_path(data_dir).parent
    job = _job(job_id, directory)
    language = str(detect_job_language(job).get("language") or "")
    context_job = None if integrity_for_job(job).get("verdict") == "suspicious" else job
    with _Attached(job, directory) as session:
        try:
            report = form_ai_check.run_check(session, job=context_job, language=language, directory=directory)
        except form_ai_check.FormAICheckError as exc:
            raise QuickFillError(str(exc)) from None
        site = session.current_site()
        title = session.page.title()[:120]
    return {**report, "site": site, "tab": title, "mode": "ai_check"}


def learn_open_tab(job_id: int, data_dir=None, *, approve: bool = False) -> dict:
    """Save what you typed on the open page for questions Autopilot does not know yet."""
    from application_autopilot import form_prefill
    from application_autopilot.application_answers import load_answer_catalog, matching_answer, save_observed_answers
    from application_autopilot.db import database_path
    from application_autopilot.language_detection import detect_job_language

    directory = database_path(data_dir).parent
    job = _job(job_id, directory)
    language = str(detect_job_language(job).get("language") or "")
    catalog = load_answer_catalog(directory)
    learned: dict[str, str] = {}
    from application_autopilot import form_ai_check

    choice_meta: dict[str, dict] = {}
    with _Attached(job, directory) as session:
        site = session.current_site()
        ai_outcome = form_ai_check.learn_from_page(session, directory, job_id)
        fields = form_prefill.scan(session)
        groups, _ = form_prefill.choice_groups(fields)
        for group in groups:  # tick boxes and choice buttons you set on this page
            if matching_answer(group["question"], catalog, language=language):
                continue
            value = form_prefill.choice_state(group)
            if value and (group["kind"] == "toggle" or value.strip()):
                learned[group["question"]] = value
                choice_meta[group["question"]] = {"choices": form_prefill._choice_labels(group), "choice_type": group["kind"]}
        for field in fields:
            if field["type"] in {"file", "checkbox", "radio", "password"} or not field.get("hasValue"):
                continue
            question = form_prefill.question_of(field)
            text = f"{field.get('label')} {field.get('bits')}"
            if (not question or form_prefill.GENERIC_LABEL.match(form_prefill._norm(question)) or form_prefill.LEGAL.search(question)
                    or form_prefill.NEVER_TOUCH.search(text) or form_prefill.profile_key_for(session, field)
                    or matching_answer(question, catalog, language=language)):
                continue
            value = field.get("selectedLabel") if field["tag"] == "select" else field.get("value")
            if value and not form_prefill.GENERIC_LABEL.match(form_prefill._norm(value)):
                learned[question] = str(value)
    for question in ai_outcome["kept"]:  # AI-suggested text you kept remains a draft, not an approved answer
        learned.pop(question, None)
    learned.update(ai_outcome["corrected"])
    saved = save_observed_answers(learned, site=site, language=language, approve=approve, data_dir=directory, choice_meta=choice_meta)
    return {"site": site, "saved": [{"question": item["question"], "answer": item["answer"][:200]} for item in saved], "approved": approve,
            "ai_kept": len(ai_outcome["kept"]), "ai_corrected": len(ai_outcome["corrected"])}


def next_open_tab(job_id: int, data_dir=None) -> dict:
    """Form helper · Next: press the one Next/Continue/Weiter button on the tab in front, then fill the new page."""
    from application_autopilot import form_prefill
    from application_autopilot.application_answers import load_answer_catalog, save_pending_question
    from application_autopilot.application_profile import load_application_profile, load_custom_contact_fields
    from application_autopilot.browser_apply import BrowserApplyError
    from application_autopilot.db import database_path
    from application_autopilot.draft_queue import ensure_named_documents
    from application_autopilot.language_detection import detect_job_language

    directory = database_path(data_dir).parent
    job = _job(job_id, directory)
    with _Attached(job, directory) as session:
        try:
            step = session.click_next()
        except BrowserApplyError as exc:
            raise QuickFillError(str(exc)) from None
        lines = [f"Pressed “{step['clicked']}”."]
        report: dict = {}
        if step["moved"]:
            documents = ensure_named_documents(job, directory)
            language = str(detect_job_language(job).get("language") or "")
            report = form_prefill.prefill(session, load_application_profile(directory), catalog=load_answer_catalog(directory), language=language,
                                          custom_fields=load_custom_contact_fields(directory),
                                          resume_pdf=documents["resume"], letter_pdf=documents["letter"])
            for question in report["unknown"]:
                try:
                    save_pending_question(question, language=language, data_dir=directory, **report.get("choices", {}).get(question, {}))
                except ValueError:
                    pass
            lines += form_prefill.summary_lines(report) or [f"Nothing new to fill ({report.get('fields', 0)} field(s) checked)."]
        else:
            missing = session.missing_required_fields()
            lines.append("The page did not change: the site may be showing an error" + (" · still empty: " + "; ".join(missing[:6]) if missing else "") + ".")
        site = session.current_site()
        title = session.page.title()[:120]
    return {"site": site, "tab": title, "mode": "next", "moved": step["moved"], "lines": lines}


def submit_open_tab(job_id: int, data_dir=None, *, answers_sent: bool = False) -> dict:
    """Form helper · Submit (you confirmed it in the dashboard): learn your answers, press the form's one Submit button, record the result.

    Refuses when required fields are empty or there is not exactly one clear Submit button. Never retries a click.
    """
    from application_autopilot.application_runner import _ensure_role_not_rejected, _save_application_record
    from application_autopilot.browser_apply import BrowserApplyError
    from application_autopilot.db import database_path

    directory = database_path(data_dir).parent
    job = _job(job_id, directory)
    try:
        _ensure_role_not_rejected(job_id, directory)
    except ValueError as exc:
        raise QuickFillError(str(exc)) from None
    with _Attached(job, directory) as session:
        missing = session.missing_required_fields()
        if missing:
            raise QuickFillError("Not submitted: required fields are still empty · " + "; ".join(missing[:8]))
        if session.submit_button_count() != 1:
            raise QuickFillError("Not submitted: there is no single clear Submit button on this page. Use ⏭ Next page to reach the last step, or submit in the browser and use Mark as applied.")
    try:  # what you typed yourself goes to the Answer library (for review) before the page is gone
        learned = learn_open_tab(job_id, data_dir)
    except Exception:  # noqa: BLE001 - learning must not block your submit
        learned = {"saved": []}
    with _Attached(job, directory) as session:
        site = session.current_site()
        try:
            verified, evidence = session.click_submit_and_confirm()
        except BrowserApplyError as exc:
            if exc.attempted:
                _save_application_record(directory, job, "", "Submit was clicked with the form helper, but the click did not finish cleanly.")
                return {"site": site, "mode": "submit", "verified": False, "learned": len(learned["saved"]),
                        "lines": [str(exc), "Recorded as “did it go through?”. Check the employer page or your e-mail; do not submit again until resolved."]}
            raise QuickFillError(str(exc)) from None
    if not verified:
        _save_application_record(directory, job, "", "Submit was clicked with the form helper, but the employer page did not show a clear confirmation.")
        return {"site": site, "mode": "submit", "verified": False, "learned": len(learned["saved"]),
                "lines": ["Submit was pressed, but the page showed no clear confirmation.",
                          "Recorded as “did it go through?” in Apply now. Check the page or your e-mail, then confirm it there."]}
    from application_autopilot.tracking import mark_applied

    lines = ["Submitted · the employer page confirmed it."]
    try:
        result = mark_applied(job_id, reference=evidence, notes="Submitted with the form helper; employer confirmation detected.",
                              data_dir=directory, answers_sent=answers_sent)
        lines += result["steps"] + result["warnings"]
    except Exception as exc:  # noqa: BLE001 - the employer has it; recording can be repeated with Mark as applied
        lines.append(f"Recording it failed: {exc}. Use ✓ Mark as applied to record it.")
    if learned["saved"]:
        lines.append(f"Saved {len(learned['saved'])} answer(s) you typed to the Answer library for review.")
    return {"site": site, "mode": "submit", "verified": True, "evidence": evidence, "learned": len(learned["saved"]), "lines": lines}
