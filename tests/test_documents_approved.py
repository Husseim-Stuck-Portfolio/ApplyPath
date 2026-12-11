from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from application_autopilot import db  # noqa: E402


class DocumentsApprovedTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.connection = db.connect(self.folder.name)

    def tearDown(self):
        self.connection.close()
        self.folder.cleanup()

    def role(self, status: str) -> int:
        job_id, _ = db.upsert_job(self.connection, {"url": f"https://jobs.example/{status}", "company": "Beispiel GmbH",
                                                    "title": "Data Analyst", "source": "manual", "source_key": status})
        if status != "discovered":
            db.update_status(self.connection, job_id, status)
        self.connection.commit()
        return job_id

    def status(self, job_id: int) -> str:
        return self.connection.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()["status"]

    def test_a_role_drafted_from_discover_is_shortlisted_then_ready(self):
        # Before the fix it stayed "discovered", and starting the application failed with
        # "Move this role to Shortlist or Prepare in the dashboard before starting an application."
        job_id = self.role("discovered")
        self.assertEqual(db.mark_documents_approved(self.connection, job_id), "ready_for_review")
        self.assertEqual(self.status(job_id), "ready_for_review")
        statuses = [row["status"] for row in self.connection.execute("SELECT status FROM jobs")]
        self.assertEqual(statuses, ["ready_for_review"])

    def test_shortlisted_and_preparing_move_to_ready(self):
        for status in ("shortlisted", "preparing", "reviewing"):
            job_id = self.role(status)
            self.assertEqual(db.mark_documents_approved(self.connection, job_id), "ready_for_review")

    def test_later_stages_are_left_alone(self):
        for status in ("rejected", "not_interested", "interview"):
            job_id = self.role(status)
            self.assertEqual(db.mark_documents_approved(self.connection, job_id), status)
            self.assertEqual(self.status(job_id), status)

    def test_a_role_approved_earlier_is_shortlisted_when_its_application_starts(self):
        # job #288 case: CV and letter approved, but the role was "Saved in RxResume", so starting failed
        from application_autopilot import application_runner

        job_id = self.role("rxresume_saved")
        folder = Path(self.folder.name) / "prepared_documents" / f"job-{job_id}"
        self.assertIsNone(application_runner._shortlist_reviewed_role(job_id, Path(self.folder.name)))  # no reviewed PDFs yet
        for kind in ("resume", "letter"):
            (folder / kind).mkdir(parents=True)
            (folder / kind / f"{kind}.pdf").write_bytes(b"%PDF-1.4")
        self.assertEqual(application_runner._shortlist_reviewed_role(job_id, Path(self.folder.name)), "ready_for_review")
        self.assertEqual(self.status(job_id), "ready_for_review")


if __name__ == "__main__":
    unittest.main()
