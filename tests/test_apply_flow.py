"""Tests for the dashboard-driven application flow.

Browser tests use local HTML pages in tests/fixtures and run only when Playwright
and its Chromium are installed (they are skipped otherwise).

Run from the repository root:  python -m unittest discover -s tests
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from application_autopilot import apply_session, interaction, site_playbooks  # noqa: E402
from application_autopilot.application_preparation import document_file_name, save_prepared_pdf  # noqa: E402
from application_autopilot.browser_apply import ApplicationBrowserSession, BrowserApplyError  # noqa: E402
from application_autopilot.draft_queue import ensure_named_documents, prepared_documents  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"
PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"


def chromium_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as runtime:
            return Path(runtime.chromium.executable_path).exists()
    except Exception:
        return False


class TempDir(unittest.TestCase):
    def setUp(self):
        # Windows can't delete files a closing Chrome still holds: don't fail the test over the cleanup.
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.dir = Path(self.tmp.name)
        os.environ["APPLICATION_AUTOPILOT_DATA_DIR"] = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()


class BrowserBase(TempDir):
    def setUp(self):
        super().setUp()
        from playwright.sync_api import sync_playwright

        self.session = ApplicationBrowserSession({"url": "https://example.com/job"}, self.dir)
        self.session._playwright = sync_playwright().start()
        self.session._context = self.session._playwright.chromium.launch_persistent_context(str(self.dir / "profile"), headless=True)
        self.session.page = self.session._context.pages[0] if self.session._context.pages else self.session._context.new_page()
        self.session._known_pages.update(id(page) for page in self.session._context.pages)
        self.answers: list[tuple[str, bool]] = []
        self.questions: list[tuple[str, list]] = []
        interaction.HANDLERS["choice"] = self._answer

    def tearDown(self):
        interaction.HANDLERS["choice"] = interaction._terminal_choice
        self.session.close()
        super().tearDown()

    def _answer(self, question, options, *, allow_remember=False, context=""):
        self.questions.append((question, options))
        wanted, remember = self.answers.pop(0)
        for key, label in options:
            if wanted in (key, label):
                return key, remember
        raise AssertionError(f"Option {wanted!r} not offered: {options}")

    def open(self, name: str):
        self.session.page.goto((FIXTURES / name).as_uri())


@unittest.skipUnless(chromium_available(), "Playwright Chromium is not installed")
class BrowserObstacleTests(BrowserBase):

    def test_cookie_default_rejects_and_logs(self):
        self.open("cookie_page.html")
        handled = self.session.handle_obstacles(self.dir)
        self.assertEqual(self.session.page.evaluate("document.body.dataset.cookies"), "rejected")
        self.assertTrue(any("Reject all" in item for item in handled))
        self.assertEqual(site_playbooks.recent_events(directory=self.dir)[0]["kind"], "cookies")
        self.assertEqual(self.questions, [])

    def test_cookie_ask_and_remember(self):
        site_playbooks.set_defaults({"cookies": "ask"}, self.dir)
        self.open("cookie_page.html")
        self.answers = [("Accept all", True)]
        self.session.handle_obstacles(self.dir)
        self.assertEqual(self.session.page.evaluate("document.body.dataset.cookies"), "accepted")
        host = self.session.current_site()
        self.assertEqual(site_playbooks.site_rules(host, self.dir)["cookies"], "accept")
        self.open("cookie_page.html")
        self.session.handle_obstacles(self.dir)  # remembered: no new question
        self.assertEqual(len(self.questions), 1)

    def test_login_wall_offers_google_and_manual(self):
        self.open("login_page.html")
        self.answers = [("manual", False), ("done", False)]
        self.session.handle_obstacles(self.dir, {"email": "candidate@example.test"})
        offered = [label for _, label in self.questions[0][1]]
        self.assertTrue(any("Sign in with Google as candidate@example.test" in label for label in offered))
        self.assertIn("I'll sign in / create the account myself", offered)

    def test_login_google_clicks_sso_button(self):
        self.open("login_page.html")
        self.answers = [("google", True), ("done", False)]
        self.session.handle_obstacles(self.dir, {"email": "candidate@example.test"})
        self.assertEqual(self.session.page.evaluate("document.body.dataset.google"), "clicked")
        self.assertEqual(site_playbooks.site_rules(self.session.current_site(), self.dir)["login"], "google")

    def test_login_skip_raises(self):
        self.open("login_page.html")
        self.answers = [("skip", False)]
        with self.assertRaises(interaction.ApplicationSkipped):
            self.session.handle_obstacles(self.dir)

    def test_dialog_learn_and_never_offer_submit(self):
        self.open("dialog_page.html")
        self.answers = [("No thanks", True)]
        self.session.handle_obstacles(self.dir)
        offered = [label for _, label in self.questions[0][1]]
        self.assertIn("No thanks", offered)
        self.assertNotIn("Submit application", offered)
        self.assertEqual(self.session.page.evaluate("document.body.dataset.alerts"), "no")
        self.open("dialog_page.html")
        self.session.handle_obstacles(self.dir)  # remembered rule clicks it again
        self.assertEqual(len(self.questions), 1)
        self.assertEqual(self.session.page.evaluate("document.body.dataset.alerts"), "no")

    def test_follows_new_tab_when_posting_tab_closes(self):
        self.open("cookie_page.html")
        self.session.handle_obstacles(self.dir)
        with self.session._context.expect_page():
            self.session.page.get_by_role("link", name="Apply now").click()
        self.assertTrue(self.session.follow_newest_tab())
        old = [page for page in self.session._context.pages if page is not self.session.page][0]
        old.close()
        choices = self.session.file_input_choices()
        self.assertEqual(len(choices), 1)
        self.session.page.close()
        with self.assertRaises(BrowserApplyError):
            self.session.file_input_choices()


class PlaybookTests(TempDir):
    def test_rules_and_safety(self):
        self.assertEqual(site_playbooks.classify_cookie_button("Nur notwendige Cookies"), "reject")
        self.assertEqual(site_playbooks.classify_cookie_button("Alle akzeptieren"), "accept")
        self.assertFalse(site_playbooks.add_dialog_rule("jobs.example.com", "Ready?", "Submit application", self.dir))
        self.assertFalse(site_playbooks.clickable_from_rule("I agree to the Terms and Conditions"))
        self.assertTrue(site_playbooks.clickable_from_rule("Accept all", cookie_context=True))
        site_playbooks.add_dialog_rule("www.jobs.example.com", "Receive job alerts for similar positions in Example City", "No thanks", self.dir)
        self.assertEqual(site_playbooks.match_dialog_rule("jobs.example.com", "Receive job alerts for similar positions in Another City", ["No thanks", "Yes"], self.dir), "No thanks")
        self.assertIsNone(site_playbooks.match_dialog_rule("jobs.example.com", "Completely different question about salary", ["No thanks"], self.dir))


class SessionBridgeTests(TempDir):
    def test_prompt_buttons(self):
        labels = [option["label"] for option in apply_session.prompt_options("Continue with job 231? Type APPLY 231: ")]
        self.assertEqual(labels, ["APPLY 231"])
        submit = apply_session.prompt_options("Review the visible page. To click its Submit button now, type SUBMIT 231: ")
        self.assertEqual(submit[0]["tone"], "danger")
        self.assertEqual([option["label"] for option in apply_session.prompt_options("press Enter to review it (or type CANCEL): ")], ["Continue", "Cancel"])

    def test_request_answer_roundtrip_and_stop(self):
        folder = apply_session.session_dir(self.dir)
        folder.mkdir(parents=True)
        bridge = apply_session.Bridge(folder, self.dir)
        bridge.current_job = 231

        def reply():
            for _ in range(50):
                state = apply_session.read_session(self.dir)
                request = state.get("request")
                if request:
                    apply_session.answer(request["id"], "APPLY 231", False, self.dir)
                    return
                time.sleep(0.05)

        thread = threading.Thread(target=reply)
        thread.start()
        self.assertEqual(bridge.input("Continue with job 231? Type APPLY 231: "), "APPLY 231")
        thread.join()
        self.assertEqual(apply_session.load_progress(self.dir)["231"]["state"], "running")
        apply_session.request_stop(self.dir)
        with self.assertRaises(apply_session.SessionStopped):
            bridge.input("press Enter")

    def test_session_continues_after_error(self):
        from application_autopilot import application_runner
        from application_autopilot.db import connect, update_status, upsert_job

        connection = connect(self.dir)
        ids = []
        with connection:
            for index in range(3):
                job_id, _ = upsert_job(connection, {"source": "manual", "source_key": f"k{index}", "company": f"Co {index}", "title": "Project Coordinator",
                                                    "url": f"https://example.com/{index}", "description_text": "x"})
                update_status(connection, job_id, "ready_for_review")
                ids.append(job_id)
        connection.close()
        for job_id in ids[:2]:
            save_prepared_pdf(self.dir, job_id, "resume", PDF)

        def fake_start(job_id, *args, **kwargs):
            if job_id == ids[0]:
                raise RuntimeError("Target page, context or browser has been closed")
            application_runner.LAST_RESULT.update(state="submitted_verified")
            return 0

        with mock.patch.object(application_runner, "start_application", fake_start):
            apply_session.run_session(ids, self.dir)
        progress = apply_session.load_progress(self.dir)
        self.assertEqual(progress[str(ids[0])]["state"], "error")
        self.assertIn("closed", progress[str(ids[0])]["message"])
        self.assertEqual(progress[str(ids[1])]["state"], "applied")
        self.assertEqual(progress[str(ids[2])]["state"], "error")  # no reviewed PDF
        self.assertEqual(apply_session.read_session(self.dir)["status"], "finished")


class NamingTests(TempDir):
    def test_names_collisions_and_migration(self):
        from datetime import date

        from application_autopilot.application_profile import save_application_profile
        from application_autopilot.db import connect, upsert_job

        save_application_profile({"first_name": "Example", "last_name": "Candidate", "email": "candidate@example.test"}, self.dir)
        connection = connect(self.dir)
        with connection:
            job_id, _ = upsert_job(connection, {"source": "manual", "source_key": "k", "company": "Example Company", "title": "Project Coordinator (m/f/d)",
                                                "url": "https://example.com/1", "description_text": "We build data pipelines."})
        connection.close()
        self.assertEqual(document_file_name("resume", {"company": "Example Company", "title": "Project Coordinator (m/f/d)"}, owner="Candidate_Example", on=date(2026, 11, 26)),
                         "20261126_Candidate_Example_Example_Company_Project_Coordinator_CV.pdf")
        first = save_prepared_pdf(self.dir, job_id, "resume", PDF)
        same = save_prepared_pdf(self.dir, job_id, "resume", PDF)
        second = save_prepared_pdf(self.dir, job_id, "resume", PDF + b"\n%changed")
        self.assertEqual(first, same)
        self.assertTrue(first.name.endswith("_Candidate_Example_Example_Company_Project_Coordinator_CV.pdf"))
        self.assertTrue(second.name.endswith("_CV_2.pdf"))
        legacy = self.dir / "prepared_documents" / f"job-{job_id}" / "letter_20261125T174914Z_61d9c2f98e.pdf"
        legacy.write_bytes(PDF)
        documents = ensure_named_documents({"id": job_id, "company": "Example Company", "title": "Project Coordinator (m/f/d)", "description_text": "x"}, self.dir)
        self.assertTrue(documents["letter"].name.endswith("_Example_Company_Project_Coordinator_Motivation_Letter.pdf"))
        self.assertTrue(legacy.exists())
        self.assertEqual(prepared_documents(job_id, self.dir)["resume"], second)


class TrackingTests(TempDir):
    def test_mark_applied_attaches_and_notes(self):
        from application_autopilot import tracking
        from application_autopilot.db import connect, get_job, upsert_job

        connection = connect(self.dir)
        with connection:
            job_id, _ = upsert_job(connection, {"source": "manual", "source_key": "k", "company": "Example Company", "title": "Project Coordinator",
                                                "url": "https://example.com/1", "description_text": "x"})
        connection.close()
        save_prepared_pdf(self.dir, job_id, "resume", PDF)
        save_prepared_pdf(self.dir, job_id, "letter", PDF + b"\n%letter")
        calls = []

        class FakeClient:
            @classmethod
            def from_environment(cls):
                return cls()

            def find_application_for_job(self, job):
                return None

            def create_saved_application(self, job, **kwargs):
                calls.append(("create", sorted(kwargs)))
                return "app-1"

            def attach_missing_documents(self, application_id, resume, letter):
                calls.append(("attach", bool(resume), bool(letter)))
                return []

            def get_application(self, application_id):
                return {"id": application_id, "resumeFileUrl": "x", "coverLetterUrl": "y"}

            def mark_application_submitted(self, application_id, answers_sent=False):
                calls.append(("applied", application_id))
                return "applied"

            def append_notes(self, application_id, text):
                calls.append(("notes", text))
                return True

        with mock.patch.dict(os.environ, {"RXRESUME_WRITE_API_KEY": "key"}), \
                mock.patch("application_autopilot.rxresume_applications.RxResumeApplicationsClient", FakeClient):
            result = tracking.mark_applied(job_id, reference="confirmation e-mail", notes="Spoke to Anna", data_dir=self.dir)
        self.assertEqual(result["warnings"], [])
        self.assertIn(("applied", "app-1"), calls)
        note = next(call[1] for call in calls if call[0] == "notes")
        self.assertIn("Spoke to Anna", note)
        self.assertIn("_CV.pdf", note)
        connection = connect(self.dir)
        row, _ = get_job(connection, job_id)
        connection.close()
        self.assertEqual(row["status"], "submitted_verified")

    def test_no_tracker_key(self):
        from application_autopilot import tracking

        with mock.patch.dict(os.environ, {"RXRESUME_WRITE_API_KEY": ""}):
            result = tracking.sync_tracker_record({"id": 1}, resume_pdf=None, letter_pdf=None, note="x", data_dir=self.dir)
        self.assertTrue(result["warnings"])


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(chromium_available(), "Playwright Chromium is not installed")
class AutopilotChromeTests(TempDir):
    """Your-Chrome mode: Chrome is started normally and Autopilot attaches to it."""

    def setUp(self):
        super().setUp()
        from playwright.sync_api import sync_playwright

        with sync_playwright() as runtime:
            executable = runtime.chromium.executable_path
        self.env = mock.patch.dict(os.environ, {"APPLICATION_AUTOPILOT_CHROME": executable,
                                                "APPLICATION_AUTOPILOT_CHROME_EXTRA_ARGS": "--headless=new --no-sandbox",
                                                "APPLICATION_AUTOPILOT_BROWSER": ""})
        self.env.start()

    def tearDown(self):
        from application_autopilot import autopilot_chrome
        from playwright.sync_api import sync_playwright

        endpoint = autopilot_chrome.running_endpoint(self.dir)
        if endpoint:
            with sync_playwright() as runtime:
                browser = runtime.chromium.connect_over_cdp(endpoint)
                try:
                    browser.new_browser_cdp_session().send("Browser.close")
                except Exception:
                    pass
            time.sleep(1)
        self.env.stop()
        super().tearDown()

    def test_attach_reuse_and_keep_open(self):
        from playwright.sync_api import Page

        from application_autopilot import autopilot_chrome

        self.assertEqual(autopilot_chrome.browser_mode(self.dir), "chrome")
        job = {"id": 1, "url": "https://jobs.example.com/1"}
        with mock.patch.object(Page, "goto", lambda page, url, **kwargs: page.set_content("<h1>Project Coordinator</h1>")):
            with ApplicationBrowserSession(job, self.dir) as first:
                self.assertTrue(first._attached)
                endpoint = autopilot_chrome.running_endpoint(self.dir)
                self.assertTrue(endpoint)
                first_page = first.page
            # Chrome stays open and the unsubmitted application tab stays for you.
            self.assertEqual(autopilot_chrome.running_endpoint(self.dir), endpoint)
            with ApplicationBrowserSession(job, self.dir) as second:
                self.assertEqual(autopilot_chrome.running_endpoint(self.dir), endpoint)  # reused, not relaunched
                self.assertGreaterEqual(len(second._context.pages), 2)
                second.close_tabs_on_exit = True
                own = second.page
            self.assertTrue(own.is_closed() if hasattr(own, "is_closed") else True)
        self.assertTrue(first_page is not None)

    def test_page_never_wanders_into_other_tabs(self):
        from playwright.sync_api import Page

        job = {"id": 1, "url": "https://jobs.example.com/1"}
        with mock.patch.object(Page, "goto", lambda page, url, **kwargs: page.set_content("<p>x</p>")):
            with ApplicationBrowserSession(job, self.dir) as session:
                session._context.new_page()  # e.g. your Google account tab
                session._known_pages.update(id(item) for item in session._context.pages)
                session.page.close()
                with self.assertRaises(BrowserApplyError):
                    session.file_input_choices()

    def test_profile_open_elsewhere_is_reported(self):
        from application_autopilot import autopilot_chrome

        folder = autopilot_chrome.profile_dir(self.dir)
        folder.mkdir(parents=True)
        os.symlink(f"host-{os.getpid()}", folder / "SingletonLock")
        with self.assertRaises(autopilot_chrome.AutopilotChromeError) as caught:
            autopilot_chrome.ensure_running(self.dir)
        self.assertIn("Quit", str(caught.exception))


@unittest.skipUnless(chromium_available(), "Playwright Chromium is not installed")
class PrefillTests(BrowserBase):
    PROFILE = {"first_name": "Example", "last_name": "Candidate", "email": "candidate@example.test", "phone": "+1 202 555 0100",
               "street_address": "10 Example Street", "postal_code": "12345", "city": "Example City", "region": "Example Region",
               "country": "Canada", "linkedin_url": "https://www.linkedin.com/in/example-profile"}

    def setUp(self):
        super().setUp()
        self.resume = self.dir / "20261126_Example_Candidate_Example_Labs_Project_Coordinator_CV.pdf"
        self.resume.write_bytes(PDF)

    def value(self, selector, frame=None):
        target = frame or self.session.page
        return target.locator(selector).input_value()

    def test_zoho_like_form(self):
        from application_autopilot import form_prefill

        self.open("zoho_like_form.html")
        self.session.page.wait_for_timeout(300)
        report = form_prefill.prefill(self.session, self.PROFILE, catalog={"answers": []}, language="english", resume_pdf=self.resume)
        page = self.session.page
        self.assertEqual(self.value("#c2"), "Example")
        self.assertEqual(self.value("#c4"), "Candidate")
        self.assertEqual(self.value("#c3"), "candidate@example.test")
        self.assertEqual(self.value("#c5"), "2025550100")  # national number; the site shows +34
        self.assertTrue(any("+34" in note and "+1" in note for note in report["notes"]))
        self.assertEqual(self.value("#c6"), "10 Example Street")
        self.assertEqual(self.value("#c7"), "12345")
        self.assertEqual(self.value("#c8"), "Example City")
        self.assertEqual(self.value("#c9"), "Example Region")  # State/Province gets the region
        self.assertEqual(page.locator("#c10").input_value(), "CA")
        self.assertEqual(self.value("#c14"), "https://www.linkedin.com/in/example-profile")
        self.assertEqual(page.locator("#c1").input_value(), "")  # salutation left for you
        self.assertEqual(self.value("#captchaInput"), "")  # never touched
        self.assertFalse(page.locator("#privacy").is_checked())
        self.assertTrue(report["captcha"])
        # CV into the Resume slot, not the parser and not the photo
        self.assertEqual(page.evaluate("document.getElementById('resume').files.length"), 1)
        self.assertEqual(page.evaluate("document.getElementById('parser').files.length"), 0)
        self.assertEqual(page.evaluate("document.getElementById('photo').files.length"), 0)
        for question in ("Current Job Title", "Skill Set", "X (formerly Twitter)", "Notice period"):
            self.assertIn(question, report["unknown"])
        self.assertNotIn("First Name", report["unknown"])
        frame = page.frames[1]
        self.assertEqual(frame.locator("#city2").input_value(), "Example City")  # iframe forms too
        # Calling again changes nothing and attaches nothing twice.
        again = form_prefill.prefill(self.session, self.PROFILE, catalog={"answers": []}, resume_pdf=self.resume)
        self.assertEqual(again["filled"], [])
        self.assertEqual(again["attached"], [])

    def test_learns_typed_answers_for_next_time(self):
        from application_autopilot import form_prefill
        from application_autopilot.application_answers import load_answer_catalog, save_observed_answers

        self.open("zoho_like_form.html")
        form_prefill.prefill(self.session, self.PROFILE, catalog={"answers": []}, language="english", resume_pdf=self.resume)
        self.session.page.fill("#c12", "Python, SQL, HubSpot, Salesforce")
        self.session.page.select_option("#c11", label="Customer Success Manager")
        typed = form_prefill.typed_answers(self.session)
        self.assertEqual(typed["Skill Set"], "Python, SQL, HubSpot, Salesforce")
        self.assertEqual(typed["Current Job Title"], "Customer Success Manager")
        self.assertNotIn("X (formerly Twitter)", typed)
        save_observed_answers(typed, site="example-labs.zohorecruit.com", language="english", approve=True, data_dir=self.dir)
        catalog = load_answer_catalog(self.dir)
        self.open("zoho_like_form.html")
        self.session._attached_files = set()
        self.session._unknown_fields = {}
        report = form_prefill.prefill(self.session, self.PROFILE, catalog=catalog, language="english", resume_pdf=self.resume)
        self.assertEqual(self.session.page.locator("#c12").input_value(), "Python, SQL, HubSpot, Salesforce")
        self.assertEqual(self.session.page.evaluate("document.getElementById('c11').selectedOptions[0].textContent"), "Customer Success Manager")
        self.assertIn("Skill Set", report["answers"])
        self.assertNotIn("Skill Set", report["unknown"])

    def test_inline_captcha_does_not_block_prefill(self):
        self.open("zoho_like_form.html")
        self.session.handle_obstacles(self.dir, self.PROFILE)
        self.assertFalse(any("CAPTCHA" in question for question, _ in self.questions))


@unittest.skipUnless(chromium_available(), "Playwright Chromium is not installed")
class RunnerFormFlowTests(BrowserBase):
    """The real _browser_steps on the Zoho-like page, with a simulated you pressing the buttons."""

    START = "zoho_like_form.html"

    def test_prefill_review_learn_and_submit(self):
        from application_autopilot import application_runner
        from application_autopilot.application_answers import load_answer_catalog
        from application_autopilot.db import connect, upsert_job

        connection = connect(self.dir)
        with connection:
            job_id, _ = upsert_job(connection, {"source": "manual", "source_key": "z", "company": "Example Labs", "title": "AI Implementation Specialist",
                                                "url": "https://example-labs.zohorecruit.com/jobs/1", "description_text": "x"})
        connection.close()
        resume = self.dir / "cv.pdf"
        resume.write_bytes(PDF)
        session = self.session
        session.page.goto((FIXTURES / self.START).as_uri())

        class Opened:
            def __init__(self, *args):
                pass

            def __enter__(self):
                return session

            def __exit__(self, *args):
                return False

        prompts: list[str] = []

        def fake_input(prompt=""):
            prompts.append(prompt)
            if "OPEN APPLICATION" in prompt:
                return f"OPEN APPLICATION {job_id}"
            if "SUBMIT" in prompt:
                # you, in the browser: answer the new question, fill the CAPTCHA, check everything
                session.page.fill("#c12", "Python, SQL, HubSpot")
                session.page.fill("#captchaInput", "x7k2")
                return f"SUBMIT {job_id}"
            return ""

        self.answers = [("approve", False)]

        class FakeClient:
            def get_workspace(self, application_id):
                return {"answers": []}

        with mock.patch.object(application_runner, "ApplicationBrowserSession", Opened), mock.patch("builtins.input", fake_input):
            state, _, reference = application_runner._browser_steps(
                {"id": job_id, "company": "Example Labs", "title": "AI Implementation Specialist"}, job_id, self.dir,
                PrefillTests.PROFILE, resume, None, "english", FakeClient(), "app-1", {}, self.dir / "manifest.json")
        self.assertEqual(state, "submitted_verified")
        self.assertTrue(reference.startswith("employer-confirmation:"))
        self.assertTrue(any(f"SUBMIT {job_id}" in prompt and "CAPTCHA" in prompt for prompt in prompts))
        self.assertFalse(any("FILL" in prompt or "ATTACH" in prompt for prompt in prompts))
        learned = [item for item in load_answer_catalog(self.dir)["answers"] if item.get("question") == "Skill Set"]
        self.assertTrue(learned and learned[0]["approved_for_reuse"] and learned[0]["answer"] == "Python, SQL, HubSpot")
        pending = {item.get("question") for item in load_answer_catalog(self.dir)["answers"] if item.get("review_state") == "needs_answer"}
        self.assertIn("Current Job Title", pending)


class RunnerFromJobPageTests(RunnerFormFlowTests):
    """Starts on the employer's job page ("I'm interested" twice), as with talent.com → Zoho."""

    START = "zoho_like_job.html"


class RunnerJobPageInLoopTests(RunnerFormFlowTests):
    """The first Apply offer is declined; the form loop recognises the job page and offers it again."""

    START = "zoho_like_job.html"

    def test_prefill_review_learn_and_submit(self):
        from application_autopilot import application_runner

        original_confirm = application_runner._confirm_phrase
        seen = []

        def confirm(prompt, phrase, *, first=None):
            if phrase.startswith("OPEN APPLICATION") and not seen:
                seen.append(prompt)
                return False  # decline the first offer on the posting
            seen.append(prompt)
            return original_confirm(prompt, phrase, first=first)

        with mock.patch.object(application_runner, "_confirm_phrase", confirm):
            super().test_prefill_review_learn_and_submit()
        self.assertTrue(any("open that application form" in prompt for prompt in seen))


class QuickFillAndLinkTests(TempDir):
    def test_links(self):
        from application_autopilot import apply_queue

        self.assertEqual(apply_queue.save_link(7, "careers.example.com/apply/7", self.dir), "https://careers.example.com/apply/7")
        self.assertEqual(apply_queue.link_for(7, self.dir), "https://careers.example.com/apply/7")
        with self.assertRaises(ValueError):
            apply_queue.save_link(7, "http://", self.dir)
        apply_queue.save_link(7, "", self.dir)
        self.assertEqual(apply_queue.link_for(7, self.dir), "")

    def test_manual_confirmation_without_reference(self):
        from application_autopilot.db import connect, get_job, record_application, upsert_job
        from application_autopilot.tracking import reset_uncertain

        connection = connect(self.dir)
        with connection:
            job_id, _ = upsert_job(connection, {
                "source": "manual", "source_key": "confirmed", "company": "Example Labs",
                "title": "GIS Analyst", "url": "https://example.com/confirmed",
            })
            self.assertTrue(record_application(connection, job_id, confirmed=True, notes="Sent on the employer website."))
        connection.close()

        with self.assertRaisesRegex(ValueError, "Only an unconfirmed submission"):
            reset_uncertain(job_id, data_dir=self.dir)

        connection = connect(self.dir)
        job, _ = get_job(connection, job_id)
        self.assertEqual(job["status"], "submitted_verified")
        self.assertEqual(job["submission_evidence"], "")
        history = connection.execute(
            "SELECT evidence_reference, notes FROM application_history WHERE job_id = ?", (job_id,),
        ).fetchall()
        self.assertEqual([tuple(row) for row in history], [("", "Sent on the employer website.")])
        connection.close()

    def test_reset_uncertain(self):
        from application_autopilot.db import connect, get_job, record_application, upsert_job
        from application_autopilot.tracking import reset_uncertain

        connection = connect(self.dir)
        with connection:
            job_id, _ = upsert_job(connection, {"source": "manual", "source_key": "u", "company": "Example Labs", "title": "AI Implementation Specialist",
                                                "url": "https://example.com/242", "description_text": "x"})
            record_application(connection, job_id, evidence_reference="", notes="Submit was clicked, but no confirmation.")
        self.assertEqual(get_job(connection, job_id)[0]["status"], "submission_unknown")
        connection.close()
        reset_uncertain(job_id, data_dir=self.dir)
        connection = connect(self.dir)
        self.assertEqual(get_job(connection, job_id)[0]["status"], "ready_for_review")
        self.assertEqual(connection.execute("SELECT COUNT(*) FROM application_history WHERE job_id = ?", (job_id,)).fetchone()[0], 0)
        connection.close()
        with self.assertRaises(ValueError):
            reset_uncertain(job_id, data_dir=self.dir)

    def test_bridge_autofill_button(self):
        folder = apply_session.session_dir(self.dir)
        folder.mkdir(parents=True)
        bridge = apply_session.Bridge(folder, self.dir)
        calls = []
        interaction.HANDLERS["autofill"] = lambda: calls.append(1) or {"filled": ["Email"], "answers": [], "attached": ["cv.pdf → Resume"], "unknown": [], "notes": [], "fields": 9}

        def dashboard():
            for _ in range(80):
                request = apply_session.read_session(self.dir).get("request")
                if request:
                    apply_session.request_autofill(self.dir)
                    for _ in range(80):
                        if apply_session.read_session(self.dir).get("autofill"):
                            break
                        time.sleep(0.05)
                    apply_session.answer(request["id"], "", False, self.dir)
                    return
                time.sleep(0.05)

        thread = threading.Thread(target=dashboard)
        thread.start()
        try:
            bridge.input("In the browser, complete the empty fields. Then press Enter: Autopilot checks again (or type CANCEL): ")
        finally:
            interaction.HANDLERS.pop("autofill", None)
        thread.join()
        self.assertEqual(calls, [1])
        result = apply_session.read_session(self.dir)["autofill"]
        self.assertTrue(result["ok"])
        self.assertTrue(any("Email" in line for line in result["lines"]))


@unittest.skipUnless(chromium_available(), "Playwright Chromium is not installed")
class QuickFillBrowserTests(AutopilotChromeTests):
    def test_attach_reuse_and_keep_open(self):  # covered by the parent class
        pass

    def test_page_never_wanders_into_other_tabs(self):
        pass

    def test_profile_open_elsewhere_is_reported(self):
        pass

    def test_autofill_and_learn_on_open_tab(self):
        from playwright.sync_api import sync_playwright

        from application_autopilot import autopilot_chrome
        from application_autopilot.application_answers import load_answer_catalog
        from application_autopilot.application_profile import save_application_profile
        from application_autopilot.db import connect, upsert_job

        save_application_profile(PrefillTests.PROFILE, self.dir)
        connection = connect(self.dir)
        with connection:
            job_id, _ = upsert_job(connection, {"source": "manual", "source_key": "q", "company": "Example Labs", "title": "AI Implementation Specialist",
                                                "url": "https://example.com/242", "description_text": "We build AI solutions."})
        connection.close()
        save_prepared_pdf(self.dir, job_id, "resume", PDF)
        import subprocess

        def cli(*args):
            env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
            finished = subprocess.run([sys.executable, "-m", "application_autopilot", "--data-dir", str(self.dir), "apply", *args, "--json"],
                                      capture_output=True, text=True, encoding="utf-8", timeout=120, env=env)
            return json.loads([line for line in finished.stdout.splitlines() if line.startswith("{")][-1])

        self.assertIn("not open", cli("autofill", str(job_id))["error"])  # Chrome not open yet
        endpoint = autopilot_chrome.ensure_running(self.dir)
        with sync_playwright() as runtime:
            browser = runtime.chromium.connect_over_cdp(endpoint)
            page = browser.contexts[0].new_page()
            page.goto((FIXTURES / "zoho_like_form.html").as_uri())
            page.bring_to_front()
            result = cli("autofill", str(job_id))
            self.assertNotIn("error", result)
            self.assertEqual(page.locator("#c4").input_value(), "Candidate")
            self.assertEqual(page.evaluate("document.getElementById('resume').files.length"), 1)
            self.assertIn("Skill Set", result["unknown"])
            page.fill("#c12", "Python, SQL, HubSpot")
            learned = cli("learn", str(job_id), "--approve")
            self.assertEqual([item["question"] for item in learned["saved"]], ["Skill Set"])
            entry = next(item for item in load_answer_catalog(self.dir)["answers"] if item["question"] == "Skill Set")
            self.assertTrue(entry["approved_for_reuse"])
            self.assertFalse(page.is_closed())  # your tab stays open

    def test_direct_link_is_opened(self):
        from playwright.sync_api import Page

        opened = []
        job = {"id": 1, "url": "https://www.talent.com/view?id=1", "application_url": "https://example-labs.zohorecruit.com/jobs/Careers/1/apply"}
        with mock.patch.object(Page, "goto", lambda page, url, **kwargs: opened.append(url) or page.set_content("<form><input></form>")):
            with ApplicationBrowserSession(job, self.dir):
                pass
        self.assertEqual(opened, [job["application_url"]])


class PostingNoteTests(unittest.TestCase):
    JOB = {"id": 242, "title": "AI Implementation Specialist", "company": "Example Labs", "url": "https://example.com/242",
           "location": "Example City, Canada", "employment_type": "Full time", "published_at": "2026-11-20T08:00:00Z",
           "description_text": "About the role\n\n\nYou design AI solutions.\n  Requirements:  Python,   cloud  "}

    def fake_client(self, notes=""):
        from application_autopilot.rxresume_applications import RxResumeApplicationsClient

        client = RxResumeApplicationsClient.__new__(RxResumeApplicationsClient)
        state = {"notes": notes, "patches": 0}
        client.get_application = lambda application_id: {"id": application_id, "notes": state["notes"]}

        def request(method, path, payload=None, **kwargs):
            state["notes"] = payload["notes"]
            state["patches"] += 1
            return {}

        client._request = request
        return client, state

    def test_note_contains_posting(self):
        from application_autopilot.tracking import application_note

        note = application_note(self.JOB, resume_pdf=Path("cv.pdf"), letter_pdf=None, applied_on="2026-11-27")
        self.assertIn("— Job posting as scraped", note)
        self.assertIn("Example City, Canada · Full time", note)
        self.assertIn("Published: 2026-11-20", note)
        self.assertIn("About the role\n\nYou design AI solutions.\nRequirements: Python, cloud", note)
        self.assertLess(note.index("CV: cv.pdf"), note.index("Job posting"))

    def test_html_only_posting_and_none(self):
        from application_autopilot.tracking import application_note, posting_text

        job = {**self.JOB, "description_text": "", "description_html": "<h2>Your tasks</h2><ul><li>Design &amp; build</li><li>Lead</li></ul><script>x()</script>"}
        self.assertEqual(posting_text(job), "Your tasks\n• Design & build\n• Lead")
        self.assertNotIn("Job posting", application_note({**self.JOB, "description_text": ""}, resume_pdf=None, letter_pdf=None))

    def test_append_once_and_backfill_only_posting(self):
        from application_autopilot.tracking import application_note

        plain = application_note({**self.JOB, "description_text": ""}, resume_pdf=None, letter_pdf=None, applied_on="2026-11-27")
        client, state = self.fake_client("Recruiter: Anna")
        self.assertTrue(client.append_notes("app", plain))
        full = application_note(self.JOB, resume_pdf=None, letter_pdf=None, applied_on="2026-11-27")
        self.assertTrue(client.append_notes("app", full))  # same note, now with posting: only the posting is added
        self.assertEqual(state["notes"].count("Applied 2026-11-27"), 1)
        self.assertEqual(state["notes"].count("Job posting as scraped"), 1)
        self.assertTrue(state["notes"].startswith("Recruiter: Anna"))
        patches = state["patches"]
        self.assertTrue(client.append_notes("app", full))
        self.assertEqual(state["patches"], patches)  # nothing added twice

    def test_html_notes_and_length_limit(self):
        from application_autopilot.rxresume_applications import NOTES_LIMIT
        from application_autopilot.tracking import application_note

        long_job = {**self.JOB, "description_text": "\n".join(f"Line {index} of a very long job posting with details." for index in range(900))}
        client, state = self.fake_client("<p>" + "older notes " * 600 + "</p>")
        note = application_note(long_job, resume_pdf=None, letter_pdf=None, applied_on="2026-11-27")
        self.assertTrue(client.append_notes("app", note))
        self.assertLessEqual(len(state["notes"]), NOTES_LIMIT)
        self.assertTrue(state["notes"].startswith("<p>older notes"))
        self.assertIn("<p>Applied 2026-11-27 · recorded by ApplyPath</p>", state["notes"])
        self.assertIn("shortened", state["notes"])
