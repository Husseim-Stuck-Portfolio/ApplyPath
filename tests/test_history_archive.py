from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from application_autopilot import history_archive  # noqa: E402
from application_autopilot.application_insights import import_linked_applications  # noqa: E402
from application_autopilot.db import connect, upsert_job  # noqa: E402


class HistoryArchiveTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"APPLICATION_AUTOPILOT_DATA_DIR": self.directory.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.directory.cleanup()

    def jobs(self):
        connection = connect()
        try:
            return [dict(row) for row in connection.execute("SELECT * FROM jobs ORDER BY id")]
        finally:
            connection.close()

    def test_linkless_records_are_archived_as_rejected_and_linked_roles_are_left_alone(self):
        import_linked_applications([{"id": "old-1", "role": "Analyst", "company": "OldCo", "status": "applied"}], include_missing_urls=True)
        connection = connect()
        with connection:
            upsert_job(connection, {"source": "manual", "source_key": "a", "company": "Acme", "title": "Engineer", "url": "https://example.com/1"})
        connection.close()
        jobs = self.jobs()
        for job in jobs:
            job["url"] = "" if job["company"] == "OldCo" else "https://example.com/1"
        self.assertEqual(history_archive.archive(jobs), 1)
        by_company = {job["company"]: job for job in self.jobs()}
        self.assertEqual(by_company["OldCo"]["status"], "rejected")
        self.assertNotEqual(by_company["Acme"]["status"], "rejected")
        self.assertEqual(history_archive.archived_ids(), {int(by_company["OldCo"]["id"])})


if __name__ == "__main__":
    unittest.main()
