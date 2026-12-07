"""AI check after autofill, German forms, stars/interviews, smarter follow-ups, answer coaching and the interview question bank.

Claude is never called: generate_json_text is replaced by fakes. Browser tests use
local fixture pages and are skipped when Playwright Chromium is missing.

Run from the repository root:  python -m unittest discover -s tests
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from application_autopilot import answer_coach, followups, interview_bank, role_marks  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"
PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"
QUESTIONS = """1. Background, Career Path & Motivation

Walk me through your current or most recent role. What were your main responsibilities?
What made you interested in this company specifically, and what prompted you to apply?
Why did you leave your last company?

2. Technical Skills & Tools

Do you use any AI tools in your work? Which ones specifically, and why those?

9. AI & Automation

Do you use AI tools in your day-to-day work? Which ones, and for what specifically?

10. Logistics

What are your salary expectations?
What's your earliest possible start date?

12. Questions with empathy

[at the end of the interview] Before we wrap up, is there anything about yourself that we may have misunderstood?
"""


def chromium_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as runtime:
            return Path(runtime.chromium.executable_path).exists()
    except Exception:
        return False


class TempDir(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        os.environ["APPLICATION_AUTOPILOT_DATA_DIR"] = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()


def fake_claude(responses: dict):
    """generate_json_text replacement choosing a JSON reply by operation; the Humanizer leaves text unchanged."""
    calls = []

    def fake(provider, *, system_prompt, user_content, schema_name, json_schema, max_output_tokens, operation):
        calls.append({"operation": operation, "user": json.loads(user_content) if user_content.startswith("{") else user_content, "system": system_prompt})
        if operation.startswith("humanize"):
            payload = json.loads(user_content) if user_content.startswith("{") else {}
            text = payload.get("text") or payload.get("draft") or ""
            return json.dumps({"text": text, "rewritten": text, "changes": [], "notes": "nothing to change"}), "fake"
        reply = responses[operation]
        return json.dumps(reply(json.loads(user_content)) if callable(reply) else reply), "fake"

    fake.calls = calls
    return fake


# ---------------------------------------------------------------- interview question bank
class QuestionBankTests(TempDir):
    def test_import_categorises_and_merges_duplicates(self):
        result = interview_bank.import_text(QUESTIONS, directory=self.dir)
        items = interview_bank.load_bank(self.dir)
        self.assertEqual(result["merged"], 1)  # the two AI-tools questions
        ai = next(item for item in items if "AI tools" in item["question"])
        self.assertEqual(len(ai["aliases"]), 1)
        self.assertEqual(next(item for item in items if "salary" in item["question"])["category"], "Logistics")
        self.assertTrue(any(item["question"].startswith("Before we wrap up") for item in items))  # "[at the end…]" prefix removed
        self.assertTrue(all("interview" in item["sources"][0] for item in items))
        seeded = interview_bank.seed_common_questions(self.dir)
        items = interview_bank.load_bank(self.dir)
        company = next(item for item in items if item["question"].startswith("What made you interested"))
        self.assertIn("Why are you interested in this role and our company?", company["aliases"])
        self.assertIn("When could you start?", next(item for item in items if "earliest" in item["question"])["aliases"])
        self.assertFalse(any(item["question"] == "What are your salary expectations?" and item["sources"] == ["Autopilot common questions"] for item in items))
        self.assertGreater(seeded, 5)
        again = interview_bank.import_text(QUESTIONS, directory=self.dir)
        self.assertEqual(again["added"], 0)

    def test_answers_versions_merge(self):
        entry, _ = interview_bank.add_question("Tell me about a conflict with a peer.", category="Behavioral", directory=self.dir)
        interview_bank.update_entry(entry["id"], my_answer="First version", directory=self.dir)
        updated = interview_bank.update_entry(entry["id"], my_answer="Second version", directory=self.dir)
        self.assertEqual(updated["versions"][-1]["text"], "First version")
        other, _ = interview_bank.add_question("Describe a disagreement with your manager.", directory=self.dir)
        interview_bank.update_entry(other["id"], my_answer="Other answer", directory=self.dir)
        kept = interview_bank.merge_entries(entry["id"], other["id"], self.dir)
        self.assertIn("Describe a disagreement with your manager.", kept["aliases"])
        self.assertEqual(len(interview_bank.load_bank(self.dir)), 1)
        self.assertEqual(kept["versions"][-1]["merged_from"], "Describe a disagreement with your manager.")


# ---------------------------------------------------------------- answer coaching
class AnswerCoachTests(TempDir):
    FACTS = {"experience": [{"company": "Example Labs", "summary": "Coordinated project tasks for five teams"}]}

    def test_review_returns_feedback_and_drops_invented_numbers(self):
        fake = fake_claude({"review interview answer": {
            "score": 6, "verdict": "Solid but vague", "strengths": ["Clear example"], "issues": ["No result"], "unsupported": [],
            "ask_me": ["Which tool did you use?"],
            "improved": "At Example Labs I coordinated project tasks for five teams.",
            "alternative": "I cut errors by 47% across 300 projects.",  # invented numbers: must be dropped
        }})
        with mock.patch("application_autopilot.ai_provider.generate_json_text", fake):
            result = answer_coach.review_answer("Messiest dataset?", "I cleaned a big dataset.", facts=self.FACTS, kind="interview")
        self.assertEqual(result["score"], 6)
        self.assertIn("five teams", result["improved"])
        self.assertEqual(result["alternative"], "")
        self.assertTrue(any("47" in note for note in result["notes"]))

    def test_draft_refuses_personal_questions_without_notes(self):
        with self.assertRaises(answer_coach.CoachError):
            answer_coach.draft_interview_answer("What are your salary expectations?", facts=self.FACTS)

    def test_draft_uses_notes(self):
        fake = fake_claude({"draft interview answer": lambda payload: {
            "answer": f"I used Jira for {payload['my_notes']}. [add: team size]", "basis": "notes", "gaps": ["team size"], "ask_me": []}})
        with mock.patch("application_autopilot.ai_provider.generate_json_text", fake):
            result = answer_coach.draft_interview_answer("Jira?", facts=self.FACTS, my_notes="the reporting models")
        self.assertIn("reporting models", result["answer"])
        self.assertEqual(result["gaps"], ["team size"])


# ---------------------------------------------------------------- stars and interviews
class RoleMarksTests(TempDir):
    def test_star_and_sort(self):
        role_marks.set_star(2, True, self.dir)
        jobs = [{"id": 1}, {"id": 2}, {"id": 3}]
        self.assertEqual([job["id"] for job in role_marks.stars_first(jobs, self.dir)], [2, 1, 3])
        self.assertFalse(role_marks.toggle_star(2, self.dir))
        self.assertEqual(role_marks.starred_ids(self.dir), set())

    def test_interviews_with_and_without_date(self):
        today = date(2026, 12, 1)
        role_marks.add_interview(5, stage="Recruiter screen", directory=self.dir)  # date not known yet
        role_marks.add_interview(5, on="2026-12-03", at="10:30", stage="Hiring manager", format="Video call", directory=self.dir)
        jobs = [{"id": 5, "title": "Customer Success Analyst", "company": "Example Labs"}]
        rows = role_marks.interview_rows(jobs, role_marks.load_marks(self.dir), today)
        self.assertEqual(rows[0]["date"], "2026-12-03")
        self.assertEqual(rows[1]["state"], "Date to be confirmed")
        ics = role_marks.ics_calendar(rows)
        self.assertIn("DTSTART:20261203T103000", ics)
        self.assertEqual(ics.count("BEGIN:VEVENT"), 1)
        with self.assertRaises(ValueError):
            role_marks.add_interview(5, on="next week", directory=self.dir)


# ---------------------------------------------------------------- smarter follow-ups
class SmarterFollowupTests(TempDir):
    def test_learned_timing_from_replies(self):
        jobs, log = [], {}
        for index, days in enumerate((3, 4, 5, 6, 8, 12), start=1):
            jobs.append({"id": index, "status": "screening", "latest_applied_on": "2026-10-01",
                         "status_updated_at": (date(2026, 10, 1) + timedelta(days=days)).isoformat()})
        jobs.append({"id": 99, "status": "submitted_verified", "latest_applied_on": "2026-10-01"})
        stats = followups.response_stats(jobs, log, today=date(2026, 11, 1))
        self.assertEqual(stats["responded"], 6)
        self.assertEqual(stats["response_rate"], 86)
        wait, why = followups.learned_follow_up_days(stats, 10)
        self.assertEqual(wait, 8)  # 60th percentile is 6 days, plus 2
        self.assertIn("Learned from 6", why)
        few, why = followups.learned_follow_up_days(followups.response_stats(jobs[:2], log), 10)
        self.assertEqual(few, 10)

    def test_replies_and_follow_up_effectiveness(self):
        followups.record_followup(1, "follow_up", date(2026, 10, 15), directory=self.dir)
        followups.record_reply(1, "rejection", date(2026, 10, 20), directory=self.dir)
        jobs = [{"id": 1, "status": "submitted_verified", "latest_applied_on": "2026-10-01"}]
        stats = followups.response_stats(jobs, followups.load_followup_log(self.dir), today=date(2026, 11, 20))
        self.assertEqual(stats["follow_up_reply_rate"], 100)
        self.assertEqual(stats["kinds"], {"rejection": 1})
        with self.assertRaises(ValueError):
            followups.record_reply(1, "maybe", date(2026, 10, 20), directory=self.dir)

    def test_interview_reminders_thank_you_and_ghosting(self):
        today = date(2026, 12, 10)
        role_marks.add_interview(1, on="2026-12-12", directory=self.dir)
        role_marks.add_interview(2, on="2026-12-08", with_whom="Anna", directory=self.dir)
        jobs = [
            {"id": 1, "title": "A", "company": "A", "status": "interview", "latest_applied_on": "2026-11-20"},
            {"id": 2, "title": "B", "company": "B", "status": "interview", "latest_applied_on": "2026-11-10"},
            {"id": 3, "title": "C", "company": "C", "status": "submitted_verified", "latest_applied_on": "2026-10-01"},
        ]
        log = {"3": [{"kind": "follow_up", "sent_on": "2026-10-15"}, {"kind": "follow_up", "sent_on": "2026-10-25"}]}
        rows = {row["job_id"]: row for row in followups.followup_queue(jobs, log, today=today, marks=role_marks.load_marks(self.dir))}
        self.assertEqual(rows[1]["action"], "prepare")
        self.assertEqual(rows[2]["action"], "thank_you")
        self.assertIn("2026-12-08", rows[2]["state"])
        self.assertTrue(rows[3]["ghosted"])
        self.assertEqual(rows[3]["state"], "Follow-ups done")
        draft = followups.draft_message(rows[2], kind="thank_you", recipient="Anna")
        self.assertTrue(draft["body"].startswith("Hello Anna,"))

    def test_goal_and_weekly_activity(self):
        today = date(2026, 12, 10)  # a Thursday
        jobs = [{"id": index, "status": "submitted_verified", "latest_applied_on": (today - timedelta(days=offset)).isoformat()}
                for index, offset in enumerate((0, 1, 2, 7, 8, 9), start=1)]
        goal = followups.goal_progress(jobs, 3, today=today)
        self.assertEqual(goal["this_week"], 3)
        self.assertEqual(goal["streak"], 2)
        weekly = followups.weekly_activity(jobs, {}, weeks=4, today=today)
        self.assertEqual(sum(item["applications"] for item in weekly), 6)


class BridgeAICheckTests(TempDir):
    def test_dashboard_button_runs_the_ai_check(self):
        from application_autopilot import apply_session, form_ai_check, interaction

        folder = apply_session.session_dir(self.dir)
        folder.mkdir(parents=True)
        bridge = apply_session.Bridge(folder, self.dir)
        interaction.HANDLERS["ai_check"] = lambda: {"lines": ["🤖 AI filled 1 question(s): Skills → Salesforce"]}
        try:
            apply_session.request_autofill(self.dir, mode="ai_check")
            bridge._maybe_autofill()
        finally:
            interaction.HANDLERS.pop("ai_check", None)
        state = json.loads((folder / "session.json").read_text())
        self.assertEqual(state["autofill"]["mode"], "ai_check")
        self.assertIn("AI filled", state["autofill"]["lines"][0])
        self.assertEqual(form_ai_check.load_settings(self.dir)["after_autofill"], "ask")
        form_ai_check.save_settings("always", self.dir)
        self.assertEqual(form_ai_check.load_settings(self.dir)["after_autofill"], "always")


# ---------------------------------------------------------------- AI check after autofill (browser)
@unittest.skipUnless(chromium_available(), "Playwright Chromium is not installed")
class FormAICheckBrowserTests(TempDir):
    PROFILE = {"full_name": "Example Candidate", "first_name": "Example", "last_name": "Candidate", "email": "candidate@example.test",
               "phone": "+1 202 555 0100", "city": "Example City", "postal_code": "12345", "street_address": "10 Example Street", "country": "Canada"}

    def setUp(self):
        super().setUp()
        from playwright.sync_api import sync_playwright

        from application_autopilot.browser_apply import ApplicationBrowserSession

        self.session = ApplicationBrowserSession({"url": "https://example.com/job"}, self.dir)
        self.session._playwright = sync_playwright().start()
        self.session._context = self.session._playwright.chromium.launch_persistent_context(str(self.dir / "profile"), headless=True)
        self.session.page = self.session._context.pages[0] if self.session._context.pages else self.session._context.new_page()
        self.session._known_pages.update(id(page) for page in self.session._context.pages)
        self.session.page.goto((FIXTURES / "german_form.html").as_uri())
        self.resume = self.dir / "20261129_Candidate_Example_Beispiel_Data_Analyst_Lebenslauf.pdf"
        self.letter = self.dir / "20261129_Candidate_Example_Beispiel_Data_Analyst_Anschreiben.pdf"
        self.resume.write_bytes(PDF)
        self.letter.write_bytes(PDF)

    def tearDown(self):
        self.session.close()
        super().tearDown()

    def test_german_form_prefill_uploads_and_submit_words(self):
        from application_autopilot import form_prefill

        page = self.session.page
        blank = {"id": "b1", "question": "Zweiter Vorname", "aliases": [], "answer": "[leave blank]", "language": "German", "approved_for_reuse": True}
        report = form_prefill.prefill(self.session, self.PROFILE, catalog={"answers": [blank]}, language="german",
                                      resume_pdf=self.resume, letter_pdf=self.letter)
        self.assertEqual(page.locator("#mittel").input_value(), "")  # approved "leave blank": skipped, not asked again
        self.assertNotIn("Zweiter Vorname", report["unknown"])
        self.assertIn("Zweiter Vorname", report["answers"])
        self.assertEqual(page.locator("#name").input_value(), "Example Candidate")
        self.assertEqual(page.locator("#mail").input_value(), "candidate@example.test")
        self.assertTrue(page.locator("#tel").input_value().startswith("+1"))
        self.assertEqual(page.locator("#ort").input_value(), "Example City")
        self.assertEqual(page.locator("#plz").input_value(), "12345")
        self.assertEqual(page.locator("#strasse").input_value(), "10 Example Street")
        # CV and letter together into "Bewerbungsunterlagen"; never into the photo or certificates slot
        self.assertEqual(page.evaluate("document.getElementById('docs').files.length"), 2)
        self.assertEqual(page.evaluate("document.getElementById('foto').files.length"), 0)
        self.assertEqual(page.evaluate("document.getElementById('zeugnis').files.length"), 0)
        self.assertFalse(page.locator("#dsgvo").is_checked())
        self.assertIn("Warum möchten Sie bei uns arbeiten?", report["unknown"])
        self.assertEqual(self.session.submit_button_count(), 1)  # "Bewerbung absenden"

    def test_ai_check_fills_gaps_flags_and_learns(self):
        from application_autopilot import form_ai_check, form_prefill
        from application_autopilot.application_answers import load_answer_catalog

        form_prefill.prefill(self.session, self.PROFILE, catalog={"answers": []}, language="german", resume_pdf=self.resume)

        def decide(payload):
            sent = {field["question"]: field for field in payload["form_fields"]}
            self.assertNotIn("Gehaltsvorstellung (brutto/Jahr)", sent)  # personal: never sent
            self.assertNotIn("E-Mail-Adresse", sent)  # contact details: never sent
            self.assertEqual(payload["form_language"], "German")
            items = []
            for question, field in sent.items():
                if question.startswith("Warum"):
                    items.append({"token": field["token"], "action": "fill", "value": "Ich arbeite gern an klaren, gut organisierten Projekten.", "reason": "", "basis": "CV", "category": "Motivation and role fit"})
                elif question.startswith("Welche CRM"):
                    items.append({"token": field["token"], "action": "fill", "value": "HubSpot, Salesforce", "reason": "", "basis": "skills", "category": "Skills and tools"})
                elif question == "Deutschkenntnisse":
                    items.append({"token": field["token"], "action": "user", "value": "", "reason": "German level not confirmed", "basis": "", "category": "Languages"})
                elif question == "Aktuelle Position":
                    items.append({"token": field["token"], "action": "flag", "value": "Project Coordinator", "reason": "Typo", "basis": "CV", "category": "Other"})
                else:
                    items.append({"token": field["token"], "action": "keep", "value": "", "reason": "", "basis": "", "category": "Other"})
            return {"fields": items}

        fake = fake_claude({"form AI check": decide})
        with mock.patch("application_autopilot.ai_provider.generate_json_text", fake):
            report = form_ai_check.run_check(self.session, job={"id": 7, "title": "Operations Analyst", "company": "Beispiel GmbH", "description_text": "CRM"},
                                             language="German", directory=self.dir, facts={"skills": ["HubSpot", "Salesforce"]})
        page = self.session.page
        self.assertEqual(page.locator("#motivation").input_value(), "Ich arbeite gern an klaren, gut organisierten Projekten.")
        self.assertEqual(page.locator("#crm").input_value(), "HubSpot, Salesforce")
        self.assertEqual(page.locator("#titel").input_value(), "Project Coordinatr")  # flagged, never overwritten
        self.assertEqual(report["flagged"][0]["suggestion"], "Project Coordinator")
        self.assertEqual(page.locator("#gehalt").input_value(), "")
        self.assertTrue(any(item["question"].startswith("Gehaltsvorstellung") for item in report["for_you"]))
        catalog = load_answer_catalog(self.dir)
        drafts = [item for item in catalog["answers"] if item.get("source") == "ai_form_fill"]
        self.assertEqual(len(drafts), 2)
        self.assertFalse(any(item["approved_for_reuse"] for item in drafts))
        self.assertTrue(any(item["question"] == "Deutschkenntnisse" for item in catalog["answers"]))
        # you change one AI answer before submitting (adding Zoho CRM): it is learned as a correction
        page.fill("#crm", "")
        page.fill("#crm", "HubSpot, Salesforce, Zoho CRM")
        outcome = form_ai_check.learn_from_final(self.session, self.dir)
        self.assertEqual(outcome["kept"], ["Warum möchten Sie bei uns arbeiten?"])
        self.assertEqual(outcome["corrected"], {"Welche CRM-Software nutzen Sie?": "HubSpot, Salesforce, Zoho CRM"})
        stats = form_ai_check.memory_stats(self.dir)
        self.assertEqual((stats["kept"], stats["corrected"], stats["keep_rate"]), (1, 1, 50))
        examples = form_ai_check.relevant_examples(["Welche CRM-Software kennen Sie?"], {"answers": []}, form_ai_check.load_memory(self.dir))
        self.assertEqual(examples["past_corrections"][0]["candidate_changed_to"], "HubSpot, Salesforce, Zoho CRM")

    def test_german_confirmation_is_detected(self):
        page = self.session.page
        page.fill("#name", "Example Candidate")
        page.fill("#mail", "candidate@example.test")
        verified, reference = self.session.click_submit_and_confirm()
        self.assertTrue(verified)
        self.assertTrue(reference.startswith("employer-confirmation:"))


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------- interview history (2026-11-29 evening)
class InterviewHistoryTests(TempDir):
    def test_counts_companies_people_and_rejection_after_interview(self):
        jobs = [
            {"id": 1, "title": "Operations Analyst", "company": "Example Labs GmbH", "status": "rejected"},
            {"id": 2, "title": "Customer Success Analyst", "company": "Example Labs Group", "status": "interview"},
            {"id": 3, "title": "BI Analyst", "company": "Beta AG", "status": "offer"},
        ]
        role_marks.log_past_interviews(1, 2, dates=["2026-10-01", "2026-10-08"], with_whom="Anna, Ben", stage="Hiring manager", company="Example Labs GmbH", directory=self.dir)
        role_marks.add_interview(2, on="2026-12-20", with_whom="Carla", company="Example Labs Group", directory=self.dir)
        role_marks.log_past_interviews(3, 1, with_whom="Dana", company="Beta AG", directory=self.dir)
        marks = role_marks.load_marks(self.dir)
        history = role_marks.interview_history(jobs, marks, today=date(2026, 12, 1))
        example_labs = next(row for row in history if row["company"] in {"Example Labs GmbH", "Example Labs Group"})
        self.assertEqual((example_labs["done"], example_labs["upcoming"]), (2, 1))  # two roles, one company
        self.assertEqual(example_labs["people"], ["Anna", "Ben", "Carla"])
        self.assertTrue(example_labs["rejected_after_interview"])
        stats = role_marks.interview_stats(history)
        self.assertEqual((stats["companies"], stats["done"], stats["offers"], stats["rejected_after_interview"]), (2, 3, 1, 1))
        self.assertTrue(role_marks.rejected_after_interview(jobs[0], marks))
        before = role_marks.interviewed_before("Example Labs", marks, exclude_job_id=2)
        self.assertEqual([item["date"] for item in before], ["2026-10-01", "2026-10-08"])
        self.assertEqual(len(role_marks.company_history("example labs gmbh", jobs, marks)), 3)
        with self.assertRaises(ValueError):
            role_marks.log_past_interviews(1, 1, dates=["last week"], directory=self.dir)


# ---------------------------------------------------------------- job portals
class JobPortalTests(TempDir):
    BUILTIN = [{"id": "board_one", "name": "Example Board One", "url": "https://jobs.example/one"},
               {"id": "board_two", "name": "Example Board Two", "url": "https://jobs.example/two"}]

    def test_priority_order_and_custom_portals(self):
        from application_autopilot import job_portals

        portal = job_portals.add_portal("Example Jobs", "https://jobs.example/jobs", search_template="https://jobs.example/jobs?q={keyword}&l={location}",
                                        tier="top", directory=self.dir)
        names = [item["name"] for item in job_portals.all_portals(self.BUILTIN, self.dir)]
        self.assertEqual(names[0], "Example Jobs")
        job_portals.move("board_two", -1, self.BUILTIN, self.dir)
        names = [item["name"] for item in job_portals.all_portals(self.BUILTIN, self.dir)]
        self.assertEqual(names, ["Example Jobs", "Example Board Two", "Example Board One"])
        job_portals.remove_portal("board_one", self.dir)  # built-in: hidden, not deleted
        self.assertNotIn("Example Board One", [item["name"] for item in job_portals.all_portals(self.BUILTIN, self.dir, include_hidden=False)])
        url = job_portals.search_url({**portal, "tier": "top"}, "Customer Success Analyst", "local", location="Example City")
        self.assertEqual(url, "https://jobs.example/jobs?q=Customer+Success+Analyst&l=Example+City")
        with self.assertRaises(ValueError):
            job_portals.add_portal("Broken", "not a url", directory=self.dir)

    def test_talentglade_board(self):
        from application_autopilot import sources

        listing = {"company": {"slug": "example-labs", "name": "Example Labs", "brand_name": "Example Labs"}, "jobs": [
            {"public_id": "a" * 32, "title": "Customer Success Analyst", "city": "Example City", "country_code": "CA", "workplace_type": "hybrid", "published_at": "2026-11-20T10:00:00Z"},
            {"public_id": "b" * 32, "title": "Closed role", "city": "Example City"},
        ]}
        details = {"a" * 32: {"public_id": "a" * 32, "title": "Customer Success Analyst (m/w/d)", "description_html": "<p>HubSpot and Salesforce</p>", "city": "Example City", "country_code": "CA"},
                   "b" * 32: {"public_id": "c" * 32, "closed_title": "Closed role", "description_html": "<p>another job</p>"}}

        def fake_fetch(url):
            if "type=jobs" in url:
                return listing
            return details[url.rsplit("job_id=", 1)[1]]

        with mock.patch.object(sources, "_fetch_json", fake_fetch):
            records = sources.talentglade_jobs("acme")
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["url"], f"https://acme.talentglade.com/apply/{'a' * 32}")
        self.assertEqual(records[0]["company"], "Example Labs")
        self.assertEqual(records[0]["description_text"].strip(), "HubSpot and Salesforce")
        self.assertIn("TalentGlade", sources.BOARD_PROVIDERS)

    def test_portal_results_page(self):
        from application_autopilot import sources

        page = """<html><body>
          <a href="/job/customer-success-analyst-example-city-123456/">Customer Success Analyst</a>
          <a href="/job/project-coordinator-another-city-654321/">Project Coordinator</a>
          <a href="/suche/?fulltext=customer+success&page=2">Next</a>
          <a href="https://elsewhere.example/job/1/">Other site</a>
          <a href="/datenschutz/">Datenschutz</a></body></html>"""
        fetched = []

        def fake_scrape(url):
            fetched.append(url)
            return {"source": "public_job_page", "source_key": url, "company": "Example Labs", "title": url.rsplit("/", 2)[1], "location": "Example City", "url": url,
                    "description_html": "", "description_text": "CRM", "published_at": "", "source_payload": {}}

        with mock.patch.object(sources, "_fetch_public_job_page", lambda url: ("https://www.stellenanzeigen.de/suche/?fulltext=customer+success", page)), \
             mock.patch.object(sources, "scrape_job_posting_url", fake_scrape):
            records, notes = sources.portal_results_jobs("https://www.stellenanzeigen.de/suche/?fulltext=customer+success", limit=5, portal="stellenanzeigen.de")
        self.assertEqual(fetched, ["https://www.stellenanzeigen.de/job/customer-success-analyst-example-city-123456/", "https://www.stellenanzeigen.de/job/project-coordinator-another-city-654321/"])
        self.assertEqual({record["source"] for record in records}, {"job_portal"})
        self.assertEqual(records[0]["source_payload"]["portal"], "stellenanzeigen.de")


# ---------------------------------------------------------------- bug 2026-11-29: "Mark as applied" on a role moved back to Ready for review
class MarkAppliedRestoreTests(TempDir):
    def test_restores_an_applied_role_that_was_moved_back(self):
        from application_autopilot import tracking
        from application_autopilot.db import connect, record_application, update_status, upsert_job

        connection = connect(self.dir)
        with connection:
            job_id, _ = upsert_job(connection, {"source": "manual", "source_key": "k", "company": "Example Company", "title": "Project Coordinator (w/m/d)",
                                                "url": "https://example.com/245", "description_text": "Salesforce"})
            record_application(connection, job_id, (date.today() - timedelta(days=3)).isoformat(), evidence_reference="Marked as applied in the dashboard")
            update_status(connection, job_id, "ready_for_review")  # e.g. a batch move after applying
        connection.close()
        fake_sync = mock.Mock(return_value={"steps": ["Reactive Resume: already Applied"], "warnings": []})
        with mock.patch.object(tracking, "sync_tracker_record", fake_sync), \
             mock.patch("application_autopilot.draft_queue.ensure_named_documents", lambda job, directory: {}), \
             mock.patch("application_autopilot.draft_queue.prepared_documents", lambda job_id, directory: {"resume": None, "letter": None}):
            for chosen in (date.today(), date.today() - timedelta(days=3)):  # today (six-month rule) and the same day (duplicate row)
                connection = connect(self.dir)
                with connection:
                    update_status(connection, job_id, "ready_for_review")
                connection.close()
                result = tracking.mark_applied(job_id, applied_on=chosen.isoformat(), data_dir=self.dir)
                connection = connect(self.dir)
                status = connection.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()["status"]
                rows = connection.execute("SELECT COUNT(*) FROM application_history WHERE job_id = ?", (job_id,)).fetchone()[0]
                connection.close()
                self.assertEqual(status, "submitted_verified")
                self.assertEqual(rows, 1)  # no second application row
                self.assertIn("restored it to Applied", result["steps"][0])


class LeaveBlankAnswerTests(TempDir):
    def test_leave_blank_answers_and_set_answer(self):
        from application_autopilot import application_answers as answers

        self.assertTrue(answers.is_leave_blank(" [Leave Blank] "))
        self.assertTrue(answers.is_leave_blank("(leer lassen)"))
        self.assertFalse(answers.is_leave_blank("blank stare"))
        entry = answers.save_pending_question("Middle name", language="English", data_dir=self.dir)
        with self.assertRaises(ValueError):
            answers.set_answer(entry["id"], "", approve=True, data_dir=self.dir)
        saved = answers.set_answer(entry["id"], "", approve=True, leave_blank=True, data_dir=self.dir)
        self.assertEqual((saved["answer"], saved["approved_for_reuse"]), (answers.LEAVE_BLANK, True))
        match = answers.matching_answer("Middle name", answers.load_answer_catalog(self.dir), language="English")
        self.assertTrue(answers.is_leave_blank(match["answer"]))
        own = answers.set_answer(entry["id"], "  Karl  ", data_dir=self.dir)
        self.assertEqual((own["answer"], own["approved_for_reuse"], own["review_state"]), ("Karl", False, "needs_review"))


class SavedForLaterTests(TempDir):
    def test_park_remind_and_bring_back(self):
        from application_autopilot import saved_for_later as later

        self.assertEqual(later.park([3, 4, 4], reason="Discover · Python scan", directory=self.dir), 2)
        self.assertEqual(later.park([3], note="check salary", revisit_on="2026-12-05", directory=self.dir), 0)  # keeps its saved date
        entries = later.load(self.dir)
        self.assertEqual(later.parked_ids(entries=entries), {3, 4})
        self.assertEqual(entries["3"]["note"], "check salary")
        self.assertEqual(later.due(entries, today=date(2026, 12, 5)), {3})
        self.assertEqual(later.due(entries, today=date(2026, 12, 4)), set())
        ages = later.ages({"saved_at": "2026-11-30T10:00:00+00:00"}, {"published_at": "2026-10-01"}, today=date(2026, 12, 10))
        self.assertEqual((ages["saved_days"], ages["posted_days"]), (10, 70))
        with self.assertRaises(ValueError):
            later.update(4, revisit_on="soon", directory=self.dir)
        self.assertEqual(later.unpark([3, 99], self.dir), 1)
        self.assertEqual(later.parked_ids(self.dir), {4})


class LiveSessionMarkAppliedTests(TempDir):
    def test_mark_applied_closes_only_the_current_role(self):
        from application_autopilot import apply_session

        folder = apply_session.session_dir(self.dir)
        folder.mkdir(parents=True)
        bridge = apply_session.Bridge(folder, self.dir)
        bridge.current_job = 6
        apply_session.request_mark_applied(5, self.dir)  # meant for another role: ignored
        bridge._check_marked_applied()
        bridge.current_job = 5
        with self.assertRaises(apply_session.MarkedApplied):
            bridge.request("text", "Type SUBMIT 5:", [])
        bridge._check_marked_applied()  # the same order is used once only


@unittest.skipUnless(chromium_available(), "Playwright Chromium is not installed")
class ChoiceQuestionTests(TempDir):
    PERMIT = "Haben Sie eine gültige Arbeitserlaubnis für das Land, in dem Sie sich bewerben?"

    def setUp(self):
        super().setUp()
        from playwright.sync_api import sync_playwright

        from application_autopilot.browser_apply import ApplicationBrowserSession

        self.session = ApplicationBrowserSession({"url": "https://example.com/job"}, self.dir)
        self.session._playwright = sync_playwright().start()
        self.session._context = self.session._playwright.chromium.launch_persistent_context(str(self.dir / "profile"), headless=True)
        self.session.page = self.session._context.pages[0] if self.session._context.pages else self.session._context.new_page()
        self.session._known_pages.update(id(page) for page in self.session._context.pages)
        self.session.page.goto((FIXTURES / "choices_form.html").as_uri())

    def tearDown(self):
        self.session.close()
        super().tearDown()

    def checked(self, selector):
        return self.session.page.evaluate(f"document.querySelector('{selector}').checked")

    def test_learn_preselect_and_tick(self):
        from application_autopilot import form_prefill
        from application_autopilot import application_answers as answers

        report = form_prefill.prefill(self.session, {}, catalog={"answers": []}, language="german")
        self.assertEqual(report["choices"][self.PERMIT], {"choices": ["Ja", "Nein"], "choice_type": "single"})
        self.assertEqual(report["choices"]["Which tools do you use?"], {"choices": ["Python", "SQL", "R"], "choice_type": "multi"})
        self.assertEqual(report["choices"]["I am willing to relocate"]["choice_type"], "toggle")
        self.assertFalse(any("Datenschutz" in question for question in report["unknown"]))  # consent is never a question to fill
        ids = {}
        for question in report["unknown"]:
            ids[question] = answers.save_pending_question(question, language="German", data_dir=self.dir, **report["choices"].get(question, {}))["id"]
        stored = {item["question"]: item for item in answers.load_answer_catalog(self.dir)["answers"] if item["language"] == "German"}
        self.assertEqual(stored[self.PERMIT]["choices"], ["Ja", "Nein"])
        # learning: you pick in the browser, Autopilot reads it back before submit
        self.session.page.click("text=Nein")
        self.assertEqual(form_prefill.typed_answers(self.session)[self.PERMIT], "Nein")
        # preselect in the Answer library, approve, and the next form is ticked for you
        answers.set_answer(ids[self.PERMIT], "Ja", approve=True, data_dir=self.dir)
        answers.set_answer(ids["Which tools do you use?"], "Python | SQL", approve=True, data_dir=self.dir)
        answers.set_answer(ids["I am willing to relocate"], "Yes", approve=True, data_dir=self.dir)
        self.session.page.reload()
        report = form_prefill.prefill(self.session, {}, catalog=answers.load_answer_catalog(self.dir), language="german")
        self.assertTrue(self.checked("input[name=permit][value=y]"))
        self.assertTrue(self.checked("input[value=py]") and self.checked("input[value=sql]"))
        self.assertFalse(self.checked("input[value=r]"))
        self.assertTrue(self.checked("#relocate"))
        self.assertFalse(self.checked("#consent"))
        self.assertEqual(report["unknown"], [])


@unittest.skipUnless(chromium_available(), "Playwright Chromium is not installed")
class FormHelperNextSubmitTests(TempDir):
    """Form helper: ⏭ Next page presses the one Weiter button (never Submit); Submit is a separate, confirmed step."""

    def setUp(self):
        super().setUp()
        from playwright.sync_api import sync_playwright

        from application_autopilot.browser_apply import ApplicationBrowserSession

        self.session = ApplicationBrowserSession({"url": "https://example.com/job"}, self.dir)
        self.session._playwright = sync_playwright().start()
        self.session._context = self.session._playwright.chromium.launch_persistent_context(str(self.dir / "profile"), headless=True)
        self.session.page = self.session._context.pages[0] if self.session._context.pages else self.session._context.new_page()
        self.session._known_pages.update(id(page) for page in self.session._context.pages)
        self.session.page.goto((FIXTURES / "multistep_form.html").as_uri())

    def tearDown(self):
        self.session.close()
        super().tearDown()

    def test_next_then_submit(self):
        from application_autopilot.browser_apply import BrowserApplyError

        page = self.session.page
        self.assertEqual([item["name"] for item in self.session.next_button_candidates()], ["Weiter"])  # not "Zurück"
        self.assertEqual(self.session.submit_button_count(), 0)  # the Submit button is on the hidden step
        step = self.session.click_next()
        self.assertEqual(step["clicked"], "Weiter")
        self.assertTrue(step["moved"])
        self.assertTrue(page.locator("#stadt").is_visible())
        with self.assertRaises(BrowserApplyError) as caught:  # last page: Next never presses "Bewerbung absenden"
            self.session.click_next()
        self.assertIn("last page", str(caught.exception))
        self.assertEqual(self.session.submit_button_count(), 1)
        verified, evidence = self.session.click_submit_and_confirm()
        self.assertTrue(verified)
        self.assertTrue(evidence.startswith("employer-confirmation:"))


class SubmitBridgeTests(TempDir):
    def test_submit_only_while_waiting_on_form(self):
        import time as _time

        from application_autopilot import apply_session as sessions
        from application_autopilot import interaction

        folder = sessions.session_dir(self.dir)
        folder.mkdir(parents=True, exist_ok=True)
        bridge = sessions.Bridge(folder, self.dir)
        bridge.current_job = 7
        sessions.request_submit(7, self.dir)
        bridge._check_submit()  # not waiting on the form: dropped with a message, never acted on later
        state = sessions._read_json(folder / "session.json", {})
        self.assertEqual(state["autofill"]["mode"], "submit")
        self.assertFalse(state["autofill"]["ok"])
        bridge._check_submit()  # same order again: ignored
        sessions.request_submit(8, self.dir)  # another job: ignored
        interaction.SUBMIT_WAIT["ready"] = True
        try:
            bridge._check_submit()
            sessions.request_submit(7, self.dir)
            with self.assertRaises(interaction.SubmitRequested):
                bridge._check_submit()
            order = sessions._read_json(folder / "submit.json", {})  # a stale press (Autopilot was busy) is dropped
            order.update(id="old", ts=_time.time() - 60)
            sessions._write_json(folder / "submit.json", order)
            bridge._check_submit()
        finally:
            interaction.SUBMIT_WAIT["ready"] = False

    def test_wait_on_form_returns_submit_now(self):
        import builtins

        from application_autopilot import interaction

        original = builtins.input

        def pressed(prompt=""):
            self.assertTrue(interaction.SUBMIT_WAIT["ready"])
            raise interaction.SubmitRequested()

        builtins.input = pressed
        try:
            self.assertEqual(interaction.wait_on_form("In the browser…"), interaction.SUBMIT_NOW)
        finally:
            builtins.input = original
        self.assertFalse(interaction.SUBMIT_WAIT["ready"])

    def test_next_mode_and_cleanup(self):
        from application_autopilot import apply_session as sessions

        sessions.request_next_page(self.dir)
        order = sessions._read_json(sessions.session_dir(self.dir) / "autofill.json", {})
        self.assertEqual(order["mode"], "next")


class TrackerPullTests(TempDir):
    """What you mark in the Reactive Resume app (phone) arrives here: rejected, interview (+ dates), no response, applied."""

    def setUp(self):
        super().setUp()
        from application_autopilot.db import connect, record_application, set_integration_sync, upsert_job

        connection = connect(self.dir)
        with connection:
            self.ids = {}
            for key, title in (("a", "Project Coordinator"), ("b", "Program Coordinator"), ("c", "Operations Specialist"), ("d", "Operations Analyst")):
                job_id, _ = upsert_job(connection, {"source": "manual", "source_key": key, "company": f"Firma {key.upper()}", "title": title,
                                                    "url": f"https://example.com/jobs/{key}", "description_text": "SQL"})
                self.ids[key] = job_id
            for key in ("a", "b", "c"):
                record_application(connection, self.ids[key], (date.today() - timedelta(days=12)).isoformat(), evidence_reference=f"ref-{key}")
                set_integration_sync(connection, "rxresume", self.ids[key], "synced", external_id=f"rx-{key}")
        connection.close()
        self.apps = [
            {"id": "rx-a", "status": "closed", "closedReason": "not-selected", "updatedAt": "2026-11-20T10:00:00Z", "appliedAt": "2026-11-20T10:00:00Z"},
            {"id": "rx-b", "status": "interview", "closedReason": None, "updatedAt": "2026-11-25T10:00:00Z", "appliedAt": "2026-11-20T10:00:00Z"},
            {"id": "rx-c", "status": "closed", "closedReason": "no-response", "updatedAt": "2026-11-26T10:00:00Z", "appliedAt": "2026-11-20T10:00:00Z"},
            {"id": "rx-d", "status": "applied", "closedReason": None, "updatedAt": "2026-11-27T10:00:00Z", "appliedAt": "2026-11-27T09:00:00Z",
             "sourceUrl": "https://example.com/jobs/d"},
            {"id": "rx-x", "status": "applied", "sourceUrl": "https://elsewhere.example/1"},
        ]
        self.detail = {"id": "rx-b", "activity": [
            {"id": "act-1", "type": "stage", "at": "2026-11-25T10:00:00Z", "stage": "interview"},
            {"id": "int-1", "type": "interview", "at": "2030-01-15T13:30:00Z", "kind": "technical", "durationMinutes": 45,
             "location": "https://meet.example/abc", "participants": [{"name": "Anna Schmidt", "role": "Team Lead"}], "audience": "hiring-manager"},
        ]}

    def status(self, key):
        from application_autopilot.db import connect

        connection = connect(self.dir)
        try:
            return connection.execute("SELECT status FROM jobs WHERE id = ?", (self.ids[key],)).fetchone()["status"]
        finally:
            connection.close()

    def run_pull(self, apps=None, detail=None):
        from application_autopilot import tracker_pull

        return tracker_pull.pull(self.dir, fetch_list=lambda: apps if apps is not None else self.apps,
                                 fetch_detail=lambda app_id: detail or self.detail, close_ghosts=False)

    def test_pull_applies_changes_once(self):
        from application_autopilot import followups, role_marks

        result = self.run_pull()
        self.assertTrue(result["ok"])
        self.assertEqual((result["checked"], result["matched"], result["unmatched"]), (5, 4, 1))
        self.assertEqual(self.status("a"), "rejected")
        self.assertEqual(self.status("b"), "interview")
        self.assertEqual(self.status("c"), "closed")
        self.assertEqual(self.status("d"), "submitted_verified")  # matched by posting URL, recorded as applied
        log = followups.load_followup_log(self.dir)
        self.assertEqual(log[str(self.ids["a"])][-1]["outcome"], "rejection")
        self.assertEqual(log[str(self.ids["b"])][-1]["outcome"], "interview_invite")
        self.assertEqual(log[str(self.ids["c"])][-1]["outcome"], "no_response")
        rounds = role_marks.interviews_for(self.ids["b"], directory=self.dir)
        self.assertEqual(len(rounds), 1)
        self.assertEqual(rounds[0]["rx_id"], "int-1")
        self.assertEqual(rounds[0]["stage"], "Technical / case")
        self.assertEqual(rounds[0]["format"], "Video call")
        self.assertIn("Anna Schmidt (Team Lead)", rounds[0]["with"])
        self.assertTrue(rounds[0]["date"].startswith("2030-01-1"))
        # a local change afterwards is not overwritten by the same Reactive Resume stage
        from application_autopilot.db import connect, update_status

        connection = connect(self.dir)
        with connection:
            update_status(connection, self.ids["c"], "interview")  # a late answer after all
        connection.close()
        again = self.run_pull()
        self.assertEqual(again["changes"], [])
        self.assertEqual(self.status("c"), "interview")
        self.assertEqual(len(role_marks.interviews_for(self.ids["b"], directory=self.dir)), 1)  # not added twice
        # the interview moves in Reactive Resume: updated, not duplicated
        moved = {**self.detail, "activity": [dict(self.detail["activity"][1], at="2030-01-20T08:00:00Z")]}
        apps = [dict(item) for item in self.apps]
        apps[1]["updatedAt"] = "2026-11-28T10:00:00Z"
        self.run_pull(apps, moved)
        rounds = role_marks.interviews_for(self.ids["b"], directory=self.dir)
        self.assertEqual(len(rounds), 1)
        self.assertTrue(rounds[0]["date"].startswith("2030-01-20"))

    def test_open_stages_only_move_forward_and_rejected_stays(self):
        apps = [{"id": "rx-b", "status": "interview", "updatedAt": "1"}]
        self.run_pull(apps, {"id": "rx-b", "activity": []})
        self.assertEqual(self.status("b"), "interview")
        from application_autopilot import role_marks

        self.assertEqual(len(role_marks.interviews_for(self.ids["b"], directory=self.dir)), 1)  # "date to be confirmed"
        self.run_pull([{"id": "rx-b", "status": "applied", "updatedAt": "2"}])
        self.assertEqual(self.status("b"), "interview")  # Applied never moves an interview back
        self.run_pull([{"id": "rx-a", "status": "closed", "closedReason": "not-selected", "updatedAt": "1"}])
        self.run_pull([{"id": "rx-a", "status": "interview", "updatedAt": "2"}], {"id": "rx-a", "activity": []})
        self.assertEqual(self.status("a"), "rejected")  # a rejected role is never reopened

    def test_failed_fetch_is_recorded(self):
        from application_autopilot import tracker_pull

        def broken():
            raise RuntimeError("HTTP 401")

        result = tracker_pull.pull(self.dir, fetch_list=broken, fetch_detail=lambda app_id: {}, close_ghosts=False)
        self.assertFalse(result["ok"])
        state = tracker_pull.load_state(self.dir)
        self.assertIn("401", state["last_result"]["error"])
        self.assertFalse(tracker_pull.is_due(self.dir))  # retried at the next interval, not in a loop
        tracker_pull.save_settings(self.dir, every_hours=0)
        self.assertEqual(tracker_pull.load_state(self.dir)["every_hours"], 1)


class GhostTests(TempDir):
    def test_badge_and_auto_close_after_50_days(self):
        from application_autopilot import followups, role_marks
        from application_autopilot.db import connect, record_application, upsert_job

        connection = connect(self.dir)
        with connection:
            ids = []
            for key, days in (("old", 55), ("mid", 40), ("replied", 70), ("interviewed", 70)):
                job_id, _ = upsert_job(connection, {"source": "manual", "source_key": key, "company": key, "title": "Project Coordinator",
                                                    "url": f"https://example.com/{key}", "description_text": "SQL"})
                record_application(connection, job_id, (date.today() - timedelta(days=days)).isoformat(), evidence_reference="ref")
                ids.append(job_id)
        connection.close()
        followups.record_reply(ids[2], "other_reply", date.today() - timedelta(days=30), directory=self.dir)
        role_marks.add_interview(ids[3], directory=self.dir)
        settings = followups.load_settings(self.dir)
        self.assertEqual(settings["auto_close_after_days"], 50)
        log = followups.load_followup_log(self.dir)
        job = {"id": ids[1], "status": "submitted_verified", "latest_applied_on": (date.today() - timedelta(days=40)).isoformat()}
        label, tone = followups.ghost_badge(job, log, settings=settings)
        self.assertIn("No answer · 40 days", label)
        self.assertIn("closes on day 50", label)
        self.assertIsNone(followups.ghost_badge({**job, "latest_applied_on": date.today().isoformat()}, log, settings=settings))
        self.assertIsNone(followups.ghost_badge(job, log, settings=settings, has_interviews=True))

        closed = followups.close_ghosted(self.dir, push=False)
        self.assertEqual([item["job_id"] for item in closed], [ids[0]])  # only the silent one past 50 days
        connection = connect(self.dir)
        statuses = {row["id"]: row["status"] for row in connection.execute("SELECT id, status FROM jobs")}
        connection.close()
        self.assertEqual(statuses[ids[0]], "closed")
        self.assertEqual(statuses[ids[1]], "submitted_verified")
        log = followups.load_followup_log(self.dir)
        label, _ = followups.ghost_badge({"id": ids[0], "status": "closed"}, log, settings=settings)
        self.assertIn("Ghosted", label)
        self.assertEqual(followups.close_ghosted(self.dir, push=False), [])  # nothing twice
        followups.save_settings(self.dir, auto_close_after_days=0)
        self.assertEqual(followups.load_settings(self.dir)["auto_close_after_days"], 0)
