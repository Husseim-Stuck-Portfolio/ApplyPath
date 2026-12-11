from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from application_autopilot import role_marks  # noqa: E402
from application_autopilot.views.job_overview import save_interview_counts  # noqa: E402


class JobOverviewInterviewTests(unittest.TestCase):
    def test_counts_typed_in_the_overview_are_saved(self):
        jobs = [{"id": 1, "title": "Data Analyst", "company": "Beispiel GmbH"}, {"id": 2, "title": "Data Engineer", "company": "Andere AG"}]
        with tempfile.TemporaryDirectory() as directory:
            role_marks.add_interview(2, on=date.today().isoformat(), stage="Final", done=True, directory=directory)
            kept = save_interview_counts({1: 3, 2: 0}, jobs, directory=directory)
            self.assertEqual(len(role_marks.held_interviews(role_marks.interviews_for(1, directory=directory))), 3)
            self.assertEqual(len(role_marks.interviews_for(2, directory=directory)), 1)  # the described round stays
            self.assertEqual(kept, ["Data Engineer · Andere AG: 1"])


if __name__ == "__main__":
    unittest.main()
