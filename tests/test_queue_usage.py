"""Tests for the draft queue, Apply now ordering, usage tracker, command runner,
document rendering and Claude answer drafting helpers.

Run from the repository root:  python -m unittest discover -s tests
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from application_autopilot import apply_queue, claude_statusline, claude_usage, command_runner, document_render, draft_queue  # noqa: E402
from application_autopilot import answer_drafting  # noqa: E402
from application_autopilot.application_answers import load_answer_catalog, save_answer_drafts, save_pending_question  # noqa: E402


class TempDir(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        os.environ["APPLICATION_AUTOPILOT_DATA_DIR"] = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def workspace(self, job_id: int, stamp: str = "20261125T100000Z") -> Path:
        path = self.dir / "claude_workspaces" / f"job-{job_id}" / stamp
        (path / "drafts").mkdir(parents=True, exist_ok=True)
        (path / "application_brief.md").write_text("brief")
        return path


class DraftQueueTests(TempDir):
    def entry(self, job_id):
        return {"job_id": job_id, "title": f"Role {job_id}", "company": "Acme", "workspace": str(self.workspace(job_id)),
                "language": "English", "angle": "data", "resume_name": "Resume_en_data", "letter_name": "Motivation_letter_en_data"}

    def test_enqueue_order_cancel(self):
        added = draft_queue.enqueue([self.entry(1), self.entry(2), self.entry(3)], self.dir)
        self.assertEqual(len(added), 3)
        self.assertEqual(draft_queue.enqueue([self.entry(1)], self.dir), [])  # already active
        draft_queue.move_item(added[2]["id"], -1, self.dir)
        order = [item["job_id"] for item in draft_queue.load_queue(self.dir)["items"]]
        self.assertEqual(order, [1, 3, 2])
        draft_queue.cancel_item(added[0]["id"], self.dir)
        claimed = draft_queue._claim_next(self.dir)
        self.assertEqual(claimed["job_id"], 3)
        draft_queue.set_paused(True, "test", self.dir)
        self.assertIsNone(draft_queue._claim_next(self.dir))

    def test_document_states(self):
        self.assertEqual(draft_queue.document_state(7, self.dir)["state"], "none")
        draft_queue.enqueue([self.entry(7)], self.dir)
        self.assertEqual(draft_queue.document_state(7, self.dir)["state"], "queued")
        item = draft_queue.load_queue(self.dir)["items"][0]
        workspace = Path(item["workspace"])
        (workspace / "drafts" / "Resume_en_data.md").write_text("# CV")
        (workspace / "drafts" / "Motivation_letter_en_data.md").write_text("Letter")
        draft_queue.update_item(item["id"], self.dir, status="drafted")
        self.assertEqual(draft_queue.document_state(7, self.dir)["state"], "drafted")
        folder = self.dir / "prepared_documents" / "job-7"
        folder.mkdir(parents=True)
        (folder / "resume_x.pdf").write_bytes(b"%PDF-1.4")
        self.assertEqual(draft_queue.document_state(7, self.dir)["state"], "drafted")
        (folder / "letter_x.pdf").write_bytes(b"%PDF-1.4")
        self.assertEqual(draft_queue.document_state(7, self.dir)["state"], "ready")

    def test_command_flags(self):
        full = draft_queue.claude_draft_command("claude", "--no-session-persistence --permission-mode --tools --max-turns --safe-mode")
        self.assertIn("--tools", full)
        self.assertIn("Bash,WebFetch,WebSearch,NotebookEdit,Task,mcp__*", full)
        self.assertNotIn("Bash", full[full.index("--allowedTools") + 1])
        minimal = draft_queue.claude_draft_command("claude", "-p --output-format")
        self.assertNotIn("--tools", minimal)
        self.assertNotIn("--safe-mode", minimal)

    def test_worker_rejects_foreign_workspace(self):
        item = {"id": "x", "workspace": "/tmp", "resume_name": "a", "letter_name": "b"}
        self.assertEqual(draft_queue.draft_one(item, self.dir)["status"], "failed")


class ApplyQueueTests(TempDir):
    def test_order(self):
        jobs = [{"id": i, "status": "ready_for_review", "url": "https://x"} for i in (1, 2, 3)] + [{"id": 4, "status": "submitted_verified", "url": "https://x"}]
        states = {i: {"state": "ready", "documents": {"updated": 10 - i}} for i in (1, 2, 3, 4)}
        self.assertEqual([job["id"] for job in apply_queue.ordered_ready(jobs, states, self.dir)], [3, 2, 1])
        apply_queue.move(1, -2, self.dir)
        apply_queue.move_to_top([2], self.dir)
        self.assertEqual(apply_queue.load_order(self.dir), [2, 1, 3])
        self.assertEqual(apply_queue.queue_command([2, 1]), "application-autopilot apply queue 2 1")

    def test_newcomers_by_score(self):
        jobs = [{"id": i, "status": "ready_for_review", "url": "https://x"} for i in (1, 2, 3)]
        states = {i: {"state": "ready", "documents": {"updated": i}} for i in (1, 2, 3)}
        ordered = apply_queue.ordered_ready(jobs, states, self.dir, scores={1: 50, 2: 90, 3: 70})
        self.assertEqual([job["id"] for job in ordered], [2, 3, 1])
        apply_queue.move(1, -2, self.dir)
        apply_queue.sort_by_score({1: 50, 2: 90, 3: 70}, self.dir)
        self.assertEqual(apply_queue.load_order(self.dir), [2, 3, 1])


class UsageTests(TempDir):
    def transcript(self, root: Path, stamps: list[datetime]):
        folder = root / "projects" / "demo"
        folder.mkdir(parents=True)
        with (folder / "session.jsonl").open("w") as stream:
            for index, stamp in enumerate(stamps):
                row = {"type": "assistant", "timestamp": stamp.isoformat().replace("+00:00", "Z"), "requestId": f"r{index}",
                       "message": {"id": f"m{index}", "model": "claude", "usage": {"input_tokens": 100, "output_tokens": 50}}}
                stream.write(json.dumps(row) + "\n")
                stream.write(json.dumps(row) + "\n")  # duplicates are ignored

    def test_summary_estimate_and_exact(self):
        now = datetime.now(timezone.utc)
        root = self.dir / "claude-home"
        self.transcript(root, [now - timedelta(days=1, hours=2), now - timedelta(minutes=30), now - timedelta(minutes=10)])
        claude_usage.record_call("test", {"usage": {"input_tokens": 10, "output_tokens": 5}, "total_cost_usd": 0.1}, directory=self.dir)
        summary = claude_usage.usage_summary(now, self.dir, roots=[root])
        self.assertEqual(summary["session"]["source"], "estimate")
        self.assertEqual(summary["session"]["tokens"], 315)
        # weighted: 100 input + 50 output x5 = 350 per request; yesterday 1 request, today 2 (+ Autopilot 35)
        self.assertEqual(summary["today"]["percent_basis"], "busiest_day")
        self.assertEqual(summary["today"]["percent"], round(100 * (700 + 35) / 350))
        self.assertGreaterEqual(summary["today"]["autopilot_calls"], 1)
        claude_usage.write_rate_limits({"rate_limits": {"five_hour": {"used_percentage": 42.5, "resets_at": int(time.time()) + 3600},
                                                        "seven_day": {"used_percentage": 10, "resets_at": int(time.time()) + 86400}}}, self.dir)
        summary = claude_usage.usage_summary(now, self.dir, roots=[root])
        self.assertEqual((summary["session"]["source"], summary["session"]["used_percentage"]), ("claude_code", 42.5))
        self.assertEqual(summary["weekly"]["used_percentage"], 10)

    def test_today_share_of_weekly_limit(self):
        now = datetime.now(timezone.utc)
        midnight = now.astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
        reset = int(time.time()) + 3 * 86400
        history = self.dir / claude_usage.RATE_HISTORY_FILE
        rows = [
            {"at": midnight.timestamp() - 3600, "pct": 30.0, "resets_at": reset},
            {"at": midnight.timestamp() + 3600, "pct": 33.0, "resets_at": reset},
            {"at": midnight.timestamp() + 7200, "pct": 37.15, "resets_at": reset},
        ]
        history.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
        summary = claude_usage.usage_summary(now, self.dir, roots=[])
        self.assertAlmostEqual(summary["today"]["weekly_points"], 7.15, places=2)
        self.assertEqual(summary["today"]["percent_basis"], "even_daily_share")
        self.assertEqual(summary["today"]["percent"], 50)

    def test_history_written_only_on_change(self):
        payload = {"rate_limits": {"seven_day": {"used_percentage": 12, "resets_at": 999}}}
        claude_usage.write_rate_limits(payload, self.dir)
        claude_usage.write_rate_limits(payload, self.dir)
        payload["rate_limits"]["seven_day"]["used_percentage"] = 13
        claude_usage.write_rate_limits(payload, self.dir)
        self.assertEqual(len((self.dir / claude_usage.RATE_HISTORY_FILE).read_text().splitlines()), 2)

    def test_limit_detection(self):
        details = claude_usage.limit_details("Claude AI usage limit reached · resets 7pm (UTC)")
        self.assertEqual(details["resets_text"], "7pm (UTC)")
        self.assertIsNone(claude_usage.limit_details("All good"))

    def test_statusline_bridge_and_install(self):
        payload = {"model": {"display_name": "Opus"}, "rate_limits": {"five_hour": {"used_percentage": 20, "resets_at": int(time.time()) + 600}}}
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), mock.patch.object(sys, "stdout", io.StringIO()) as out:
            claude_statusline.main(["--data-dir", str(self.dir)])
        self.assertIn("session 20%", out.getvalue())
        self.assertEqual(claude_usage.read_rate_limits(self.dir)["five_hour"]["used_percentage"], 20)
        settings = self.dir / "settings.json"
        settings.write_text(json.dumps({"model": "opus", "statusLine": {"type": "command", "command": "my-line.sh"}}))
        with self.assertRaises(ValueError):
            claude_usage.install_statusline("/venv/python", self.dir, path=settings)
        claude_usage.install_statusline("/venv/python", self.dir, keep_existing=True, path=settings)
        saved = json.loads(settings.read_text())
        self.assertEqual(saved["model"], "opus")
        self.assertIn("--chain my-line.sh", saved["statusLine"]["command"])
        self.assertTrue(list(self.dir.glob("settings.json.autopilot-backup-*")))


class CommandRunnerTests(TempDir):
    def test_validation(self):
        self.assertEqual(command_runner.command_lines('cd "/x"\nsource .venv/bin/activate\napplication-autopilot rx resumes'), ["application-autopilot rx resumes"])
        # The current command name, shown by the dashboard for profile setup, must be accepted too.
        self.assertEqual(command_runner.command_lines("applypath apply profile setup"), ["applypath apply profile setup"])
        for bad in ("rm -rf /", "application-autopilot rx resumes; rm -rf /", "application-autopilot $(whoami)", "application-autopilot x | sh",
                    "applypath apply profile setup; rm -rf /", "applypathx apply"):
            with self.assertRaises(command_runner.CommandError):
                command_runner.command_lines(bad)

    def test_background(self):
        if sys.platform == "win32":  # the Python runner puts .venv\Scripts first on PATH
            scripts = self.dir / ".venv" / "Scripts"
            scripts.mkdir(parents=True)
            (scripts / "application-autopilot.cmd").write_text("@echo hello %1\r\n")
        else:
            bin_dir = self.dir / "bin"
            bin_dir.mkdir()
            script = bin_dir / "application-autopilot"
            script.write_text("#!/bin/sh\necho hello $1\n")
            script.chmod(0o755)
            venv = self.dir / ".venv" / "bin"
            venv.mkdir(parents=True)
            (venv / "activate").write_text(f'export PATH="{bin_dir}:$PATH"\n')
        command_runner.run_in_background("application-autopilot world", project_root=self.dir, data_dir=self.dir, label="hello")
        for _ in range(50):
            tasks = command_runner.background_tasks(self.dir)
            if tasks[0]["state"] != "running":
                break
            time.sleep(0.1)
        self.assertEqual(tasks[0]["state"], "done")
        self.assertIn("hello world", command_runner.tail(tasks[0]["log"]))

    def test_python_runner_used_on_windows(self):
        # Runs the Windows runner here too, so macOS/Linux CI checks it as well.
        import subprocess

        bin_dir = self.dir / ".venv" / "bin"
        bin_dir.mkdir(parents=True)
        tool = bin_dir / "application-autopilot"
        tool.write_text("#!/bin/sh\necho hello $1\n")
        tool.chmod(0o755)
        if sys.platform == "win32":
            (bin_dir / "application-autopilot.cmd").write_text("@echo hello %1\r\n")
        exit_path = self.dir / "runner.exit"
        finished = subprocess.run(command_runner._python_runner_args(["application-autopilot world"], self.dir, exit_path),
                                  capture_output=True, text=True, timeout=60)
        self.assertEqual(finished.returncode, 0, finished.stdout + finished.stderr)
        self.assertIn("$ application-autopilot world", finished.stdout)
        self.assertIn("hello world", finished.stdout)
        self.assertEqual(exit_path.read_text(), "0")


class RenderTests(unittest.TestCase):
    def test_markdown_html_is_escaped(self):
        html = document_render.markdown_to_html("# Name\n- **Bold** <script>x</script>\n[ok](https://a.b) [bad](javascript:alert(1))", "resume")
        self.assertIn("<h1>Name</h1>", html)
        self.assertIn("<strong>Bold</strong>", html)
        self.assertNotIn("<script>", html)
        self.assertIn('<a href="https://a.b">ok</a>', html)
        self.assertNotIn("javascript:", html)


class AnswerDraftingTests(TempDir):
    def test_personal_questions_and_facts(self):
        self.assertTrue(answer_drafting.needs_personal_input("What are your salary expectations?"))
        self.assertFalse(answer_drafting.needs_personal_input("How do you manage stakeholders?"))
        resume = self.dir / "resume.json"
        resume.write_text(json.dumps({"basics": {"email": "a@b.c", "phone": "123"}, "sections": {"experience": {"name": "Experience", "items": [
            {"company": "Example Labs", "position": "Project Coordinator", "summary": "<p>Salesforce pipelines</p>"}]}}}))
        facts = answer_drafting.candidate_facts({"skills": ["Salesforce"]}, resume)
        self.assertEqual(facts["experience"][0]["summary"], "Salesforce pipelines")
        self.assertNotIn("a@b.c", json.dumps(facts))

    def test_batch_and_save(self):
        entry = save_pending_question("Why do you want to join us?", language="English", data_dir=self.dir)
        envelope = json.dumps({"answers": [{"id": entry["id"], "answer": "Because …", "basis": "Salesforce", "needs_user_input": False, "reason": ""}]})
        with mock.patch.object(answer_drafting, "generate_json_text", return_value=(envelope, "fake")) as call:
            drafts = answer_drafting.draft_answers_batch([entry], {"skills": []}, {"company": "Acme", "title": "CRM", "description_text": "<b>mission</b>"})
        sent = json.loads(call.call_args.kwargs["user_content"])
        self.assertEqual(sent["job_context"]["posting_text"], "mission")
        save_answer_drafts(drafts, data_dir=self.dir)
        saved = next(item for item in load_answer_catalog(self.dir)["answers"] if item["id"] == entry["id"])
        self.assertEqual((saved["answer"], saved["approved_for_reuse"], saved["source"]), ("Because …", False, "ai_answer_draft"))
        with self.assertRaises(answer_drafting.AnswerDraftError):
            answer_drafting.draft_answers_batch([{"id": "1", "question": "What is your notice period?"}], {})


if __name__ == "__main__":
    unittest.main()


class ContactProfileTests(TempDir):
    def test_edit_add_and_preserve_custom(self):
        from application_autopilot.application_profile import ApplicationProfileError, load_application_profile, load_custom_contact_fields, save_application_profile

        save_application_profile({"full_name": "Example Candidate", "email": "candidate@example.test", "street_address": "10 Example Street", "linkedin_url": "https://www.linkedin.com/in/example-profile"},
                                 self.dir, custom_fields=[{"label": "Preferred name", "value": "Alex"}])
        profile = load_application_profile(self.dir)
        self.assertEqual(profile["street_address"], "10 Example Street")
        save_application_profile({**profile, "phone": "+1 202 555 0100"}, self.dir)
        self.assertEqual(load_custom_contact_fields(self.dir), [{"label": "Preferred name", "value": "Alex"}])
        self.assertEqual(load_application_profile(self.dir)["phone"], "+1 202 555 0100")
        with self.assertRaises(ApplicationProfileError):
            save_application_profile({"linkedin_url": "javascript:alert(1)"}, self.dir)
        with self.assertRaises(ApplicationProfileError):
            save_application_profile({}, self.dir, custom_fields=[{"label": "Only label", "value": ""}])
